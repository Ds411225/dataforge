from dataforge.masking import EXCLUDE, Masker, all_contracts, rules_from_contracts


def test_deterministico_preserva_joins():
    m = Masker("k")
    assert m.mask("email", "ana@x.com") == m.mask("email", "ana@x.com")
    assert m.mask("email", "ana@x.com") != m.mask("email", "bia@x.com")


def test_chave_diferente_gera_valor_diferente():
    assert Masker("k1").mask("email", "ana@x.com") != Masker("k2").mask("email", "ana@x.com")


def test_formatos():
    m = Masker("k")
    assert m.mask("email", "a@b.com").endswith("@masked.example")
    assert m.mask("phone", "+55 51 99999-0000").startswith("+55 11 9")
    assert m.mask("hash_id", "C001").startswith("C")
    assert len(m.mask("name", "Fulano de Tal").split()) == 2
    assert m.mask("email", None) is None


def test_regras_vem_do_contrato():
    rules = rules_from_contracts(all_contracts())
    assert rules["orders"] == {"customer_id": "hash_id", "customer_email": "email", "customer_name": "name",
                               "customer_phone": "phone"}
    assert EXCLUDE in rules["orders_quarantine"]
