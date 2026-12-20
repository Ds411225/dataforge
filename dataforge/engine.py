"""Motor de provisionamento: máquina de estados com retries, rollback e aprovação.

    REQUESTED ─► PROVISIONING ─► CONFIGURING ─► READY
        │              │  (retry c/ backoff, troca de cluster)
        │              └────────► FAILED (rollback: drop + revoga credenciais)
        └─(prod)─► AWAITING_APPROVAL ─(approve, outra pessoa)─► PLANNED (tfvars + validate)
    READY/PLANNED ─► DELETING ─► DELETED
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor

from . import metrics
from .catalog import estimate_monthly_cost
from .clusters import Cluster
from .configure import ConfigureError, TerraformPlanner
from .drivers import DRIVERS, DriverError
from .models import DatabaseRequest, State, Violation
from .policy import PolicyConfig, evaluate
from .secrets import SecretsBackend
from .store import Store

log = logging.getLogger("dataforge.engine")


class PolicyDenied(Exception):
    def __init__(self, violations: list[Violation]):
        super().__init__("; ".join(v.message for v in violations))
        self.violations = violations


class InvalidTransition(Exception):
    pass


def physical_name(req: dict) -> str:
    return f"{req['team']}_{req['name']}_{req['environment']}"[:63]


class Engine:
    def __init__(self, store: Store, clusters: list[Cluster], secrets: SecretsBackend, configurator,
                 planner: TerraformPlanner | None = None, policy: PolicyConfig | None = None,
                 max_attempts: int = 3, backoff_s: float = 0.5, workers: int = 4, drivers=None) -> None:
        self.store, self.clusters, self.secrets = store, clusters, secrets
        self.configurator = configurator
        self.planner = planner or TerraformPlanner()
        self.policy = policy or PolicyConfig()
        self.max_attempts, self.backoff_s = max_attempts, backoff_s
        self.drivers = drivers or DRIVERS
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="provision")
        self.futures: dict[str, Future] = {}

    # ------------------------------------------------------------------ pedidos
    def submit(self, req: DatabaseRequest, actor: str, idem_key: str | None = None) -> dict:
        if idem_key and (prev := self.store.by_idempotency_key(idem_key)):
            return prev | {"idempotent_replay": True}
        existing = self.store.list()
        violations = evaluate(req, existing, self.policy)
        if violations:
            metrics.POLICY_DENIALS.labels(*[v.rule for v in violations[:1]]).inc()
            for v in violations:
                self.store.audit(None, actor, "policy.denied", {"rule": v.rule, "name": req.name})
            raise PolicyDenied(violations)
        cost = estimate_monthly_cost(req.engine, req.plan, req.environment, req.high_availability)
        initial = State.AWAITING_APPROVAL if req.environment == "prod" else State.REQUESTED
        rec = self.store.create(req.model_dump() | {"requested_by": actor}, idem_key, cost, initial.value)
        self.store.audit(rec["id"], actor, "request.created", {"state": initial.value, "cost_usd": cost})
        metrics.REQUESTS.labels(req.engine, req.environment).inc()
        if initial == State.REQUESTED:
            self.futures[rec["id"]] = self.pool.submit(self._provision, rec["id"])
        return rec

    def approve(self, db_id: str, approver: str) -> dict:
        rec = self._get(db_id)
        if rec["state"] != State.AWAITING_APPROVAL.value:
            raise InvalidTransition(f"{db_id} está em {rec['state']}, não aguarda aprovação")
        if approver == rec["request"].get("requested_by"):
            raise InvalidTransition("four-eyes: quem pediu não pode aprovar o próprio pedido")
        self.store.audit(db_id, approver, "request.approved")
        physical = physical_name(rec["request"])
        try:
            plan = self.planner.plan(rec, physical)
        except ConfigureError as exc:
            self.store.audit(db_id, "engine", "plan.failed", {"error": str(exc)[:300]})
            return self.store.update(db_id, state=State.FAILED.value, error=str(exc)[:500])
        self.store.audit(db_id, "engine", "plan.rendered", plan)
        return self.store.update(db_id, state=State.PLANNED.value, physical_name=physical,
                                 artifacts={"terraform": plan})

    def delete(self, db_id: str, actor: str) -> dict:
        rec = self._get(db_id)
        if rec["state"] not in (State.READY.value, State.PLANNED.value, State.AWAITING_APPROVAL.value):
            raise InvalidTransition(f"não dá para deletar em {rec['state']}")
        self.store.update(db_id, state=State.DELETING.value)
        self.store.audit(db_id, actor, "delete.started")
        if rec["state"] == State.READY.value:
            c = self._cluster(rec["cluster"])
            self.secrets.revoke(c, rec["engine"], rec["physical_name"])
            self.drivers[rec["engine"]].drop(c, rec["physical_name"])
            metrics.ACTIVE.labels(rec["engine"], rec["environment"]).dec()
        self.store.audit(db_id, actor, "delete.done")
        return self.store.update(db_id, state=State.DELETED.value)

    def credentials(self, db_id: str, actor: str) -> dict:
        rec = self._get(db_id)
        if rec["state"] != State.READY.value:
            raise InvalidTransition(f"{db_id} não está READY ({rec['state']})")
        c = self._cluster(rec["cluster"])
        creds = self.secrets.issue(c, rec["engine"], rec["physical_name"])
        self.store.audit(db_id, actor, "credentials.issued",
                         {"username": creds["username"], "backend": creds["backend"], "ttl": creds["ttl_seconds"]})
        metrics.CREDS_ISSUED.labels(rec["engine"]).inc()
        return creds | {"host": c.client_host, "port": c.client_port, "database": rec["physical_name"],
                        "engine": rec["engine"]}

    def clone(self, src_id: str, target_name: str, environment: str, actor: str) -> dict:
        """Cria um banco novo (dev/stg) e copia os dados da origem com PII mascarada."""
        from . import masking

        src = self._get(src_id)
        if src["state"] != State.READY.value:
            raise InvalidTransition(f"origem {src_id} não está READY")
        sreq = src["request"]
        target = DatabaseRequest(name=target_name, team=sreq["team"], engine=sreq["engine"], plan="small",
                                 environment=environment, data_classification="internal",
                                 owner_email=sreq["owner_email"])
        rec = self.submit(target, actor)
        rec = self.wait(rec["id"])
        if rec["state"] != State.READY.value:
            raise InvalidTransition(f"clone {rec['id']} terminou em {rec['state']}: {rec.get('error')}")
        rules = masking.rules_from_contracts(masking.all_contracts())
        m = masking.Masker()
        drv = self.drivers[sreq["engine"]]
        sc, dc = self._cluster(src["cluster"]), self._cluster(rec["cluster"])
        t0 = time.monotonic()
        if sreq["engine"] == "mongodb":
            with drv.admin(sc) as s_cli, drv.admin(dc) as d_cli:
                stats = masking.clone_mongo(s_cli[src["physical_name"]], d_cli[rec["physical_name"]], rules, m)
        elif sreq["engine"] == "mysql":
            with drv.admin(sc, src["physical_name"]) as s, drv.admin(dc, rec["physical_name"]) as d:
                stats = masking.clone_mysql(s, d, rules, m)
        else:
            with drv.admin(sc, src["physical_name"]) as s, drv.admin(dc, rec["physical_name"]) as d:
                stats = masking.clone_postgres(s, d, rules, m)
        metrics.CLONES.labels(sreq["engine"]).inc()
        info = {"source": src_id, "tables": stats, "seconds": round(time.monotonic() - t0, 3)}
        self.store.audit(rec["id"], actor, "clone.masked", info)
        return self.store.update(rec["id"], artifacts=rec["artifacts"] | {"clone": info})

    def wait(self, db_id: str, timeout: float = 120) -> dict:
        fut = self.futures.get(db_id)
        if fut:
            fut.result(timeout=timeout)
        return self._get(db_id)

    # ------------------------------------------------------------- provisionamento
    def _candidates(self, req: dict) -> list[Cluster]:
        if req.get("cluster"):
            return [c for c in self.clusters if c.name == req["cluster"] and c.engine == req["engine"]]
        active = self.store.list()
        load = {c.name: sum(1 for d in active if d.get("cluster") == c.name) for c in self.clusters}
        cands = [c for c in self.clusters
                 if c.engine == req["engine"] and req["environment"] in c.environments and load[c.name] < c.capacity]
        return sorted(cands, key=lambda c: load[c.name])

    def _provision(self, db_id: str) -> None:
        t0 = time.monotonic()
        rec = self._get(db_id)
        req = rec["request"]
        physical = physical_name(req)
        driver = self.drivers[req["engine"]]
        candidates = self._candidates(req)
        if not candidates:
            self._fail(db_id, None, physical, "nenhum cluster disponível para engine/ambiente", created=False)
            return
        self.store.update(db_id, state=State.PROVISIONING.value, physical_name=physical)
        cluster, created, last_err = None, False, ""
        for attempt in range(1, self.max_attempts + 1):
            cluster = candidates[(attempt - 1) % len(candidates)]
            self.store.update(db_id, attempts=attempt, cluster=cluster.name)
            try:
                driver.ping(cluster)
                driver.create(cluster, physical)
                created = True
                break
            except DriverError as exc:
                last_err = str(exc)
                metrics.RETRIES.labels(req["engine"]).inc()
                self.store.audit(db_id, "engine", "provision.retry", {"attempt": attempt, "cluster": cluster.name,
                                                                      "error": last_err[:200]})
                time.sleep(self.backoff_s * 2 ** (attempt - 1))
        if not created:
            self._fail(db_id, cluster, physical, f"falhou após {self.max_attempts} tentativas: {last_err}",
                       created=False)
            return
        self.store.audit(db_id, "engine", "provision.created", {"cluster": cluster.name, "physical": physical})
        self.store.update(db_id, state=State.CONFIGURING.value)
        try:
            ansible = self.configurator.run(cluster, self._get(db_id), physical)
            self.store.audit(db_id, "engine", "configure.ansible", ansible)
            self.secrets.register(cluster, req["engine"], physical)
            self.store.audit(db_id, "engine", "configure.secrets", {"backend": self.secrets.name})
        except Exception as exc:  # noqa: BLE001 - qualquer falha de configuração dispara rollback
            self._fail(db_id, cluster, physical, f"configuração falhou: {exc}", created=True)
            return
        elapsed = time.monotonic() - t0
        metrics.PROVISION_SECONDS.labels(req["engine"]).observe(elapsed)
        metrics.ACTIVE.labels(req["engine"], req["environment"]).inc()
        endpoint = f"{cluster.client_host}:{cluster.client_port}/{physical}"
        self.store.update(db_id, state=State.READY.value, endpoint=endpoint, ready_seconds=round(elapsed, 3),
                          artifacts={"ansible": ansible})
        self.store.audit(db_id, "engine", "provision.ready", {"seconds": round(elapsed, 3)})

    def _fail(self, db_id: str, cluster: Cluster | None, physical: str, error: str, created: bool) -> None:
        rec = self._get(db_id)
        rollback = []
        if created and cluster is not None:
            for step, fn in (("secrets.revoke", lambda: self.secrets.revoke(cluster, rec["engine"], physical)),
                             ("driver.drop", lambda: self.drivers[rec["engine"]].drop(cluster, physical))):
                try:
                    fn()
                    rollback.append(step)
                except Exception as exc:  # noqa: BLE001
                    rollback.append(f"{step}:erro:{exc}"[:120])
        metrics.FAILURES.labels(rec["engine"]).inc()
        self.store.audit(db_id, "engine", "provision.failed", {"error": error[:400], "rollback": rollback})
        self.store.update(db_id, state=State.FAILED.value, error=error[:800], artifacts={"rollback": rollback})
        log.warning("provisionamento %s falhou: %s", db_id, error[:200])

    # ------------------------------------------------------------------ helpers
    def _get(self, db_id: str) -> dict:
        rec = self.store.get(db_id)
        if not rec:
            raise KeyError(db_id)
        return rec

    def _cluster(self, name: str) -> Cluster:
        for c in self.clusters:
            if c.name == name:
                return c
        raise KeyError(f"cluster {name} não encontrado")
