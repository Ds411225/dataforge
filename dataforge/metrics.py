from prometheus_client import Counter, Gauge, Histogram

REQUESTS = Counter("dataforge_requests_total", "Pedidos aceitos", ["engine", "environment"])
POLICY_DENIALS = Counter("dataforge_policy_denials_total", "Pedidos barrados pelos guardrails", ["rule"])
PROVISION_SECONDS = Histogram("dataforge_provision_seconds", "Tempo até READY", ["engine"],
                              buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300))
RETRIES = Counter("dataforge_provision_retries_total", "Tentativas repetidas", ["engine"])
FAILURES = Counter("dataforge_provision_failures_total", "Provisionamentos que falharam (com rollback)", ["engine"])
ACTIVE = Gauge("dataforge_databases_active", "Bancos READY", ["engine", "environment"])
CREDS_ISSUED = Counter("dataforge_credentials_issued_total", "Credenciais dinâmicas emitidas", ["engine"])
CLONES = Counter("dataforge_masked_clones_total", "Clones mascarados criados", ["engine"])
MASKED_VALUES = Counter("dataforge_masked_values_total", "Valores pessoais mascarados em clones", ["rule"])
