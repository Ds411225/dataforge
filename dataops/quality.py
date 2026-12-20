"""Validação de registros contra o data contract (regras declarativas no YAML)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation


def parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class ContractValidator:
    def __init__(self, contract: dict, now: datetime | None = None) -> None:
        self.contract = contract
        self.cols = contract["columns"]
        self.now = now or datetime.now(timezone.utc)
        self.patterns = {c["name"]: re.compile(c["pattern"]) for c in self.cols if c.get("pattern")}
        q = contract.get("quality", {})
        self.max_bad_ratio = float(q.get("max_bad_ratio", 0.0))
        self.freshness = timedelta(hours=float(q["freshness_hours"])) if q.get("freshness_hours") else None

    def check_row(self, row: dict) -> list[str]:
        errors: list[str] = []
        for col in self.cols:
            name, raw = col["name"], row.get(col["name"])
            value = raw.strip() if isinstance(raw, str) else raw
            if value in (None, ""):
                if col.get("required"):
                    errors.append(f"{name}:required")
                continue
            if name in self.patterns and not self.patterns[name].match(value):
                errors.append(f"{name}:pattern")
            if "allowed" in col and value not in col["allowed"]:
                errors.append(f"{name}:allowed")
            if col["type"] == "decimal":
                try:
                    num = Decimal(value)
                except InvalidOperation:
                    errors.append(f"{name}:type")
                    continue
                if "min" in col and num < Decimal(str(col["min"])):
                    errors.append(f"{name}:min")
                if "max" in col and num > Decimal(str(col["max"])):
                    errors.append(f"{name}:max")
            if col["type"] == "timestamp":
                try:
                    ts = parse_ts(value)
                except ValueError:
                    errors.append(f"{name}:type")
                    continue
                if col.get("not_future") and ts > self.now + timedelta(minutes=5):
                    errors.append(f"{name}:future")
                if self.freshness and ts < self.now - self.freshness:
                    errors.append(f"{name}:stale")
        return errors

    def validate(self, rows: list[dict]) -> tuple[list[tuple[int, dict]], list[tuple[int, dict, list[str]]]]:
        """Devolve (bons, ruins). Duplicidade de chave dentro do lote: a 2ª ocorrência vai para quarentena."""
        good, bad = [], []
        unique_cols = [c["name"] for c in self.cols if c.get("unique")]
        seen: dict[str, set] = {c: set() for c in unique_cols}
        for i, row in enumerate(rows, start=2):  # linha 1 = cabeçalho do CSV
            errs = self.check_row(row)
            for c in unique_cols:
                v = row.get(c)
                if v in seen[c]:
                    errs.append(f"{c}:duplicate")
                elif v:
                    seen[c].add(v)
            (bad.append((i, row, errs)) if errs else good.append((i, row)))
        return good, bad

    @staticmethod
    def summarize(bad: list[tuple[int, dict, list[str]]]) -> dict[str, int]:
        return dict(Counter(e for _, _, errs in bad for e in errs).most_common())
