from fastapi.testclient import TestClient

from dataforge import main
from dataforge.engine import Engine
from dataforge.store import Store
from tests.fakes import FakeConfigurator, FakeDriver, FakeSecrets, clusters
from tests.test_engine import FakePlanner


def client():
    drv = FakeDriver()
    eng = Engine(Store(), clusters(), FakeSecrets(), FakeConfigurator(), planner=FakePlanner(), backoff_s=0,
                 drivers={"mysql": drv, "postgres": drv, "mongodb": drv})
    main.app.state.engine = eng
    return TestClient(main.app), eng


def test_catalogo_e_policy_check():
    c, _ = client()
    assert {o["engine"] for o in c.get("/catalog").json()} == {"mysql", "postgres", "mongodb"}
    r = c.post("/policy/check", json={"name": "x_db", "team": "payments", "engine": "mysql", "environment": "prod"})
    assert r.json()["allowed"] is False


def test_ciclo_http():
    c, eng = client()
    r = c.post("/databases", json={"name": "ledger", "team": "payments", "engine": "mysql"},
               headers={"X-User": "ana", "Idempotency-Key": "abc"})
    assert r.status_code == 202
    db = r.json()["id"]
    assert c.post("/databases", json={"name": "ledger", "team": "payments", "engine": "mysql"},
                  headers={"Idempotency-Key": "abc"}).status_code == 200
    eng.wait(db)
    assert c.get(f"/databases/{db}").json()["state"] == "READY"
    assert c.post(f"/databases/{db}/credentials").json()["ttl_seconds"] == 3600
    assert c.post(f"/databases/{db}/approve").status_code == 409
    assert c.delete(f"/databases/{db}").json()["state"] == "DELETED"
    assert "dataforge_requests_total" in c.get("/metrics").text


def test_policy_422():
    c, _ = client()
    r = c.post("/databases", json={"name": "ledger", "team": "payments", "engine": "mysql", "environment": "prod"})
    assert r.status_code == 422 and r.json()["error"] == "policy_denied"
