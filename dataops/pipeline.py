"""Pipeline DataOps: migrate → validar (contract) → quarentena/gate → carregar → publicar → relatório.

Uso:
  python -m dataops.pipeline --contract orders --batch dataops/data/batch_001.csv \
      --mysql mysql://user:pass@host:3306/db --postgres postgresql://user:pass@host:5432/db \
      --report reports/run.json

Sai com código 0 se o lote foi publicado, 3 se o quality gate bloqueou (o Jenkins/CI
usam isso para marcar o build como UNSTABLE/FAILED).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

import yaml

from .migrate import migrate
from .quality import ContractValidator, parse_ts

ROOT = Path(__file__).resolve().parent
EXIT_BLOCKED = 3


def mysql_conn(uri: str):
    import pymysql

    u = urlparse(uri)
    return pymysql.connect(host=u.hostname, port=u.port or 3306, user=unquote(u.username),
                           password=unquote(u.password or ""), database=u.path.lstrip("/"), autocommit=True)


def pg_conn(uri: str):
    import psycopg

    return psycopg.connect(uri, autocommit=True)


def run(contract_name: str, batch_path: Path, mysql_uri: str, pg_uri: str | None, now: datetime | None = None) -> dict:
    t0 = time.monotonic()
    contract = yaml.safe_load((ROOT / "contracts" / f"{contract_name}.yaml").read_text(encoding="utf-8"))
    raw = batch_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    batch_id = f"{batch_path.stem}-{sha[:8]}"
    rows = list(csv.DictReader(raw.decode("utf-8").splitlines()))
    report: dict = {"batch_id": batch_id, "contract": f"{contract['dataset']}@{contract['version']}",
                    "source": str(batch_path), "source_sha256": sha, "rows_in": len(rows)}

    my = mysql_conn(mysql_uri)
    report["migrations_mysql"] = migrate(my, "mysql")
    cur = my.cursor()
    cur.execute("SELECT status FROM pipeline_runs WHERE batch_id=%s", (batch_id,))
    prev = cur.fetchone()
    if prev and prev[0] == "PUBLISHED":
        my.close()
        report |= {"status": "SKIPPED_ALREADY_PUBLISHED", "seconds": round(time.monotonic() - t0, 3)}
        return report

    validator = ContractValidator(contract, now=now)
    good, bad = validator.validate(rows)
    ratio = len(bad) / max(len(rows), 1)
    report["quality"] = {"rows_valid": len(good), "rows_invalid": len(bad), "bad_ratio": round(ratio, 4),
                         "max_bad_ratio": validator.max_bad_ratio, "failures_by_rule": validator.summarize(bad)}

    # quarentena sempre recebe os ruins (com o motivo), para o time produtor corrigir na origem
    cur.execute("DELETE FROM orders_quarantine WHERE batch_id=%s", (batch_id,))
    cur.executemany(
        "INSERT INTO orders_quarantine (batch_id, line_no, raw_record, reasons) VALUES (%s,%s,%s,%s)",
        [(batch_id, ln, json.dumps(r, ensure_ascii=False), json.dumps(e)) for ln, r, e in bad])

    if ratio > validator.max_bad_ratio:
        cur.execute("REPLACE INTO pipeline_runs (batch_id, source_sha256, status, rows_in, rows_loaded, "
                    "rows_quarantined) VALUES (%s,%s,'BLOCKED',%s,0,%s)", (batch_id, sha, len(rows), len(bad)))
        my.close()
        report |= {"status": "BLOCKED_BY_QUALITY_GATE", "rows_loaded": 0, "rows_quarantined": len(bad),
                   "seconds": round(time.monotonic() - t0, 3)}
        return report

    cols = [c["name"] for c in contract["columns"]]
    values = []
    for _, r in good:
        rec = [r.get(c) or None for c in cols]
        rec[cols.index("created_at")] = parse_ts(r["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
        values.append((*rec, batch_id))
    ph = ",".join(["%s"] * (len(cols) + 1))
    upd = ",".join(f"{c}=VALUES({c})" for c in cols if c != contract["primary_key"])
    my.begin()
    cur.executemany(f"INSERT INTO orders ({','.join(cols)}, batch_id) VALUES ({ph}) ON DUPLICATE KEY UPDATE {upd}, "
                    f"batch_id=VALUES(batch_id)", values)
    cur.execute("REPLACE INTO pipeline_runs (batch_id, source_sha256, status, rows_in, rows_loaded, rows_quarantined)"
                " VALUES (%s,%s,'PUBLISHED',%s,%s,%s)", (batch_id, sha, len(rows), len(good), len(bad)))
    my.commit()
    report |= {"rows_loaded": len(good), "rows_quarantined": len(bad)}

    if pg_uri:
        pg = pg_conn(pg_uri)
        report["migrations_postgres"] = migrate(pg, "postgres")
        cur.execute("SELECT DATE(created_at), currency, status, COUNT(*), SUM(amount_brl) FROM orders "
                    "GROUP BY 1,2,3")
        agg = cur.fetchall()
        with pg.transaction():
            with pg.cursor() as w:
                w.executemany(
                    "INSERT INTO daily_revenue (day, currency, status, orders, amount_brl, source_batch) "
                    "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (day, currency, status) DO UPDATE SET "
                    "orders=EXCLUDED.orders, amount_brl=EXCLUDED.amount_brl, source_batch=EXCLUDED.source_batch, "
                    "updated_at=now()", [(*a, batch_id) for a in agg])
                w.execute("INSERT INTO lineage (batch_id, source_file, source_sha256, contract, upstream) "
                          "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (batch_id) DO NOTHING",
                          (batch_id, batch_path.name, sha, report["contract"], "mysql.orders"))
        report["published"] = {"table": "daily_revenue", "groups": len(agg)}
        report["lineage"] = [f"file://{batch_path.name}#{sha[:12]}", "mysql:orders", "postgres:daily_revenue"]
        pg.close()
    my.close()
    report |= {"status": "PUBLISHED", "seconds": round(time.monotonic() - t0, 3)}
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--contract", default="orders")
    ap.add_argument("--batch", required=True, type=Path)
    ap.add_argument("--mysql", required=True)
    ap.add_argument("--postgres")
    ap.add_argument("--report", type=Path)
    a = ap.parse_args(argv)
    rep = run(a.contract, a.batch, a.mysql, a.postgres)
    rep["finished_at"] = datetime.now(timezone.utc).isoformat()
    out = json.dumps(rep, indent=2, ensure_ascii=False, default=str)
    if a.report:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(out)
    print(out)
    return EXIT_BLOCKED if rep["status"] == "BLOCKED_BY_QUALITY_GATE" else 0


if __name__ == "__main__":
    sys.exit(main())
