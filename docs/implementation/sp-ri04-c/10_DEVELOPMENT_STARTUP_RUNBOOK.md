# 10 — Development Startup Runbook

## Services and ports

| Service | Endpoint | Notes |
|---|---|---|
| PostgreSQL | `127.0.0.1:5432` | existing local service; dev DB `pwaninet_spri04c` |
| Redis | `127.0.0.1:6379` | sessions + `sparkbridge` delegation registry |
| spark_vector | `http://127.0.0.1:18100` | embeddings (`multilingual-e5-base`) |
| Vasto/Django | `http://127.0.0.1:8010` | `manage.py runserver` |
| Spark CLI | local `node` | no server needed |

## One-command startup

```bash
cd /home/zayne/projects/pwaninet-sp-ri04-c
bash scripts/sp-ri04-c-dev.sh --seed-corpus   # first run: + Mode-A corpus
bash scripts/sp-ri04-c-dev.sh                 # subsequent runs
bash scripts/sp-ri04-c-dev.sh --check         # service checks only
```

The script: verifies Postgres/Redis/spark_vector → creates+migrates
`pwaninet_spri04c` → runs `scripts/sp_ri04c_dev_seed.py` (units, student,
`spark-cli` service account + token → `.env.sp-ri04-c`, mode 0600) →
optionally seeds the corpus → writes `.env.sp-ri04-c.spark` → starts
`runserver` on `127.0.0.1:8010`.

## Environment variables (names only — no secrets in docs)

Vasto side:
`DB_NAME DB_HOST DB_USER DB_PASSWORD DJANGO_SETTINGS_MODULE
SPARK_BRIDGE_ENABLED SPARK_BRIDGE_SERVICE_ACCOUNTS
SPARK_BRIDGE_DELEGATION_TTL_SECONDS
PWANIMATE_SELFHOSTED_EMBEDDINGS_URL REDIS_URL`

Spark side:
`SPARK_VASTO_BRIDGE=1 VASTO_BASE_URL VASTO_SERVICE_TOKEN
VASTO_USERNAME VASTO_PASSWORD (login only)
SPARK_CREDENTIALS_FILE SPARK_DELEGATION_REFRESH_SKEW_SECONDS`

## Health checks

```bash
curl http://127.0.0.1:8010/api/health/            # Django up
curl -H "Authorization: Token $TOKEN" \
     -H "X-Spark-App: spark" \
     http://127.0.0.1:8010/api/spark/academic/profile/   # expect 401 w/o delegation
```

## Manual equivalent

```bash
createdb -h 127.0.0.1 -U postgres pwaninet_spri04c
DB_NAME=pwaninet_spri04c DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  venv/bin/python manage.py migrate
DB_NAME=pwaninet_spri04c DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  venv/bin/python scripts/sp_ri04c_dev_seed.py
DB_NAME=pwaninet_spri04c PWANIMATE_SELFHOSTED_EMBEDDINGS_URL=http://127.0.0.1:18100/v1/embeddings \
  DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  venv/bin/python docs/implementation/rag-i02-a/experiments/seed_corpus.py
SPARK_BRIDGE_ENABLED=true SPARK_BRIDGE_SERVICE_ACCOUNTS=spark-cli \
DB_NAME=pwaninet_spri04c DJANGO_SETTINGS_MODULE=pwaninet.settings.local \
  venv/bin/python manage.py runserver 127.0.0.1:8010
```

## Test commands

```bash
# Vasto bridge suite (~3.5 min; synchronous notification timeouts per test)
DJANGO_SETTINGS_MODULE=pwaninet.settings.local venv/bin/python manage.py test \
  --keepdb pwanimate.tests.test_spark_bridge

# RAG-I02-A capability suite (~5 min)
DJANGO_SETTINGS_MODULE=pwaninet.settings.local venv/bin/python manage.py test \
  --keepdb pwanimate.tests.test_rag_i02a

# Spark workspace
cd /home/zayne/projects/Spark/Spark-sp-ri04-c && pnpm check
```
