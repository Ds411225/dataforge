"""Migrations versionadas (V001__nome.sql) com checksum: um arquivo já aplicado que
foi editado depois bloqueia o deploy (drift), em vez de divergir em silêncio."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "migrations"
NAME = re.compile(r"^V(\d{3})__([a-z0-9_]+)\.sql$")


class MigrationDrift(RuntimeError):
    pass


def discover(engine: str) -> list[tuple[str, str, str]]:
    out = []
    for p in sorted((ROOT / engine).glob("V*.sql")):
        m = NAME.match(p.name)
        if not m:
            raise ValueError(f"nome de migration inválido: {p.name}")
        sql = p.read_text(encoding="utf-8")
        out.append((m.group(1), p.name, sql))
    return out


def _statements(sql: str) -> list[str]:
    return [s.strip() for s in sql.split(";") if s.strip()]


def migrate(conn, engine: str) -> dict:
    """conn: pymysql (engine=mysql) ou psycopg (engine=postgres), autocommit."""
    ph = "%s"
    exec_ = (lambda q, a=(): conn.cursor().execute(q, a)) if engine == "mysql" else conn.execute
    exec_("CREATE TABLE IF NOT EXISTS schema_migrations (version VARCHAR(10) PRIMARY KEY, "
          "name VARCHAR(200) NOT NULL, checksum CHAR(64) NOT NULL, "
          "applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    if engine == "mysql":
        cur = conn.cursor()
        cur.execute("SELECT version, checksum FROM schema_migrations")
        applied = dict(cur.fetchall())
    else:
        applied = dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
    done, skipped = [], []
    for version, name, sql in discover(engine):
        checksum = hashlib.sha256(sql.encode()).hexdigest()
        if version in applied:
            if applied[version] != checksum:
                raise MigrationDrift(f"{name} foi alterada depois de aplicada (checksum diferente)")
            skipped.append(name)
            continue
        for stmt in _statements(sql):
            exec_(stmt)
        exec_(f"INSERT INTO schema_migrations (version, name, checksum) VALUES ({ph},{ph},{ph})",
              (version, name, checksum))
        done.append(name)
    return {"applied": done, "already_applied": len(skipped)}
