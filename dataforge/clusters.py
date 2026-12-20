"""Pool de clusters por engine/ambiente.

dev/stg usam clusters compartilhados (multi-tenant: um banco lógico isolado por pedido,
com usuários próprios). prod usa instância dedicada criada por Terraform.
O arquivo de clusters vem de DATAFORGE_CLUSTERS (YAML); as senhas de admin vêm de
variáveis de ambiente referenciadas por `admin_password_env`, nunca do arquivo.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import yaml


@dataclass
class Cluster:
    name: str
    engine: str
    host: str
    port: int
    admin_user: str
    admin_password_env: str
    environments: list[str] = field(default_factory=lambda: ["dev", "stg"])
    public_host: str | None = None  # como os clientes enxergam o cluster
    public_port: int | None = None
    vault_host: str | None = None  # como o Vault enxerga o cluster (rede interna)
    vault_port: int | None = None
    capacity: int = 50

    @property
    def admin_password(self) -> str:
        return os.environ.get(self.admin_password_env, "")

    @property
    def client_host(self) -> str:
        return self.public_host or self.host

    @property
    def client_port(self) -> int:
        return self.public_port or self.port


def load_clusters(path: str | None = None) -> list[Cluster]:
    path = path or os.environ.get("DATAFORGE_CLUSTERS", "clusters.yaml")
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return [Cluster(**c) for c in raw.get("clusters", [])]
