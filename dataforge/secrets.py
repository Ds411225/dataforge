"""Credenciais de banco.

VaultSecrets: usa o secrets engine `database` do HashiCorp Vault. Cada banco ganha um
*role* e cada aplicação recebe usuário/senha DINÂMICOS com TTL; ao deletar o banco os
leases são revogados e os usuários somem do cluster. Nenhuma senha fica guardada na
plataforma.

LocalSecrets: fallback para desenvolvimento sem Vault (usuário estático criado pelo driver).
"""
from __future__ import annotations

import json
import secrets as pysecrets
import threading
import time
from typing import Protocol

import httpx

from .clusters import Cluster
from .drivers import DRIVERS

PLUGINS = {"mysql": "mysql-database-plugin", "postgres": "postgresql-database-plugin",
           "mongodb": "mongodb-database-plugin"}


def creation_statements(engine: str, db: str) -> list[str]:
    if engine == "mysql":
        return ["CREATE USER '{{name}}'@'%' IDENTIFIED BY '{{password}}';",
                f"GRANT ALL PRIVILEGES ON `{db}`.* TO '{{{{name}}}}'@'%';"]
    if engine == "postgres":
        return [
            "CREATE ROLE \"{{name}}\" WITH LOGIN PASSWORD '{{password}}' VALID UNTIL '{{expiration}}' "
            f"IN ROLE \"{db}_owner\";",
            f"ALTER ROLE \"{{{{name}}}}\" SET role = '{db}_owner';",
        ]
    if engine == "mongodb":
        return [json.dumps({"db": "admin", "roles": [{"role": "readWrite", "db": db}]})]
    raise ValueError(engine)


class SecretsBackend(Protocol):
    name: str

    def register(self, cluster: Cluster, engine: str, db: str) -> None: ...
    def issue(self, cluster: Cluster, engine: str, db: str) -> dict: ...
    def revoke(self, cluster: Cluster, engine: str, db: str) -> None: ...


class VaultSecrets:
    name = "vault"

    def __init__(self, addr: str, token: str, mount: str = "database", ttl: str = "1h", max_ttl: str = "24h"):
        self.http = httpx.Client(base_url=addr.rstrip("/") + "/v1", headers={"X-Vault-Token": token}, timeout=10)
        self.mount, self.ttl, self.max_ttl = mount, ttl, max_ttl
        self._configured: set[str] = set()
        self._lock = threading.Lock()

    def _req(self, method: str, path: str, **kw) -> dict:
        r = self.http.request(method, path, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"vault {method} {path}: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    def _ensure_mount(self) -> None:
        mounts = self._req("GET", "/sys/mounts")
        if f"{self.mount}/" not in mounts.get("data", mounts):
            r = self.http.post(f"/sys/mounts/{self.mount}", json={"type": "database"})
            if r.status_code >= 400 and "already in use" not in r.text:
                raise RuntimeError(f"vault mount: {r.status_code} {r.text[:200]}")

    def _ensure_connection(self, c: Cluster) -> str:
        with self._lock:  # pedidos concorrentes não podem configurar o mesmo mount/conexão em paralelo
            return self._ensure_connection_locked(c)

    def _ensure_connection_locked(self, c: Cluster) -> str:
        conn = f"df-{c.name}"
        if conn in self._configured:
            return conn
        self._ensure_mount()
        host, port = c.vault_host or c.host, c.vault_port or c.port
        if c.engine == "mysql":
            url = f"{{{{username}}}}:{{{{password}}}}@tcp({host}:{port})/"
        elif c.engine == "postgres":
            url = f"postgresql://{{{{username}}}}:{{{{password}}}}@{host}:{port}/postgres?sslmode=disable"
        else:
            url = f"mongodb://{{{{username}}}}:{{{{password}}}}@{host}:{port}/admin"
        self._req("POST", f"/{self.mount}/config/{conn}", json={
            "plugin_name": PLUGINS[c.engine], "connection_url": url, "allowed_roles": "*",
            "username": c.admin_user, "password": c.admin_password, "verify_connection": True,
        })
        self._configured.add(conn)
        return conn

    def register(self, cluster: Cluster, engine: str, db: str) -> None:
        conn = self._ensure_connection(cluster)
        self._req("POST", f"/{self.mount}/roles/{db}", json={
            "db_name": conn, "creation_statements": creation_statements(engine, db),
            "default_ttl": self.ttl, "max_ttl": self.max_ttl,
        })

    def issue(self, cluster: Cluster, engine: str, db: str) -> dict:
        data = self._req("GET", f"/{self.mount}/creds/{db}")
        return {"username": data["data"]["username"], "password": data["data"]["password"],
                "lease_id": data["lease_id"], "ttl_seconds": data["lease_duration"], "backend": "vault"}

    def revoke(self, cluster: Cluster, engine: str, db: str) -> None:
        self._req("PUT", f"/sys/leases/revoke-prefix/{self.mount}/creds/{db}")
        self.http.delete(f"/{self.mount}/roles/{db}")


class LocalSecrets:
    """Sem Vault: cria um login estático por emissão (apenas dev local)."""

    name = "local"

    def register(self, cluster: Cluster, engine: str, db: str) -> None:
        return None

    def issue(self, cluster: Cluster, engine: str, db: str) -> dict:
        user = f"df_{db[:20]}_{pysecrets.token_hex(3)}"
        pwd = pysecrets.token_urlsafe(18)
        DRIVERS[engine].create_login(cluster, db, user, pwd)
        return {"username": user, "password": pwd, "lease_id": f"local/{db}/{int(time.time())}",
                "ttl_seconds": 0, "backend": "local"}

    def revoke(self, cluster: Cluster, engine: str, db: str) -> None:
        DRIVERS[engine].drop_logins(cluster, f"df_{db[:20]}_")
