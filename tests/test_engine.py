import pytest

from dataforge.engine import Engine, InvalidTransition, PolicyDenied
from dataforge.models import DatabaseRequest
from dataforge.store import Store
from tests.fakes import FakeConfigurator, FakeDriver, FakeSecrets, clusters


class FakePlanner:
    def plan(self, record, physical):
        return {"tfvars": f"{record['id']}.auto.tfvars.json", "validated": True}


def make(driver=None, configurator=None):
    drv = driver or FakeDriver()
    sec = FakeSecrets()
    eng = Engine(Store(), clusters(), sec, configurator or FakeConfigurator(), planner=FakePlanner(),
                 backoff_s=0, drivers={"mysql": drv, "postgres": drv, "mongodb": drv})
    return eng, drv, sec


def req(**kw):
    base = {"name": "ledger", "team": "payments", "engine": "mysql"}
    return DatabaseRequest(**(base | kw))


def test_fluxo_feliz_ready_com_secrets_e_ansible():
    eng, drv, sec = make()
    rec = eng.wait(eng.submit(req(), "ana")["id"])
    assert rec["state"] == "READY"
    assert rec["physical_name"] == "payments_ledger_dev"
    assert "payments_ledger_dev" in sec.roles
    events = [e["event"] for e in eng.store.audit_log(rec["id"])]
    assert events == ["request.created", "provision.created", "configure.ansible", "configure.secrets",
                      "provision.ready"]


def test_idempotencia_mesma_chave_mesmo_banco():
    eng, drv, _ = make()
    a = eng.submit(req(), "ana", "k-1")
    b = eng.submit(req(), "ana", "k-1")
    assert a["id"] == b["id"] and b["idempotent_replay"]
    eng.wait(a["id"])
    assert sum(1 for c in drv.calls if c[0] == "create") == 1


def test_balanceia_entre_clusters():
    eng, *_ = make()
    ids = [eng.submit(req(name=f"db_{i}"), "ana")["id"] for i in range(4)]
    used = [eng.wait(i)["cluster"] for i in ids]
    assert set(used) == {"mysql-a", "mysql-b"}


def test_retry_transitorio_recupera():
    eng, drv, _ = make(driver=FakeDriver(fail_times=2))
    rec = eng.wait(eng.submit(req(), "ana")["id"])
    assert rec["state"] == "READY" and rec["attempts"] == 3


def test_cluster_fora_falha_sem_lixo():
    eng, drv, sec = make(driver=FakeDriver(down={"mysql-legacy"}))
    rec = eng.wait(eng.submit(req(cluster="mysql-legacy"), "ana")["id"])
    assert rec["state"] == "FAILED" and rec["attempts"] == 3
    assert not any(c[0] == "create" for c in drv.calls)


def test_falha_no_ansible_faz_rollback():
    eng, drv, sec = make(configurator=FakeConfigurator(fail=True))
    rec = eng.wait(eng.submit(req(), "ana")["id"])
    assert rec["state"] == "FAILED"
    assert rec["artifacts"]["rollback"] == ["secrets.revoke", "driver.drop"]
    assert drv.dbs["mysql-a"] == set() or drv.dbs.get("mysql-b") == set()


def test_policy_negado_nao_cria_registro():
    eng, *_ = make()
    with pytest.raises(PolicyDenied) as exc:
        eng.submit(req(environment="prod"), "ana")
    assert {v.rule for v in exc.value.violations} >= {"resilience.ha", "resilience.backup"}
    assert eng.store.list() == []


def test_prod_four_eyes_e_planned():
    eng, *_ = make()
    rec = eng.submit(req(environment="prod", high_availability=True, backup_retention_days=14), "ana")
    assert rec["state"] == "AWAITING_APPROVAL"
    with pytest.raises(InvalidTransition):
        eng.approve(rec["id"], "ana")
    rec = eng.approve(rec["id"], "bia")
    assert rec["state"] == "PLANNED" and rec["artifacts"]["terraform"]["validated"]


def test_delete_revoga_e_remove():
    eng, drv, sec = make()
    rec = eng.wait(eng.submit(req(), "ana")["id"])
    creds = eng.credentials(rec["id"], "app")
    assert creds["username"] == "v-payments_ledger_dev" and creds["ttl_seconds"] == 3600
    eng.delete(rec["id"], "ana")
    assert eng.store.get(rec["id"])["state"] == "DELETED"
    assert "payments_ledger_dev" in sec.revoked
    with pytest.raises(InvalidTransition):
        eng.credentials(rec["id"], "app")
