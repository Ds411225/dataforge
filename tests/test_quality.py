from datetime import UTC, datetime, timedelta

from dataforge.masking import load_contract
from dataops.quality import ContractValidator

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def row(**kw):
    base = {"order_id": "ORD-00000001", "customer_id": "C1", "customer_email": "a@b.com.br",
            "customer_name": "Ana", "customer_phone": "", "amount_brl": "10.50", "currency": "BRL",
            "status": "APPROVED", "created_at": (NOW - timedelta(hours=1)).isoformat()}
    return base | kw


V = ContractValidator(load_contract("orders"), now=NOW)


def test_linha_valida():
    assert V.check_row(row()) == []


def test_regras():
    assert V.check_row(row(customer_email="a#b.com")) == ["customer_email:pattern"]
    assert V.check_row(row(currency="BTC")) == ["currency:allowed"]
    assert V.check_row(row(amount_brl="-1")) == ["amount_brl:min"]
    assert V.check_row(row(amount_brl="abc")) == ["amount_brl:type"]
    assert V.check_row(row(customer_name="")) == ["customer_name:required"]
    assert V.check_row(row(created_at=(NOW + timedelta(days=1)).isoformat())) == ["created_at:future"]
    assert V.check_row(row(created_at=(NOW - timedelta(days=10)).isoformat())) == ["created_at:stale"]


def test_duplicidade_no_lote():
    good, bad = V.validate([row(), row(), row(order_id="ORD-00000002")])
    assert len(good) == 2 and bad[0][2] == ["order_id:duplicate"]


def test_gate_configurado_no_contrato():
    assert V.max_bad_ratio == 0.05
