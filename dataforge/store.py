"""Estado dos pedidos + trilha de auditoria (SQLite; em produção seria o Postgres da plataforma)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS databases (
                id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE, name TEXT, team TEXT,
                engine TEXT, plan TEXT, environment TEXT, state TEXT, request TEXT,
                cluster TEXT, physical_name TEXT, endpoint TEXT, monthly_cost_usd REAL,
                attempts INTEGER DEFAULT 0, error TEXT, artifacts TEXT DEFAULT '{}',
                created_at REAL, updated_at REAL, ready_seconds REAL);
            CREATE TABLE IF NOT EXISTS audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, db_id TEXT, actor TEXT,
                event TEXT, detail TEXT);
            """
        )

    def create(self, req: dict, idem_key: str | None, monthly_cost: float, state: str) -> dict:
        with self._lock:
            if idem_key:
                row = self._db.execute("SELECT * FROM databases WHERE idempotency_key=?", (idem_key,)).fetchone()
                if row:
                    return self._row(row) | {"replayed": True}
            db_id = "db-" + uuid.uuid4().hex[:10]
            now = time.time()
            self._db.execute(
                "INSERT INTO databases (id, idempotency_key, name, team, engine, plan, environment, state, request,"
                " monthly_cost_usd, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (db_id, idem_key, req["name"], req["team"], req["engine"], req["plan"], req["environment"], state,
                 json.dumps(req), monthly_cost, now, now),
            )
            return self.get(db_id)

    def update(self, db_id: str, **fields: Any) -> dict:
        with self._lock:
            if "artifacts" in fields and isinstance(fields["artifacts"], dict):
                fields["artifacts"] = json.dumps(fields["artifacts"])
            fields["updated_at"] = time.time()
            cols = ", ".join(f"{k}=?" for k in fields)
            self._db.execute(f"UPDATE databases SET {cols} WHERE id=?", (*fields.values(), db_id))
            return self.get(db_id)

    def get(self, db_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM databases WHERE id=?", (db_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, include_deleted: bool = False) -> list[dict]:
        q = "SELECT * FROM databases" + ("" if include_deleted else " WHERE state NOT IN ('DELETED','FAILED')")
        return [self._row(r) for r in self._db.execute(q + " ORDER BY created_at").fetchall()]

    def audit(self, db_id: str | None, actor: str, event: str, detail: dict | None = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit (ts, db_id, actor, event, detail) VALUES (?,?,?,?,?)",
                             (time.time(), db_id, actor, event, json.dumps(detail or {})))

    def audit_log(self, db_id: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM audit", ()
        if db_id:
            q, args = q + " WHERE db_id=?", (db_id,)
        return [dict(r) | {"detail": json.loads(r["detail"])} for r in self._db.execute(q + " ORDER BY seq", args)]

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["request"] = json.loads(d["request"])
        d["artifacts"] = json.loads(d["artifacts"] or "{}")
        d.pop("idempotency_key", None)
        return d
