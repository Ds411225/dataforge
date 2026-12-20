"""Teste ponta a ponta do DataForge contra bancos reais (MySQL x2, PostgreSQL, MongoDB) e Vault.

Cenário completo: guardrails → provisionamento concorrente → idempotência → smoke com
credenciais dinâmicas → falha de cluster com rollback → prod com four-eyes + Terraform →
DataOps (quality gate) → clone mascarado → revogação → limpeza total → métricas.
Gera reports/e2e.json e sai com código != 0 se qualquer verificação falhar.
"""
from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.smoke import smoke  # noqa: E402

API = os.environ.get("DATAFORGE_URL", "http://127.0.0.1:8080")
PW = os.environ.get("MYSQL_ROOT_PASSWORD", "rootpw")
api = httpx.Client(base_url=API, timeout=60, headers={"X-User": "ana"})
checks: list[dict] = []
report: dict = {}


def check(name: str, ok: bool, detail=None) -> None:
    checks.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("✅" if ok else "❌"), name, "" if detail is None else f"→ {detail}", flush=True)


def wait(db_id: str, timeout: float = 180) -> dict:
    t = time.time()
    while time.time() - t < timeout:
        rec = api.get(f"/databases/{db_id}").json()
        if rec["state"] in ("READY", "FAILED", "PLANNED"):
            return rec
        time.sleep(0.5)
    raise TimeoutError(db_id)


def admin_mysql(port: int):
    import pymysql

    return pymysql.connect(host="127.0.0.1", port=port, user="root", password=PW, autocommit=True)


def admin_pg(db: str = "postgres"):
    import psycopg

    return psycopg.connect(host="127.0.0.1", port=5432, user="postgres", password=PW, dbname=db, autocommit=True)


def admin_mongo():
    import pymongo

    return pymongo.MongoClient("127.0.0.1", 27017, username="root", password=PW, authSource="admin")


def main() -> int:
    t_start = time.time()
    check("API saudável", api.get("/healthz").json()["status"] == "ok")

    # 1) guardrails ------------------------------------------------------------------
    denied = {
        "prod sem HA/backup": {"name": "cards", "team": "payments", "engine": "postgres", "environment": "prod"},
        "pii em dev": {"name": "customers", "team": "growth", "engine": "mongodb", "data_classification": "pii",
                       "backup_retention_days": 7},
        "nome reservado": {"name": "mysql", "team": "risk", "engine": "mysql"},
        "dev large": {"name": "huge", "team": "risk", "engine": "postgres", "plan": "large"},
    }
    rules = {}
    for label, body in denied.items():
        r = api.post("/databases", json=body)
        rules[label] = [v["rule"] for v in r.json().get("violations", [])]
        check(f"guardrail barra: {label}", r.status_code == 422, rules[label])
    report["guardrails"] = rules

    # 2) provisionamento concorrente ----------------------------------------------------
    wanted = [
        {"name": "orders", "team": "payments", "engine": "mysql", "environment": "stg",
         "data_classification": "pii", "backup_retention_days": 7},
        {"name": "ledger", "team": "payments", "engine": "mysql"},
        {"name": "sessions", "team": "growth", "engine": "mysql"},
        {"name": "analytics", "team": "risk", "engine": "postgres", "environment": "stg"},
        {"name": "features", "team": "risk", "engine": "postgres"},
        {"name": "events", "team": "growth", "engine": "mongodb"},
        {"name": "profiles", "team": "growth", "engine": "mongodb", "environment": "stg"},
    ]
    t0 = time.time()
    ids = {}
    for body in wanted:
        r = api.post("/databases", json=body, headers={"Idempotency-Key": f"e2e-{body['name']}"})
        ids[body["name"]] = r.json()["id"]
    recs = {n: wait(i) for n, i in ids.items()}
    wall = time.time() - t0
    ready = [r for r in recs.values() if r["state"] == "READY"]
    times = sorted(r["ready_seconds"] for r in ready)
    check(f"{len(wanted)} bancos READY (3 engines)", len(ready) == len(wanted),
          {n: r["state"] + (f" {r['error'][:700]}" if r["error"] else "") for n, r in recs.items()})
    if len(ready) != len(wanted):
        return finish(t_start)
    mysql_clusters = {r["cluster"] for r in recs.values() if r["engine"] == "mysql"}
    check("carga distribuída entre mysql-a e mysql-b", mysql_clusters == {"mysql-a", "mysql-b"}, sorted(mysql_clusters))
    report["provisioning"] = {"databases": len(ready), "wall_seconds": round(wall, 2),
                              "p50_seconds": round(statistics.median(times), 2) if times else None,
                              "max_seconds": round(max(times), 2) if times else None,
                              "by_engine": {e: round(statistics.mean(r["ready_seconds"] for r in ready
                                                                     if r["engine"] == e), 2)
                                            for e in ("mysql", "postgres", "mongodb")
                                            if any(r["engine"] == e for r in ready)}}

    r = api.post("/databases", json=wanted[1], headers={"Idempotency-Key": "e2e-ledger"})
    check("idempotência: repetir o pedido devolve o mesmo banco",
          r.status_code == 200 and r.json()["id"] == ids["ledger"])

    # 3) smoke com credenciais dinâmicas ------------------------------------------------
    smokes = {}
    for n, i in ids.items():
        res = smoke(API, i)
        smokes[n] = res
    check("smoke write/read com credencial dinâmica em todos", all(s["ok"] for s in smokes.values()))
    check("credenciais vêm do Vault com TTL de 1h",
          all(s["backend"] == "vault" and s["ttl_seconds"] == 3600 for s in smokes.values()),
          sorted({s["username"][:18] for s in smokes.values()})[:3])
    report["credentials"] = {"issued": len(smokes), "backend": "vault", "ttl_seconds": 3600}

    # 4) falha de cluster → retries + rollback ----------------------------------------
    r = api.post("/databases", json={"name": "legacy", "team": "risk", "engine": "mysql", "cluster": "mysql-legacy"})
    fail = wait(r.json()["id"])
    check("cluster fora do ar: FAILED após 3 tentativas", fail["state"] == "FAILED" and fail["attempts"] == 3,
          fail["error"][:120])
    report["chaos"] = {"state": fail["state"], "attempts": fail["attempts"]}

    # 5) prod: four-eyes + Terraform ----------------------------------------------------
    prod = api.post("/databases", json={"name": "cards", "team": "payments", "engine": "postgres",
                                        "environment": "prod", "high_availability": True,
                                        "backup_retention_days": 14, "data_classification": "pii"}).json()
    check("prod entra em AWAITING_APPROVAL", prod["state"] == "AWAITING_APPROVAL")
    self_ok = api.post(f"/databases/{prod['id']}/approve").status_code
    check("four-eyes: solicitante não aprova o próprio pedido", self_ok == 409)
    planned = api.post(f"/databases/{prod['id']}/approve", headers={"X-User": "dba-lead"}).json()
    tf = planned.get("artifacts", {}).get("terraform", {})
    check("aprovação gera tfvars e valida o módulo Terraform", planned["state"] == "PLANNED" and tf.get("validated"),
          tf)
    report["prod"] = {"state": planned["state"], "terraform_validated": tf.get("validated")}

    # 6) DataOps ------------------------------------------------------------------------
    data = ROOT / "dataops" / "data"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_batches.py"), str(data)], check=True)
    runs = {}
    for name in ("batch_clean", "batch_dirty", "batch_clean"):
        rep_path = ROOT / "reports" / f"{name}.json"
        rc = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_pipeline.py"), "--api", API,
                             "--orders", ids["orders"], "--analytics", ids["analytics"],
                             "--batch", str(data / f"{name}.csv"), "--report", str(rep_path)],
                            capture_output=True, text=True).returncode
        rep = json.loads(rep_path.read_text())
        runs.setdefault(name, []).append({"rc": rc, **{k: rep.get(k) for k in
                                                         ("status", "rows_in", "rows_loaded", "rows_quarantined")},
                                          "bad_ratio": rep.get("quality", {}).get("bad_ratio"),
                                          "failures_by_rule": rep.get("quality", {}).get("failures_by_rule")})
    clean, dirty, again = runs["batch_clean"][0], runs["batch_dirty"][0], runs["batch_clean"][1]
    check("lote limpo publicado, ruins em quarentena", clean["status"] == "PUBLISHED" and clean["rows_quarantined"] > 0,
          {k: clean[k] for k in ("rows_in", "rows_loaded", "rows_quarantined", "bad_ratio")})
    check("lote sujo bloqueado pelo quality gate (exit 3)", dirty["status"] == "BLOCKED_BY_QUALITY_GATE"
          and dirty["rc"] == 3 and dirty["rows_loaded"] == 0, {"bad_ratio": dirty["bad_ratio"]})
    check("reprocessar o mesmo lote não duplica", again["status"] == "SKIPPED_ALREADY_PUBLISHED")
    with admin_pg(recs["analytics"]["physical_name"]) as pg:
        total = pg.execute("SELECT COALESCE(SUM(orders),0) FROM daily_revenue").fetchone()[0]
        lineage = pg.execute("SELECT upstream FROM lineage").fetchall()
    check("analítico no Postgres bate com o carregado", total == clean["rows_loaded"], {"daily_revenue": total})
    report["dataops"] = {"clean": clean, "dirty": dirty, "reprocess": again["status"],
                         "lineage": [x[0] for x in lineage]}

    # 7) clone mascarado ---------------------------------------------------------------
    cl = api.post(f"/databases/{ids['orders']}/clone", json={"target_name": "orders_masked"})
    clone = cl.json()
    check("clone mascarado criado", cl.status_code == 201, cl.text[:200] if cl.status_code != 201 else None)
    src_db, dst_db = recs["orders"]["physical_name"], clone.get("physical_name")
    src_port = 3306 if recs["orders"]["cluster"] == "mysql-a" else 3307
    dst_port = 3306 if clone.get("cluster") == "mysql-a" else 3307
    with admin_mysql(src_port) as s, s.cursor() as c:
        c.execute(f"SELECT COUNT(*), COUNT(DISTINCT customer_id) FROM `{src_db}`.orders")
        src_rows, src_cust = c.fetchone()
        c.execute(f"SELECT customer_email FROM `{src_db}`.orders")
        real_emails = {r[0] for r in c.fetchall()}
    with admin_mysql(dst_port) as d, d.cursor() as c:
        c.execute(f"SELECT COUNT(*), COUNT(DISTINCT customer_id) FROM `{dst_db}`.orders")
        dst_rows, dst_cust = c.fetchone()
        c.execute(f"SELECT customer_email FROM `{dst_db}`.orders")
        leaked = real_emails & {r[0] for r in c.fetchall()}
        c.execute(f"SELECT COUNT(*) FROM `{dst_db}`.orders_quarantine")
        q_rows = c.fetchone()[0]
    check("clone: mesmas linhas e mesmos clientes distintos (JOINs preservados)",
          (src_rows, src_cust) == (dst_rows, dst_cust), {"rows": dst_rows, "customers": dst_cust})
    check("clone: nenhum e-mail real e quarentena (PII bruta) vazia", not leaked and q_rows == 0,
          {"leaked": len(leaked), "quarantine_rows": q_rows})
    report["masked_clone"] = {"rows": dst_rows, "distinct_customers": dst_cust, "real_emails_leaked": len(leaked),
                              "seconds": clone.get("artifacts", {}).get("clone", {}).get("seconds")}

    # 8) revogação ----------------------------------------------------------------------
    cred = api.post(f"/databases/{ids['ledger']}/credentials").json()
    api.delete(f"/databases/{ids['ledger']}")
    import pymysql

    try:
        pymysql.connect(host=cred["host"], port=cred["port"], user=cred["username"], password=cred["password"],
                        database=cred["database"], connect_timeout=3).close()
        revoked = False
    except pymysql.MySQLError:
        revoked = True
    check("após DELETE a credencial emitida deixa de funcionar", revoked)

    # 9) limpeza total -----------------------------------------------------------------
    for rec in api.get("/databases").json():
        if rec["state"] in ("READY", "PLANNED", "AWAITING_APPROVAL"):
            api.delete(f"/databases/{rec['id']}")
    left = []
    for port in (3306, 3307):
        with admin_mysql(port) as m, m.cursor() as c:
            c.execute("SELECT schema_name FROM information_schema.schemata WHERE schema_name REGEXP "
                      "'^(payments|risk|growth)_'")
            left += [f"mysql:{port}:{r[0]}" for r in c.fetchall()]
            c.execute("SELECT user FROM mysql.user WHERE user LIKE 'v-%' OR user LIKE 'mon_%'")
            left += [f"mysql-user:{port}:{r[0]}" for r in c.fetchall()]
    with admin_pg() as pg:
        left += [f"pg:{r[0]}" for r in pg.execute(
            "SELECT datname FROM pg_database WHERE datname ~ '^(payments|risk|growth)_'").fetchall()]
        left += [f"pg-role:{r[0]}" for r in pg.execute(
            "SELECT rolname FROM pg_roles WHERE rolname LIKE 'v-%' OR rolname LIKE 'mon_%' "
            "OR (rolname LIKE '%\\_owner' AND rolname NOT LIKE 'pg\\_%')").fetchall()]
    mc = admin_mongo()
    left += [f"mongo:{d}" for d in mc.list_database_names() if d.split("_")[0] in ("payments", "risk", "growth")]
    left += [f"mongo-user:{u['user']}" for u in mc.admin.command("usersInfo")["users"] if u["user"] != "root"]
    check("limpeza total: nenhum banco, usuário ou role órfão nos clusters", not left, left[:10])

    # 10) métricas e auditoria ---------------------------------------------------------
    m = api.get("/metrics").text
    metric = {line.split(" ")[0]: float(line.split(" ")[1]) for line in m.splitlines()
              if line.startswith("dataforge_") and "{" not in line.split(" ")[0]}
    check("métricas Prometheus expostas", "dataforge_provision_seconds_bucket" in m)
    audit = api.get("/audit").json()
    check("trilha de auditoria registra cada passo", len(audit) > 50, {"eventos": len(audit)})
    report["audit_events"] = len(audit)
    report["metrics_sample"] = {k: v for k, v in metric.items() if k.endswith("_total")}

    return finish(t_start)


def finish(t_start: float) -> int:
    report["checks"] = checks
    report["passed"] = sum(c["ok"] for c in checks)
    report["failed"] = sum(not c["ok"] for c in checks)
    report["total_seconds"] = round(time.time() - t_start, 1)
    out = ROOT / "reports" / "e2e.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    summary = {k: report.get(k) for k in ("provisioning", "credentials", "chaos", "prod", "masked_clone",
                                          "audit_events", "metrics_sample")}
    print("RESUMO " + json.dumps(summary, ensure_ascii=False, default=str))
    print(f"\n{report['passed']}/{len(checks)} verificações OK em {report['total_seconds']}s → {out}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
