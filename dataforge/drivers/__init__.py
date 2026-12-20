"""Drivers de engine: criam/removem o banco lógico num cluster compartilhado.

Todas as operações são idempotentes (IF NOT EXISTS / IF EXISTS): o motor pode
repetir um passo depois de uma falha parcial sem deixar lixo nem quebrar.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager

from ..clusters import Cluster

SAFE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class DriverError(RuntimeError):
    """Erro transitório ou permanente ao falar com o cluster."""


def _safe(name: str) -> str:
    if not SAFE.match(name):
        raise ValueError(f"identificador inválido: {name!r}")
    return name


class MySQLDriver:
    engine = "mysql"

    @contextmanager
    def admin(self, c: Cluster, database: str | None = None) -> Iterator:
        import pymysql

        try:
            conn = pymysql.connect(host=c.host, port=c.port, user=c.admin_user, password=c.admin_password,
                                   database=database, connect_timeout=3, autocommit=True)
        except pymysql.MySQLError as exc:
            raise DriverError(f"{c.name}: {exc}") from exc
        try:
            yield conn
        finally:
            conn.close()

    def ping(self, c: Cluster) -> None:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")

    def create(self, c: Cluster, db: str) -> None:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{_safe(db)}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")

    def exists(self, c: Cluster, db: str) -> bool:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name=%s", (db,))
            return cur.fetchone() is not None

    def drop(self, c: Cluster, db: str) -> None:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute("SET SESSION lock_wait_timeout = 15")
            cur.execute(f"DROP DATABASE IF EXISTS `{_safe(db)}`")
            cur.execute("DROP USER IF EXISTS %s@'%%'", (f"mon_{db[:24]}",))

    def create_login(self, c: Cluster, db: str, user: str, password: str) -> None:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (user, password))
            cur.execute(f"GRANT ALL PRIVILEGES ON `{_safe(db)}`.* TO %s@'%%'", (user,))

    def drop_logins(self, c: Cluster, prefix: str) -> int:
        with self.admin(c) as conn, conn.cursor() as cur:
            cur.execute("SELECT user, host FROM mysql.user WHERE user LIKE %s", (prefix + "%",))
            rows = cur.fetchall()
            for user, host in rows:
                cur.execute("DROP USER IF EXISTS %s@%s", (user, host))
            return len(rows)


class PostgresDriver:
    engine = "postgres"

    @contextmanager
    def admin(self, c: Cluster, database: str = "postgres") -> Iterator:
        import psycopg

        try:
            conn = psycopg.connect(host=c.host, port=c.port, user=c.admin_user, password=c.admin_password,
                                   dbname=database, connect_timeout=3, autocommit=True)
        except psycopg.Error as exc:
            raise DriverError(f"{c.name}: {exc}") from exc
        try:
            yield conn
        finally:
            conn.close()

    def ping(self, c: Cluster) -> None:
        with self.admin(c) as conn:
            conn.execute("SELECT 1")

    def create(self, c: Cluster, db: str) -> None:
        with self.admin(c) as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,)).fetchone():
                conn.execute(f'CREATE DATABASE "{_safe(db)}"')

    def exists(self, c: Cluster, db: str) -> bool:
        with self.admin(c) as conn:
            return conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,)).fetchone() is not None

    def drop(self, c: Cluster, db: str) -> None:
        with self.admin(c) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{_safe(db)}" WITH (FORCE)')
            conn.execute(f'DROP ROLE IF EXISTS "{_safe(db)}_owner"')
            conn.execute(f'DROP ROLE IF EXISTS "mon_{db[:40]}"')

    def create_login(self, c: Cluster, db: str, user: str, password: str) -> None:
        from psycopg import sql

        with self.admin(c) as conn:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (user,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                    sql.Identifier(_safe(user)), sql.Literal(password), sql.Identifier(_safe(db) + "_owner")))
                conn.execute(sql.SQL("ALTER ROLE {} SET role = {}").format(
                    sql.Identifier(user), sql.Literal(db + "_owner")))

    def drop_logins(self, c: Cluster, prefix: str) -> int:
        with self.admin(c) as conn:
            rows = conn.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE %s", (prefix + "%",)).fetchall()
            for (role,) in rows:
                conn.execute(f'DROP ROLE IF EXISTS "{role}"')
            return len(rows)


class MongoDriver:
    engine = "mongodb"

    def _client(self, c: Cluster):
        import pymongo

        return pymongo.MongoClient(host=c.host, port=c.port, username=c.admin_user, password=c.admin_password,
                                   authSource="admin", serverSelectionTimeoutMS=3000)

    @contextmanager
    def admin(self, c: Cluster, database: str | None = None) -> Iterator:
        import pymongo.errors

        client = self._client(c)
        try:
            client.admin.command("ping")
            yield client
        except pymongo.errors.PyMongoError as exc:
            raise DriverError(f"{c.name}: {exc}") from exc
        finally:
            client.close()

    def ping(self, c: Cluster) -> None:
        with self.admin(c):
            pass

    def create(self, c: Cluster, db: str) -> None:
        with self.admin(c) as client:
            meta = client[_safe(db)]["_dataforge"]
            meta.update_one({"_id": "meta"}, {"$setOnInsert": {"created_by": "dataforge"}}, upsert=True)

    def exists(self, c: Cluster, db: str) -> bool:
        with self.admin(c) as client:
            return db in client.list_database_names()

    def drop(self, c: Cluster, db: str) -> None:
        with self.admin(c) as client:
            for u in client[_safe(db)].command("usersInfo").get("users", []):
                client[db].command("dropUser", u["user"])
            client.drop_database(db)
            if client.admin.command("usersInfo", f"mon_{db[:40]}")["users"]:
                client.admin.command("dropUser", f"mon_{db[:40]}")

    def create_login(self, c: Cluster, db: str, user: str, password: str) -> None:
        with self.admin(c) as client:
            if not client.admin.command("usersInfo", user)["users"]:
                client.admin.command("createUser", user, pwd=password, roles=[{"role": "readWrite", "db": db}])

    def drop_logins(self, c: Cluster, prefix: str) -> int:
        with self.admin(c) as client:
            users = [u["user"] for u in client.admin.command("usersInfo")["users"] if u["user"].startswith(prefix)]
            for u in users:
                client.admin.command("dropUser", u)
            return len(users)


DRIVERS = {"mysql": MySQLDriver(), "postgres": PostgresDriver(), "mongodb": MongoDriver()}
