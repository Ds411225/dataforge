"""Clone mascarado para dev/stg (ideia do Delphix, versão enxuta).

O clone copia a estrutura e os dados do banco de origem, trocando cada coluna
classificada como pii por um valor falso DETERMINÍSTICO (HMAC com chave secreta):
o mesmo e-mail vira sempre o mesmo e-mail falso, então JOINs e contagens por cliente
continuam funcionando, mas nenhum dado real sai de stg/prod.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path

import yaml

from . import metrics

ROOT = Path(__file__).resolve().parent.parent
FIRST = ["Ana", "Bruno", "Carla", "Diego", "Elisa", "Felipe", "Gabi", "Heitor", "Iara", "João", "Lara", "Marcos"]
LAST = ["Silva", "Souza", "Lima", "Costa", "Rocha", "Alves", "Pereira", "Gomes", "Ribeiro", "Martins"]


class Masker:
    def __init__(self, key: str | None = None) -> None:
        self.key = (key or os.environ.get("DATAFORGE_MASKING_KEY", "dev-only-masking-key")).encode()

    def _h(self, value: str, salt: str) -> str:
        return hmac.new(self.key, f"{salt}:{value}".encode(), hashlib.sha256).hexdigest()

    def mask(self, rule: str, value):
        if value is None:
            return None
        v = str(value)
        h = self._h(v, rule)
        metrics.MASKED_VALUES.labels(rule).inc()
        if rule == "email":
            return f"user_{h[:12]}@masked.example"
        if rule == "name":
            return f"{FIRST[int(h[:4], 16) % len(FIRST)]} {LAST[int(h[4:8], 16) % len(LAST)]}"
        if rule == "phone":
            digits = str(int(h[:12], 16))[-8:].rjust(8, "0")
            return f"+55 11 9{digits[:4]}-{digits[4:]}"
        if rule == "hash_id":
            return f"C{h[:10].upper()}"
        if rule == "redact":
            return "[redacted]"
        raise ValueError(f"regra de mascaramento desconhecida: {rule}")


def load_contract(name: str) -> dict:
    path = ROOT / "dataops" / "contracts" / f"{name}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


EXCLUDE = "__exclude__"


def rules_from_contracts(contracts: list[dict]) -> dict[str, dict[str, str]]:
    """{tabela: {coluna: regra}}. Tabelas em clone.exclude_tables (ex.: quarentena com o registro
    bruto em JSON) vão só com a estrutura, sem linhas: não há como mascarar campo a campo."""
    out: dict[str, dict[str, str]] = {}
    for c in contracts:
        for t in c.get("clone", {}).get("exclude_tables", []):
            out[t] = {EXCLUDE: "1"}
        table = c.get("table", c["dataset"])
        for col in c["columns"]:
            if col.get("classification") == "pii":
                out.setdefault(table, {})[col["name"]] = col.get("masking", "redact")
    return out


def all_contracts() -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted((ROOT / "dataops" / "contracts").glob("*.yaml"))]


# --------------------------------------------------------------------- cópia por engine
def _mask_row(masker: Masker, masks: dict[str, str], cols: list[str], row) -> tuple:
    return tuple(masker.mask(masks[c], v) if c in masks else v for c, v in zip(cols, row, strict=True))


def clone_mysql(src_conn, dst_conn, rules: dict[str, dict[str, str]], masker: Masker, batch: int = 1000) -> dict:
    stats = {}
    with src_conn.cursor() as s, dst_conn.cursor() as d:
        s.execute("SHOW FULL TABLES WHERE Table_type='BASE TABLE'")
        tables = [r[0] for r in s.fetchall() if not r[0].startswith("_dataforge")]
        d.execute("SET FOREIGN_KEY_CHECKS=0")
        for t in tables:
            s.execute(f"SHOW CREATE TABLE `{t}`")
            d.execute(f"DROP TABLE IF EXISTS `{t}`")
            d.execute(s.fetchone()[1])
            masks = rules.get(t, {})
            if EXCLUDE in masks:
                stats[t] = {"rows": 0, "excluded": True}
                continue
            s.execute(f"SELECT * FROM `{t}`")
            cols = [c[0] for c in s.description]
            n = 0
            while rows := s.fetchmany(batch):
                out = [_mask_row(masker, masks, cols, r) for r in rows]
                ph = ",".join(["%s"] * len(cols))
                d.executemany(f"INSERT INTO `{t}` ({','.join(f'`{c}`' for c in cols)}) VALUES ({ph})", out)
                n += len(rows)
            stats[t] = {"rows": n, "masked_columns": sorted(masks)}
        d.execute("SET FOREIGN_KEY_CHECKS=1")
    dst_conn.commit()
    return stats


def clone_postgres(src_conn, dst_conn, rules, masker: Masker, batch: int = 1000) -> dict:
    stats = {}
    tables = [r[0] for r in src_conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
        if not r[0].startswith("_dataforge")]
    for t in tables:
        cols = src_conn.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (t,)).fetchall()
        ddl = ", ".join(f'"{c}" {dt}{"" if nul == "YES" else " NOT NULL"}' for c, dt, nul in cols)
        dst_conn.execute(f'DROP TABLE IF EXISTS "{t}"')
        dst_conn.execute(f'CREATE TABLE "{t}" ({ddl})')
        names = [c[0] for c in cols]
        masks = rules.get(t, {})
        if EXCLUDE in masks:
            stats[t] = {"rows": 0, "excluded": True}
            continue
        n = 0
        with src_conn.cursor(name=f"clone_{t}") as cur:
            cur.execute(f'SELECT * FROM "{t}"')
            while rows := cur.fetchmany(batch):
                out = [_mask_row(masker, masks, names, r) for r in rows]
                with dst_conn.cursor() as w:
                    w.executemany(f'INSERT INTO "{t}" ({",".join(chr(34) + c + chr(34) for c in names)}) '
                                  f'VALUES ({",".join(["%s"] * len(names))})', out)
                n += len(rows)
        stats[t] = {"rows": n, "masked_columns": sorted(masks)}
    return stats


def clone_mongo(src_db, dst_db, rules, masker: Masker, batch: int = 1000) -> dict:
    stats = {}
    for coll in src_db.list_collection_names():
        if coll.startswith("system.") or coll == "_dataforge":
            continue
        masks = rules.get(coll, {})
        dst_db[coll].drop()
        if EXCLUDE in masks:
            stats[coll] = {"rows": 0, "excluded": True}
            continue
        buf, n = [], 0
        for doc in src_db[coll].find():
            for f, rule in masks.items():
                if f in doc:
                    doc[f] = masker.mask(rule, doc[f])
            buf.append(doc)
            if len(buf) >= batch:
                dst_db[coll].insert_many(buf)
                n += len(buf)
                buf = []
        if buf:
            dst_db[coll].insert_many(buf)
            n += len(buf)
        stats[coll] = {"rows": n, "masked_columns": sorted(masks)}
    return stats
