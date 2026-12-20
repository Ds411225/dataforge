from __future__ import annotations

import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,29}$")


class State(StrEnum):
    REQUESTED = "REQUESTED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PROVISIONING = "PROVISIONING"
    CONFIGURING = "CONFIGURING"
    READY = "READY"
    PLANNED = "PLANNED"  # prod: plano Terraform gerado e validado, aguardando apply pelo pipeline
    FAILED = "FAILED"
    DELETING = "DELETING"
    DELETED = "DELETED"


TERMINAL = {State.READY, State.PLANNED, State.FAILED, State.DELETED}


class DatabaseRequest(BaseModel):
    name: str = Field(description="nome lógico do banco (snake_case)")
    team: str
    engine: Literal["mysql", "postgres", "mongodb"]
    plan: Literal["small", "medium", "large"] = "small"
    environment: Literal["dev", "stg", "prod"] = "dev"
    data_classification: Literal["public", "internal", "confidential", "pii"] = "internal"
    backup_retention_days: int = 1
    high_availability: bool = False
    encryption_at_rest: bool = True
    cluster: str | None = Field(default=None, description="força um cluster específico (avançado)")
    owner_email: str = "platform@example.com"

    @field_validator("name", "team")
    @classmethod
    def _snake(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("use snake_case: 3-30 chars, começa com letra, [a-z0-9_]")
        return v


class Violation(BaseModel):
    rule: str
    message: str


class CloneRequest(BaseModel):
    target_name: str
    environment: Literal["dev", "stg"] = "dev"
    contract: str | None = Field(default=None, description="data contract com a classificação das colunas")

    @field_validator("target_name")
    @classmethod
    def _snake(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("use snake_case")
        return v
