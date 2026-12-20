"""API do DataForge (consumida pelo Backstage, pelo Jenkins e pela CLI)."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import catalog
from .clusters import load_clusters
from .configure import AnsibleConfigurator, NoopConfigurator
from .engine import Engine, InvalidTransition, PolicyDenied
from .models import CloneRequest, DatabaseRequest
from .policy import PolicyConfig, evaluate
from .secrets import LocalSecrets, VaultSecrets
from .store import Store

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")


def build_engine() -> Engine:
    store = Store(os.environ.get("DATAFORGE_DB", ":memory:"))
    secrets = (VaultSecrets(os.environ["VAULT_ADDR"], os.environ["VAULT_TOKEN"])
               if os.environ.get("VAULT_ADDR") else LocalSecrets())
    configurator = NoopConfigurator() if os.environ.get("DATAFORGE_SKIP_ANSIBLE") == "1" else AnsibleConfigurator()
    return Engine(store, load_clusters(), secrets, configurator, policy=PolicyConfig(
        team_monthly_budget_usd={"payments": 600.0, "risk": 500.0}))


@asynccontextmanager
async def lifespan(app: FastAPI):
    if getattr(app.state, "engine", None) is None:
        app.state.engine = build_engine()
    yield


app = FastAPI(title="DataForge", version="1.0.0", lifespan=lifespan,
              description="DBaaS self-service: MySQL, PostgreSQL e MongoDB sob demanda com guardrails")


def eng(request: Request) -> Engine:
    return request.app.state.engine


def actor_of(x_user: str | None) -> str:
    return x_user or "anonymous"


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/metrics")
def prom() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/catalog")
def get_catalog() -> list[dict]:
    return catalog.as_dict()


@app.post("/policy/check")
def policy_check(req: DatabaseRequest, request: Request) -> dict:
    """Dry-run das regras: o formulário do Backstage chama antes de enviar."""
    e = eng(request)
    v = evaluate(req, e.store.list(), e.policy)
    cost = catalog.estimate_monthly_cost(req.engine, req.plan, req.environment, req.high_availability)
    return {"allowed": not v, "violations": [x.model_dump() for x in v], "monthly_cost_usd": cost}


@app.post("/databases", status_code=202)
def create_db(req: DatabaseRequest, request: Request, x_user: str | None = Header(default=None),
              idempotency_key: str | None = Header(default=None)):
    try:
        rec = eng(request).submit(req, actor_of(x_user), idempotency_key)
    except PolicyDenied as exc:
        return JSONResponse(status_code=422, content={"error": "policy_denied",
                                                      "violations": [v.model_dump() for v in exc.violations]})
    return JSONResponse(status_code=200 if rec.get("idempotent_replay") else 202, content=rec)


@app.get("/databases")
def list_dbs(request: Request, include_deleted: bool = False) -> list[dict]:
    return eng(request).store.list(include_deleted)


@app.get("/databases/{db_id}")
def get_db(db_id: str, request: Request) -> dict:
    rec = eng(request).store.get(db_id)
    if not rec:
        raise HTTPException(404, "não encontrado")
    return rec


@app.post("/databases/{db_id}/approve")
def approve(db_id: str, request: Request, x_user: str | None = Header(default=None)) -> dict:
    return _guard(lambda: eng(request).approve(db_id, actor_of(x_user)))


@app.post("/databases/{db_id}/credentials")
def creds(db_id: str, request: Request, x_user: str | None = Header(default=None)) -> dict:
    return _guard(lambda: eng(request).credentials(db_id, actor_of(x_user)))


@app.post("/databases/{db_id}/clone", status_code=201)
def clone(db_id: str, body: CloneRequest, request: Request, x_user: str | None = Header(default=None)):
    try:
        return eng(request).clone(db_id, body.target_name, body.environment, actor_of(x_user))
    except PolicyDenied as exc:
        return JSONResponse(status_code=422, content={"error": "policy_denied",
                                                      "violations": [v.model_dump() for v in exc.violations]})
    except (InvalidTransition, KeyError) as exc:
        raise HTTPException(409, str(exc)) from exc


@app.delete("/databases/{db_id}")
def delete(db_id: str, request: Request, x_user: str | None = Header(default=None)) -> dict:
    return _guard(lambda: eng(request).delete(db_id, actor_of(x_user)))


@app.get("/audit")
def audit(request: Request, db_id: str | None = None) -> list[dict]:
    return eng(request).store.audit_log(db_id)


def _guard(fn):
    try:
        return fn()
    except KeyError as exc:
        raise HTTPException(404, f"não encontrado: {exc}") from exc
    except InvalidTransition as exc:
        raise HTTPException(409, str(exc)) from exc
