"""Passos de configuração pós-criação.

AnsibleConfigurator: roda ansible/configure-<engine>.yml a partir do controlador
(connection local) contra o endpoint do banco, do mesmo jeito que funcionaria contra
um RDS ou DocumentDB, onde não existe SSH. Faz hardening, metadados de dono e o
usuário de monitoração.

TerraformPlanner: para prod, renderiza os tfvars do módulo infra/aws e valida o módulo.
O apply fica no pipeline Jenkins depois da aprovação (four-eyes).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .catalog import CATALOG, get_plan
from .clusters import Cluster

ROOT = Path(__file__).resolve().parent.parent


class ConfigureError(RuntimeError):
    pass


class AnsibleConfigurator:
    def __init__(self, playbook_dir: Path | None = None, timeout: int = 180) -> None:
        self.playbook_dir = playbook_dir or ROOT / "ansible"
        self.timeout = timeout

    def run(self, cluster: Cluster, record: dict, physical: str) -> dict:
        req = record["request"]
        extra = {
            "db_name": physical, "db_engine": cluster.engine, "db_host": cluster.host, "db_port": cluster.port,
            "admin_user": cluster.admin_user, "admin_password": cluster.admin_password,
            "team": req["team"], "db_environment": req["environment"],
            "classification": req["data_classification"], "owner_email": req["owner_email"],
            "max_connections": get_plan(req["engine"], req["plan"]).max_connections,
            "hide_secrets": os.environ.get("DATAFORGE_ANSIBLE_DEBUG") != "1",
            "monitor_password": os.environ.get("DATAFORGE_MONITOR_PASSWORD", "monitor-" + physical[-6:]),
        }
        playbook = self.playbook_dir / f"configure-{cluster.engine}.yml"
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(extra, fh)
            vars_file = fh.name
        try:
            proc = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook), "-e", f"@{vars_file}"],
                capture_output=True, text=True, timeout=self.timeout,
                env=os.environ | {"ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default",
                                  "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False",
                                  "ANSIBLE_PYTHON_INTERPRETER": os.environ.get("ANSIBLE_PYTHON_INTERPRETER",
                                                                                shutil.which("python3") or "python3")},
            )
        finally:
            os.unlink(vars_file)
        recap = proc.stdout[proc.stdout.rfind("PLAY RECAP"):].strip()
        if proc.returncode != 0:
            out = proc.stdout + proc.stderr
            fatal = [ln for ln in out.splitlines() if ln.startswith(("fatal:", "ERROR!", "failed:"))]
            detail = " | ".join(fatal)[:1200] or out[-1200:]
            raise ConfigureError(f"ansible falhou (rc={proc.returncode}): {detail}")
        return {"playbook": playbook.name, "recap": recap}


class NoopConfigurator:
    def run(self, cluster: Cluster, record: dict, physical: str) -> dict:
        return {"playbook": None, "recap": "skipped"}


class TerraformPlanner:
    def __init__(self, module_dir: Path | None = None, out_dir: Path | None = None) -> None:
        self.module_dir = module_dir or ROOT / "infra" / "aws"
        self.out_dir = out_dir or Path(os.environ.get("DATAFORGE_ARTIFACTS", ROOT / "artifacts"))

    def tfvars(self, record: dict, physical: str) -> dict:
        req = record["request"]
        plan = get_plan(req["engine"], req["plan"])
        return {
            "identifier": physical.replace("_", "-"),
            "engine": req["engine"],
            "engine_version": CATALOG[req["engine"]].version,
            "instance_class": plan.aws_instance_class,
            "allocated_storage_gb": plan.storage_gb,
            "multi_az": req["high_availability"],
            "backup_retention_days": req["backup_retention_days"],
            "storage_encrypted": req["encryption_at_rest"],
            "deletion_protection": True,
            "tags": {"team": req["team"], "environment": req["environment"],
                     "data_classification": req["data_classification"], "managed_by": "dataforge",
                     "dataforge_id": record["id"], "cost_center": req["team"]},
        }

    def plan(self, record: dict, physical: str) -> dict:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"{record['id']}.auto.tfvars.json"
        path.write_text(json.dumps(self.tfvars(record, physical), indent=2))
        result = {"tfvars": str(path), "validated": False}
        tf = shutil.which("terraform")
        if tf:
            env = os.environ | {"TF_IN_AUTOMATION": "1"}
            init = subprocess.run([tf, f"-chdir={self.module_dir}", "init", "-backend=false", "-input=false"],
                                  capture_output=True, text=True, env=env, timeout=300)
            val = subprocess.run([tf, f"-chdir={self.module_dir}", "validate", "-json"],
                                 capture_output=True, text=True, env=env, timeout=120)
            ok = init.returncode == 0 and val.returncode == 0
            result["validated"] = ok
            if not ok:
                raise ConfigureError(f"terraform validate falhou: {(init.stderr + val.stdout)[-800:]}")
        else:
            result["note"] = "terraform não instalado neste host; validação feita no CI"
        return result
