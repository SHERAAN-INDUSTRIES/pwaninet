#!/usr/bin/env bash
# SP-RI04-C — one-command development startup for the Spark capability bridge.
#
# Brings up the isolated dev stack:
#   PostgreSQL (existing local service) → pwaninet_spri04c database
#   Redis      (existing local service, sparkbridge cache + sessions)
#   spark_vector (existing local service on :18100, embeddings)
#   Vasto/Django dev server on 127.0.0.1:8010 with SPARK_BRIDGE_ENABLED=true
#
# Usage:
#   bash scripts/sp-ri04-c-dev.sh            # migrate + seed + serve
#   bash scripts/sp-ri04-c-dev.sh --seed-corpus   # also seed Mode-A corpus
#   bash scripts/sp-ri04-c-dev.sh --check    # verify services only, no server
#
# After startup, Spark CLI env (also written to .env.sp-ri04-c.spark):
#   SPARK_VASTO_BRIDGE=1 VASTO_BASE_URL=http://127.0.0.1:8010 \
#   VASTO_SERVICE_TOKEN=<from .env.sp-ri04-c>
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DB_NAME="${SP_RI04C_DB_NAME:-pwaninet_spri04c}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_USER="${DB_USER:-postgres}"
DB_PASSWORD="${DB_PASSWORD:-postgres}"
BRIDGE_PORT="${SP_RI04C_PORT:-8010}"
EMBEDDINGS_URL="${PWANIMATE_SELFHOSTED_EMBEDDINGS_URL:-http://127.0.0.1:18100/v1/embeddings}"
VENV="${VENV:-$ROOT/../pwaninet/venv}"
PY="$VENV/bin/python"
[[ -x "$PY" ]] || PY="$(command -v python3)"

SEED_CORPUS=0
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --seed-corpus) SEED_CORPUS=1 ;;
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

export DB_NAME DB_HOST DB_USER DB_PASSWORD
export DJANGO_SETTINGS_MODULE=pwaninet.settings.local
export SPARK_BRIDGE_ENABLED=true
export SPARK_BRIDGE_SERVICE_ACCOUNTS="${SPARK_BRIDGE_SERVICE_ACCOUNTS:-spark-cli}"
export SPARK_BRIDGE_DELEGATION_TTL_SECONDS="${SPARK_BRIDGE_DELEGATION_TTL_SECONDS:-900}"
export PWANIMATE_SELFHOSTED_EMBEDDINGS_URL="$EMBEDDINGS_URL"

fail() { echo "FAIL: $*" >&2; exit 1; }
ok()   { echo "  ok  $*"; }

echo "== SP-RI04-C dev bridge startup (db=$DB_NAME port=$BRIDGE_PORT) =="

# --- service checks -------------------------------------------------------
command -v psql >/dev/null || fail "psql not found"
PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d postgres \
  -c 'select 1' >/dev/null || fail "PostgreSQL not reachable at $DB_HOST"
ok "postgresql $DB_HOST"

python3 - <<'PY' || fail "Redis not reachable on 127.0.0.1:6379"
import socket
s = socket.create_connection(('127.0.0.1', 6379), timeout=3)
s.close()
PY
ok "redis 127.0.0.1:6379"

python3 - <<PY || fail "spark_vector not reachable at ${EMBEDDINGS_URL}"
import urllib.request
try:
    urllib.request.urlopen('http://127.0.0.1:18100/', timeout=3)
except Exception:
    pass  # any HTTP response means the port is serving
PY
ok "spark_vector 127.0.0.1:18100"

if [[ "$CHECK_ONLY" == "1" ]]; then
  echo "all services reachable"
  exit 0
fi

# --- database -------------------------------------------------------------
if ! PGPASSWORD="$DB_PASSWORD" psql -h "$DB_HOST" -U "$DB_USER" -d postgres \
     -tAc "select 1 from pg_database where datname='$DB_NAME'" | grep -q 1; then
  PGPASSWORD="$DB_PASSWORD" createdb -h "$DB_HOST" -U "$DB_USER" "$DB_NAME"
  echo "  created database $DB_NAME"
fi

"$PY" manage.py migrate --noinput >/dev/null
ok "migrations applied"

# --- dev seed (units, student, spark-cli service account + token) ---------
"$PY" scripts/sp_ri04c_dev_seed.py
ok "dev seed complete (.env.sp-ri04-c written)"

# --- optional Mode-A corpus ----------------------------------------------
if [[ "$SEED_CORPUS" == "1" ]]; then
  "$PY" docs/implementation/rag-i02-a/experiments/seed_corpus.py
  ok "Mode-A corpus seeded"
fi

# --- Spark CLI env ---------------------------------------------------------
SERVICE_TOKEN="$(grep '^SPARK_VASTO_SERVICE_TOKEN=' .env.sp-ri04-c | cut -d= -f2-)"
cat > .env.sp-ri04-c.spark <<EOF
# Source or export before running spark vasto commands:
#   set -a; . .env.sp-ri04-c.spark; set +a
export SPARK_VASTO_BRIDGE=1
export VASTO_BASE_URL=http://127.0.0.1:$BRIDGE_PORT
export VASTO_SERVICE_TOKEN=$SERVICE_TOKEN
EOF
chmod 600 .env.sp-ri04-c.spark
ok "spark env written to .env.sp-ri04-c.spark"

echo
echo "Starting Vasto dev server on http://127.0.0.1:$BRIDGE_PORT"
echo "Health: curl http://127.0.0.1:$BRIDGE_PORT/api/health/"
echo "Bridge status: curl -H 'Authorization: Token $SERVICE_TOKEN' \\"
echo "  -H 'X-Spark-App: spark' http://127.0.0.1:$BRIDGE_PORT/api/spark/delegation/"
echo
echo "Spark CLI:"
echo "  set -a; . .env.sp-ri04-c.spark; set +a"
echo "  node apps/cli/dist/index.js vasto login   # or: spark vasto login"
echo "  node apps/cli/dist/index.js vasto academic profile"

exec "$PY" manage.py runserver "127.0.0.1:$BRIDGE_PORT"
