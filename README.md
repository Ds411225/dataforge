# DataForge: DBaaS self-service

[![ci](https://github.com/Ds411225/dataforge/actions/workflows/ci.yml/badge.svg)](https://github.com/Ds411225/dataforge/actions/workflows/ci.yml)

![DataForge](docs/DataForge_Infografico.png)

Plataforma de **autosserviço de bancos de dados** (Platform Engineering + DataOps): o time pede um
MySQL, PostgreSQL ou MongoDB pelo **Backstage** ou pelo **Jenkins** e recebe um banco **pronto em
segundos**: validado por guardrails, configurado por **Ansible**, com **credenciais dinâmicas do Vault**
(que expiram sozinhas), observável no **Prometheus** e com trilha de auditoria. Em **prod**, o pedido
passa por aprovação de outra pessoa (four-eyes) e vira um plano **Terraform** (RDS/DocumentDB).

Por cima disso, um pipeline **DataOps** com *data contract*, migrations versionadas, **quality gate com
quarentena** e um **clone mascarado** (estilo Delphix) para levar dados de stg/prod para dev sem PII.

## Resultados (E2E no CI, bancos e Vault reais)

| Cenário | Resultado |
|---|---|
| 7 bancos pedidos ao mesmo tempo (MySQL ×3, PostgreSQL ×2, MongoDB ×2) | todos **READY em 6,6 s** (p50 **3,1 s** por banco, já com Ansible e Vault) |
| Balanceamento no pool de clusters | MySQL distribuído entre `mysql-a` e `mysql-b` |
| Guardrails | 4/4 pedidos inválidos barrados com o motivo (HA/backup em prod, PII em dev, nome reservado, FinOps) |
| Credenciais | 7/7 emitidas pelo **Vault** (TTL 1h); após `DELETE`, a senha emitida **para de funcionar** |
| Cluster fora do ar | 3 tentativas com backoff → `FAILED` com **rollback**, nada criado |
| Prod | `AWAITING_APPROVAL` → solicitante não aprova o próprio pedido (409) → outra pessoa aprova → tfvars + `terraform validate` ✅ |
| DataOps, lote limpo (5.005 linhas) | **4.950 publicadas**, 55 em quarentena com o motivo (1,1% < limite de 5%) |
| DataOps, lote sujo (12% ruins) | **bloqueado pelo quality gate** (exit 3), nada carregado |
| Reprocessar o mesmo arquivo | ignorado (idempotente), sem duplicar |
| Clone mascarado | 4.950 linhas e 400 clientes distintos preservados (JOINs ok), **0 e-mails reais**, em 0,4 s |
| Limpeza | **nenhum banco, usuário ou role órfão** nos clusters ao final |
| Total | **25/25 verificações** em ~22 s |

## Arquitetura

```mermaid
flowchart LR
  subgraph Portal
    BS[Backstage<br/>template 'Solicitar banco']
    JK[Jenkins<br/>Jenkinsfile + shared library]
  end
  BS -->|policy/check + POST /databases| API
  JK --> API
  subgraph DataForge
    API[API FastAPI] --> POL[Guardrails<br/>policy as code]
    API --> ENG[Motor<br/>máquina de estados]
    ENG --> DRV[Drivers MySQL / PG / Mongo]
    ENG --> ANS[Ansible<br/>hardening + monitoração]
    ENG --> VAULT[(Vault<br/>database secrets engine)]
    ENG --> TF[Terraform<br/>RDS / DocumentDB]
    ENG --> MASK[Clone mascarado]
    API --> MET[/metrics/]
  end
  DRV --> POOL[(Pool de clusters<br/>mysql-a, mysql-b, pg-a, mongo-a)]
  VAULT -->|usuários dinâmicos TTL 1h| POOL
  MET --> PROM[Prometheus + alertas SLO] --> GRAF[Grafana]
  subgraph DataOps
    CSV[Lote CSV] --> GATE[Contract + quality gate]
    GATE -->|ok| MY[(MySQL orders)]
    GATE -->|ruins| QUA[(quarentena)]
    MY --> PG[(PostgreSQL daily_revenue + linhagem)]
  end
```

### Ciclo de vida de um pedido

```
REQUESTED ─► PROVISIONING ─► CONFIGURING ─► READY ─► DELETING ─► DELETED
    │            │ retry + backoff, troca de cluster
    │            └──────────────► FAILED (rollback: revoga Vault + drop)
    └─(prod)─► AWAITING_APPROVAL ─(outra pessoa aprova)─► PLANNED (tfvars + validate → apply no Jenkins)
```

## O que tem dentro

| Pasta | Conteúdo |
|---|---|
| `dataforge/` | API (FastAPI), catálogo e custos, **guardrails**, motor (estados, retries, rollback, idempotência, four-eyes), drivers, Vault, Ansible runner, Terraform planner, mascaramento, métricas |
| `ansible/` | `configure-{mysql,postgres,mongodb}.yml`: charset, role dona + `REVOKE PUBLIC`, limite de conexões, usuário de monitoração, metadados de dono (passa no `ansible-lint` perfil *production*) |
| `infra/aws/` | Módulo Terraform: RDS (MySQL/PG) ou DocumentDB, **KMS**, Secrets Manager, SG sem acesso público, Multi-AZ, backup 7–35 dias, Performance Insights, logs no CloudWatch (com `validation` nas variáveis) |
| `jenkins/` | `Jenkinsfile` (pedido → aprovação → `terraform apply` → smoke), `Jenkinsfile.dataops`, shared library `vars/dataforge.groovy`, JCasC e Dockerfile |
| `backstage/` | Software Template "Solicitar banco de dados" (dry-run dos guardrails antes de enviar), `catalog-info.yaml` |
| `dataops/` | Data contract (`contracts/orders.yaml`), migrations com checksum (drift bloqueia), validador, pipeline com quarentena, publicação analítica e linhagem |
| `observability/` | Regras de **SLO** (99% prontos < 60 s), alertas de falha/retry, dashboard Grafana |
| `scripts/` | `e2e.py` (cenário completo), `smoke.py`, `run_pipeline.py`, gerador de lotes sintéticos |

## Guardrails (policy as code)

| Regra | Por quê |
|---|---|
| `security.encryption` | criptografia em repouso obrigatória em prod e para dados confidential/pii |
| `resilience.ha` / `resilience.backup` | prod exige Multi-AZ e backup ≥ 7 dias |
| `lgpd.pii_in_dev` / `lgpd.backup` | PII não vai para dev (use o clone mascarado) e exige backup ≥ 7 dias |
| `finops.budget` / `finops.dev_size` | orçamento mensal por time e no máximo `medium` em dev |
| `quota.count` | limite de bancos por time e ambiente |
| `naming.reserved` / `naming.unique` | nomes reservados das engines e unicidade por ambiente |

O formulário do Backstage chama `POST /policy/check` antes de enviar: o time vê o motivo e o custo estimado na hora.

## Credenciais: nada de senha fixa

Cada banco ganha um *role* no **secrets engine `database` do Vault**. Aplicações, Jenkins e o pipeline de
dados pedem `POST /databases/{id}/credentials` e recebem usuário/senha **gerados na hora, com TTL de 1h**.
No PostgreSQL, os usuários dinâmicos herdam a role dona do banco (`SET role`), então objetos criados por
um usuário continuam acessíveis aos próximos. No `DELETE`, os leases são revogados e os usuários somem do cluster.

## Clone mascarado (dados de verdade sem PII)

`POST /databases/{id}/clone` cria um banco em dev/stg e copia os dados trocando cada coluna marcada como
`pii` no data contract por um valor falso **determinístico** (HMAC com chave secreta): o mesmo e-mail vira
sempre o mesmo e-mail falso, então contagens e JOINs continuam batendo. Tabelas que guardam o registro bruto
(ex.: a quarentena, em JSON) vão só com a estrutura: o E2E pegou esse vazamento e a regra
`clone.exclude_tables` do contrato fecha a porta.

## DataOps

```bash
python scripts/gen_batches.py dataops/data
python scripts/run_pipeline.py --api http://localhost:8080 --orders <id-mysql> --analytics <id-pg> \
  --batch dataops/data/batch_clean.csv --report reports/run.json
```

1. Migrations versionadas com checksum (arquivo editado depois de aplicado = **drift**, bloqueia).
2. Validação contra o contrato: obrigatório, regex, domínio, faixa, data no futuro, frescor e duplicidade.
3. Ruins vão para `orders_quarantine` com o motivo; se passar de `max_bad_ratio` o lote inteiro é bloqueado (exit 3, build UNSTABLE no Jenkins).
4. Carga idempotente (upsert), publicação de `daily_revenue` no PostgreSQL e linhagem `arquivo → mysql.orders → postgres.daily_revenue`.

## Rodando local

```bash
docker compose up -d --wait mysql mysql-b postgres mongo vault
pip install -r requirements.txt
export MYSQL_ROOT_PASSWORD=rootpw PG_ADMIN_PASSWORD=rootpw MONGO_ROOT_PASSWORD=rootpw \
       VAULT_ADDR=http://127.0.0.1:8200 VAULT_TOKEN=root DATAFORGE_CLUSTERS=clusters.compose.yaml
uvicorn dataforge.main:app --port 8080 &
python scripts/e2e.py            # cenário completo
docker compose --profile full up -d   # + Prometheus, Grafana e Jenkins
```

## CI

`lint-test` (ruff, 35 testes unitários, ansible-lint) · `terraform` (fmt + validate) · `e2e` (MySQL ×2,
PostgreSQL, MongoDB e Vault reais) · `image` (build + Trivy CRITICAL/HIGH).

## Runbooks

- **DataForgeProvisioningFailures**: `GET /audit?db_id=...` mostra o passo que falhou e o rollback executado; checar `ping` do cluster e a conexão do Vault (`vault read database/config/df-<cluster>`).
- **DataForgeRetriesHigh**: cluster degradado; tirar do pool (`environments: []` em `clusters.yaml`) e redistribuir.
- **Quality gate bloqueou**: `SELECT reasons, COUNT(*) FROM orders_quarantine WHERE batch_id=... GROUP BY 1` e acionar o time produtor (dono no contrato).

---
Autor: **Dionatan da Silva Mello**, DevOps / SRE / Platform Engineering ·
[Portfólio](https://ds411225.github.io/portfolio_dionatan_mello_atualizado.html) ·
[LinkedIn](https://www.linkedin.com/in/dionatan-smello-217575383)
