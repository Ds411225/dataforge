"""Gera lotes CSV sintéticos (determinísticos) para o pipeline DataOps.

batch_clean: ~1% de registros ruins  → passa no gate (limite 5%), ruins vão para quarentena
batch_dirty: ~12% de registros ruins → gate bloqueia o lote inteiro
Todos os dados são fictícios (nomes/e-mails gerados).
"""
from __future__ import annotations

import csv
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIRST = ["Rafael", "Juliana", "Pedro", "Camila", "Lucas", "Beatriz", "Mateus", "Larissa", "Thiago", "Fernanda"]
LAST = ["Oliveira", "Santos", "Ferreira", "Carvalho", "Mendes", "Barbosa", "Teixeira", "Moraes"]
FIELDS = ["order_id", "customer_id", "customer_email", "customer_name", "customer_phone", "amount_brl",
          "currency", "status", "created_at"]


def good_row(rng: random.Random, i: int, now: datetime, customers: list[tuple]) -> dict:
    cid, name, email, phone = rng.choice(customers)
    return {
        "order_id": f"ORD-{i:08d}", "customer_id": cid, "customer_email": email, "customer_name": name,
        "customer_phone": phone, "amount_brl": f"{rng.uniform(5, 4500):.2f}",
        "currency": rng.choices(["BRL", "USD", "EUR"], [85, 10, 5])[0],
        "status": rng.choices(["APPROVED", "DECLINED", "REFUNDED", "CHARGEBACK"], [80, 14, 5, 1])[0],
        "created_at": (now - timedelta(minutes=rng.randint(1, 60 * 48))).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def corrupt(rng: random.Random, row: dict, now: datetime) -> dict:
    kind = rng.choice(["email", "amount", "currency", "future", "missing", "stale", "order_id"])
    if kind == "email":
        row["customer_email"] = row["customer_email"].replace("@", "#")
    elif kind == "amount":
        row["amount_brl"] = rng.choice(["-10.00", "0", "250000.00", "abc"])
    elif kind == "currency":
        row["currency"] = "BTC"
    elif kind == "future":
        row["created_at"] = (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif kind == "missing":
        row["customer_name"] = ""
    elif kind == "stale":
        row["created_at"] = (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        row["order_id"] = "ORD-XX"
    return row


def build(path: Path, n: int, bad_ratio: float, seed: int, start_id: int, dup: int = 0) -> None:
    rng = random.Random(seed)
    now = datetime.now(UTC)
    customers = []
    for k in range(400):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        customers.append((f"C{seed:02d}{k:06d}", f"{first} {last}", f"{first.lower()}.{last.lower()}{k}@exemplo.com.br",
                          f"+55 51 9{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}"))
    rows = [good_row(rng, start_id + i, now, customers) for i in range(n)]
    for i in rng.sample(range(n), int(n * bad_ratio)):
        rows[i] = corrupt(rng, rows[i], now)
    for i in range(dup):  # chaves duplicadas dentro do lote
        rows.append(dict(rows[i]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "dataops/data")
    build(out / "batch_clean.csv", 5000, 0.01, seed=7, start_id=1, dup=5)
    build(out / "batch_dirty.csv", 2000, 0.12, seed=11, start_id=10001)
    print(f"lotes gerados em {out}")
