import hashlib

import pytest

from dataops.migrate import MigrationDrift, discover, migrate


class FakePg:
    """Conexão estilo psycopg em memória, suficiente para o migrador."""

    def __init__(self, applied=None):
        self.applied = dict(applied or {})
        self.executed = []

    def execute(self, q, args=()):
        self.executed.append(q)
        if q.startswith("SELECT version, checksum"):
            return self
        if q.startswith("INSERT INTO schema_migrations"):
            self.applied[args[0]] = args[2]
        return self

    def fetchall(self):
        return list(self.applied.items())


def test_descobre_em_ordem():
    names = [n for _, n, _ in discover("mysql")]
    assert names == sorted(names) and names[0].startswith("V001__")


def test_aplica_e_e_idempotente():
    conn = FakePg()
    first = migrate(conn, "postgres")
    assert first["applied"] == ["V001__daily_revenue.sql", "V002__lineage.sql"]
    again = migrate(conn, "postgres")
    assert again == {"applied": [], "already_applied": 2}


def test_drift_bloqueia():
    v, name, sql = discover("postgres")[0]
    conn = FakePg({v: hashlib.sha256(b"outra coisa").hexdigest()})
    with pytest.raises(MigrationDrift):
        migrate(conn, "postgres")
