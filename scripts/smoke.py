"""Smoke test pós-provisionamento: pede credencial dinâmica e faz escrita/leitura no banco."""
from __future__ import annotations

import argparse
import sys
import uuid

import httpx


def smoke(api: str, db_id: str, user: str = "smoke") -> dict:
    c = httpx.Client(base_url=api, timeout=30, headers={"X-User": user})
    cred = c.post(f"/databases/{db_id}/credentials").raise_for_status().json()
    token = uuid.uuid4().hex[:8]
    if cred["engine"] == "mysql":
        import pymysql

        conn = pymysql.connect(host=cred["host"], port=cred["port"], user=cred["username"],
                               password=cred["password"], database=cred["database"], autocommit=True)
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS _smoke (k VARCHAR(16) PRIMARY KEY)")
            cur.execute("INSERT INTO _smoke VALUES (%s)", (token,))
            cur.execute("SELECT COUNT(*) FROM _smoke WHERE k=%s", (token,))
            ok = cur.fetchone()[0] == 1
            cur.execute("DROP TABLE _smoke")
        conn.close()
    elif cred["engine"] == "postgres":
        import psycopg

        with psycopg.connect(host=cred["host"], port=cred["port"], user=cred["username"], password=cred["password"],
                             dbname=cred["database"], autocommit=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS _smoke (k TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO _smoke VALUES (%s)", (token,))
            ok = conn.execute("SELECT COUNT(*) FROM _smoke WHERE k=%s", (token,)).fetchone()[0] == 1
            conn.execute("DROP TABLE _smoke")
    else:
        import pymongo

        cli = pymongo.MongoClient(host=cred["host"], port=cred["port"], username=cred["username"],
                                  password=cred["password"], authSource="admin", serverSelectionTimeoutMS=5000)
        col = cli[cred["database"]]["_smoke"]
        col.insert_one({"_id": token})
        ok = col.count_documents({"_id": token}) == 1
        col.drop()
        cli.close()
    return {"ok": ok, "username": cred["username"], "ttl_seconds": cred["ttl_seconds"], "backend": cred["backend"]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--id", required=True)
    a = ap.parse_args()
    res = smoke(a.api, a.id)
    print(res)
    sys.exit(0 if res["ok"] else 1)
