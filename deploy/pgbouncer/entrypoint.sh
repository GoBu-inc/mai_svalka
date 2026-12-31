#!/bin/sh
set -eu
umask 077

WORK_DIR="/tmp/pgbouncer"
mkdir -m 700 -p "$WORK_DIR"

DB_USER="${POSTGRES_USER:-forum}"
DB_PASS="${POSTGRES_PASSWORD:-}"
DB_NAME="${POSTGRES_DB:-forum}"
DB_HOST="${DB_HOST:-db}"
DB_PORT="${DB_PORT:-5432}"
POOL_MODE="${PGBOUNCER_POOL_MODE:-transaction}"
MAX_CLIENT_CONN="${PGBOUNCER_MAX_CLIENT_CONN:-200}"
DEFAULT_POOL_SIZE="${PGBOUNCER_DEFAULT_POOL_SIZE:-25}"
RESERVE_POOL_SIZE="${PGBOUNCER_RESERVE_POOL_SIZE:-5}"
STATS_USERS="${PGBOUNCER_STATS_USERS:-${DB_USER}}"
QUERY_TIMEOUT="${PGBOUNCER_QUERY_TIMEOUT:-30}"
IDLE_TX_TIMEOUT="${PGBOUNCER_IDLE_TRANSACTION_TIMEOUT:-30}"

if [ -z "$DB_PASS" ]; then
  echo "ERROR: POSTGRES_PASSWORD не задан для PgBouncer" >&2
  exit 1
fi

# Экранирование двойных кавычек для userlist.txt по CSV-стандарту PgBouncer (" -> "").
ESCAPED_USER="$(printf '%s' "$DB_USER" | sed 's/"/""/g')"
ESCAPED_PASS="$(printf '%s' "$DB_PASS" | sed 's/"/""/g')"

printf '"%s" "%s"\n' "$ESCAPED_USER" "$ESCAPED_PASS" > "$WORK_DIR/userlist.txt"
chmod 600 "$WORK_DIR/userlist.txt"

cat > "$WORK_DIR/pgbouncer.ini" <<EOF
[databases]
${DB_NAME} = host=${DB_HOST} port=${DB_PORT} dbname=${DB_NAME}
* = host=${DB_HOST} port=${DB_PORT}

[pgbouncer]
listen_addr = 0.0.0.0
listen_port = 6432
auth_type = scram-sha-256
auth_file = ${WORK_DIR}/userlist.txt
pool_mode = ${POOL_MODE}
max_client_conn = ${MAX_CLIENT_CONN}
default_pool_size = ${DEFAULT_POOL_SIZE}
reserve_pool_size = ${RESERVE_POOL_SIZE}
stats_users = ${STATS_USERS}
query_timeout = ${QUERY_TIMEOUT}
idle_transaction_timeout = ${IDLE_TX_TIMEOUT}
ignore_startup_parameters = extra_float_digits,search_path,statement_timeout
pidfile = ${WORK_DIR}/pgbouncer.pid
unix_socket_dir = ${WORK_DIR}
log_connections = 0
log_disconnections = 0
log_pooler_errors = 1
EOF
chmod 600 "$WORK_DIR/pgbouncer.ini"

rm -f "$WORK_DIR/pgbouncer.pid"
exec pgbouncer "$WORK_DIR/pgbouncer.ini"
