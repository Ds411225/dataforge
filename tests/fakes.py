from contextlib import contextmanager

from dataforge.clusters import Cluster
from dataforge.drivers import DriverError


class FakeDriver:
    def __init__(self, down: set[str] | None = None, fail_times: int = 0):
        self.dbs: dict[str, set[str]] = {}
        self.down = down or set()
        self.fail_times = fail_times
        self.calls = []

    def ping(self, c: Cluster):
        if c.name in self.down:
            raise DriverError(f"{c.name} down")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise DriverError("timeout transitório")

    def create(self, c, db):
        self.calls.append(("create", c.name, db))
        self.dbs.setdefault(c.name, set()).add(db)

    def drop(self, c, db):
        self.calls.append(("drop", c.name, db))
        self.dbs.get(c.name, set()).discard(db)

    @contextmanager
    def admin(self, c, database=None):
        yield None


class FakeSecrets:
    name = "fake"

    def __init__(self):
        self.roles, self.revoked = set(), []

    def register(self, c, engine, db):
        self.roles.add(db)

    def issue(self, c, engine, db):
        return {"username": f"v-{db}", "password": "x", "lease_id": f"database/creds/{db}/1",
                "ttl_seconds": 3600, "backend": "fake"}

    def revoke(self, c, engine, db):
        self.revoked.append(db)
        self.roles.discard(db)


class FakeConfigurator:
    def __init__(self, fail=False):
        self.fail, self.runs = fail, []

    def run(self, cluster, record, physical):
        if self.fail:
            raise RuntimeError("ansible: tarefa falhou")
        self.runs.append(physical)
        return {"playbook": f"configure-{cluster.engine}.yml", "recap": "ok=3 changed=3 failed=0"}


def clusters():
    return [
        Cluster("mysql-a", "mysql", "h", 3306, "root", "X"),
        Cluster("mysql-b", "mysql", "h", 3307, "root", "X"),
        Cluster("mysql-legacy", "mysql", "h", 3399, "root", "X", environments=[]),
        Cluster("pg-a", "postgres", "h", 5432, "postgres", "X"),
        Cluster("mongo-a", "mongodb", "h", 27017, "root", "X"),
    ]
