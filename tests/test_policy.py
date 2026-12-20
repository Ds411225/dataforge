from dataforge.catalog import estimate_monthly_cost
from dataforge.models import DatabaseRequest
from dataforge.policy import PolicyConfig, evaluate

CFG = PolicyConfig()


def rules(req, existing=()):
    return {v.rule for v in evaluate(req, list(existing), CFG)}


def test_dev_basico_passa():
    assert rules(DatabaseRequest(name="ledger", team="payments", engine="mysql")) == set()


def test_prod_exige_ha_backup_e_criptografia():
    r = rules(DatabaseRequest(name="ledger", team="payments", engine="postgres", environment="prod",
                              encryption_at_rest=False))
    assert {"resilience.ha", "resilience.backup", "security.encryption"} <= r


def test_prod_completo_passa():
    req = DatabaseRequest(name="ledger", team="payments", engine="postgres", environment="prod",
                          high_availability=True, backup_retention_days=14)
    assert rules(req) == set()


def test_pii_nao_vai_para_dev():
    r = rules(DatabaseRequest(name="customers", team="crm", engine="mysql", data_classification="pii",
                              backup_retention_days=7))
    assert "lgpd.pii_in_dev" in r


def test_pii_exige_backup_7_dias():
    r = rules(DatabaseRequest(name="customers", team="crm", engine="mysql", environment="stg",
                              data_classification="pii"))
    assert r == {"lgpd.backup"}


def test_nome_reservado_e_unicidade():
    assert "naming.reserved" in rules(DatabaseRequest(name="mysql", team="payments", engine="mysql"))
    existing = [{"name": "ledger", "team": "x", "environment": "dev", "monthly_cost_usd": 1}]
    assert "naming.unique" in rules(DatabaseRequest(name="ledger", team="payments", engine="mysql"), existing)


def test_quota_por_time_e_ambiente():
    existing = [{"name": f"db{i}", "team": "payments", "environment": "dev", "monthly_cost_usd": 1} for i in range(5)]
    assert "quota.count" in rules(DatabaseRequest(name="ledger", team="payments", engine="mysql"), existing)


def test_orcamento_finops():
    existing = [{"name": "big", "team": "payments", "environment": "stg", "monthly_cost_usd": 390.0}]
    req = DatabaseRequest(name="ledger", team="payments", engine="postgres", environment="stg", plan="medium")
    assert "finops.budget" in rules(req, existing)


def test_dev_nao_aceita_large():
    assert "finops.dev_size" in rules(DatabaseRequest(name="ledger", team="payments", engine="mysql", plan="large"))


def test_custo_ha_dobra_e_dev_desconta():
    assert estimate_monthly_cost("mysql", "small", "prod", True) == 58.0
    assert estimate_monthly_cost("mysql", "small", "dev", False) == 13.05


def test_nome_invalido_rejeitado():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DatabaseRequest(name="Ledger-01", team="payments", engine="mysql")
