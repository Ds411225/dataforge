"""Guardrails do autosserviço: políticas como código avaliadas ANTES de provisionar.

Cada regra devolve uma Violation com mensagem acionável. O pedido só segue se a lista
vier vazia, então o time descobre o problema no formulário (Backstage/Jenkins), não
num incidente.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import estimate_monthly_cost
from .models import DatabaseRequest, Violation


@dataclass
class PolicyConfig:
    team_monthly_budget_usd: dict[str, float] = field(default_factory=dict)
    default_team_budget_usd: float = 400.0
    max_databases_per_team_env: int = 5
    prod_min_backup_days: int = 7
    pii_min_backup_days: int = 7
    reserved_names: frozenset[str] = frozenset({"mysql", "sys", "information_schema", "performance_schema",
                                                 "postgres", "admin", "config", "local", "template0", "template1"})


def evaluate(req: DatabaseRequest, existing: list[dict], cfg: PolicyConfig) -> list[Violation]:
    """existing = bancos ativos (não deletados) já registrados, para quota e unicidade."""
    v: list[Violation] = []

    if req.name in cfg.reserved_names:
        v.append(Violation(rule="naming.reserved", message=f"'{req.name}' é um nome reservado da engine"))

    if any(d["name"] == req.name and d["environment"] == req.environment for d in existing):
        v.append(Violation(rule="naming.unique",
                           message=f"já existe um banco '{req.name}' em {req.environment}"))

    if not req.encryption_at_rest:
        if req.environment == "prod" or req.data_classification in ("confidential", "pii"):
            v.append(Violation(rule="security.encryption",
                               message="criptografia em repouso é obrigatória em prod e para dados confidential/pii"))

    if req.environment == "prod":
        if req.backup_retention_days < cfg.prod_min_backup_days:
            v.append(Violation(rule="resilience.backup",
                               message=f"prod exige backup_retention_days >= {cfg.prod_min_backup_days}"))
        if not req.high_availability:
            v.append(Violation(rule="resilience.ha", message="prod exige high_availability=true (Multi-AZ)"))

    if req.data_classification == "pii":
        if req.backup_retention_days < cfg.pii_min_backup_days:
            v.append(Violation(rule="lgpd.backup",
                               message=f"dados pii exigem backup_retention_days >= {cfg.pii_min_backup_days}"))
        if req.environment == "dev":
            v.append(Violation(rule="lgpd.pii_in_dev",
                               message="dados pii não podem ir para dev; use um clone mascarado "
                                       "(POST /databases/{id}/clone)"))

    if req.environment == "dev" and req.plan == "large":
        v.append(Violation(rule="finops.dev_size", message="dev permite no máximo o plano medium"))

    same_env = [d for d in existing if d["team"] == req.team and d["environment"] == req.environment]
    if len(same_env) >= cfg.max_databases_per_team_env:
        v.append(Violation(rule="quota.count",
                           message=f"time {req.team} já tem {len(same_env)} bancos em {req.environment} "
                                   f"(limite {cfg.max_databases_per_team_env})"))

    budget = cfg.team_monthly_budget_usd.get(req.team, cfg.default_team_budget_usd)
    current = sum(d.get("monthly_cost_usd", 0.0) for d in existing if d["team"] == req.team)
    new_cost = estimate_monthly_cost(req.engine, req.plan, req.environment, req.high_availability)
    if current + new_cost > budget:
        v.append(Violation(rule="finops.budget",
                           message=f"custo estimado US$ {current + new_cost:.2f}/mês passa do orçamento "
                                   f"do time ({budget:.2f})"))
    return v
