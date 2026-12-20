"""Roda o pipeline DataOps pegando credenciais DINÂMICAS dos dois bancos na API do DataForge."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dataops.pipeline import main as pipeline_main  # noqa: E402


def uri(c: dict) -> str:
    scheme = "mysql" if c["engine"] == "mysql" else "postgresql"
    return f"{scheme}://{quote(c['username'])}:{quote(c['password'])}@{c['host']}:{c['port']}/{c['database']}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--orders", required=True)
    ap.add_argument("--analytics", required=True)
    ap.add_argument("--batch", required=True)
    ap.add_argument("--report")
    a = ap.parse_args()
    api = httpx.Client(base_url=a.api, timeout=30, headers={"X-User": "dataops-pipeline"})
    orders = api.post(f"/databases/{a.orders}/credentials").raise_for_status().json()
    analytics = api.post(f"/databases/{a.analytics}/credentials").raise_for_status().json()
    args = ["--batch", a.batch, "--mysql", uri(orders), "--postgres", uri(analytics)]
    if a.report:
        args += ["--report", a.report]
    sys.exit(pipeline_main(args))
