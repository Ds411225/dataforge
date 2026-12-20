"""Catálogo de serviços de banco de dados (o que o time pode pedir no autosserviço).

Cada oferta descreve engine, versão, planos (tamanho) e o custo estimado por mês,
usado tanto para FinOps (tag de custo no recurso) quanto para quotas por time.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ENVIRONMENTS = ("dev", "stg", "prod")


@dataclass(frozen=True)
class Plan:
    name: str
    vcpu: float
    memory_gb: int
    storage_gb: int
    max_connections: int
    monthly_cost_usd: float
    aws_instance_class: str


@dataclass(frozen=True)
class Offering:
    engine: str
    version: str
    description: str
    plans: dict[str, Plan] = field(default_factory=dict)
    aws_service: str = "rds"


def _plans(prefix: str, base_cost: float) -> dict[str, Plan]:
    return {
        "small": Plan("small", 0.5, 2, 20, 50, round(base_cost, 2), f"db.t4g.small"),
        "medium": Plan("medium", 2, 8, 100, 200, round(base_cost * 4.2, 2), f"db.m7g.large"),
        "large": Plan("large", 4, 16, 500, 800, round(base_cost * 9.8, 2), f"db.r7g.xlarge"),
    }


CATALOG: dict[str, Offering] = {
    "mysql": Offering("mysql", "8.4", "MySQL 8.4 LTS (InnoDB, binlog ROW, TLS)", _plans("mysql", 29.0)),
    "postgres": Offering("postgres", "16", "PostgreSQL 16 (pgaudit, pg_stat_statements)", _plans("pg", 31.0)),
    "mongodb": Offering(
        "mongodb", "7.0", "MongoDB 7 (replica set, auth SCRAM)", _plans("mongo", 42.0), aws_service="docdb"
    ),
}


def get_plan(engine: str, plan: str) -> Plan:
    if engine not in CATALOG:
        raise KeyError(f"engine desconhecida: {engine}")
    offering = CATALOG[engine]
    if plan not in offering.plans:
        raise KeyError(f"plano desconhecido para {engine}: {plan}")
    return offering.plans[plan]


def estimate_monthly_cost(engine: str, plan: str, environment: str, ha: bool) -> float:
    """Custo mensal estimado (USD). Prod com HA = Multi-AZ (2x); dev desliga fora do horário (0.45x)."""
    cost = get_plan(engine, plan).monthly_cost_usd
    if ha:
        cost *= 2
    if environment == "dev":
        cost *= 0.45
    return round(cost, 2)


def as_dict() -> list[dict]:
    out = []
    for o in CATALOG.values():
        out.append(
            {
                "engine": o.engine,
                "version": o.version,
                "description": o.description,
                "plans": {
                    p.name: {
                        "vcpu": p.vcpu,
                        "memory_gb": p.memory_gb,
                        "storage_gb": p.storage_gb,
                        "max_connections": p.max_connections,
                        "monthly_cost_usd": p.monthly_cost_usd,
                    }
                    for p in o.plans.values()
                },
            }
        )
    return out
