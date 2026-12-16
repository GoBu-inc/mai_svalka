#!/usr/bin/env bash
# Восстановление PostgreSQL + MinIO из резервной копии scripts/backup.sh
# (Фаза 24, Пакет B2).
#
# Безопасность:
#   * обязателен флаг подтверждения `--yes` (иначе скрипт ничего не меняет);
#   * перед стартом проверяются контрольные суммы `SHA256SUMS`;
#   * приложение останавливается на время восстановления БД и поднимается обратно;
#   * RESTORE ПЕРЕЗАПИСЫВАЕТ данные БД и содержимое бакета MinIO (--clean --if-exists
#     для БД, `mc mirror --overwrite --remove` для MinIO).
#
# Использование:
#   ./scripts/restore.sh --yes /path/to/backups/20261216T010203Z
#   ./scripts/restore.sh --yes --skip-minio backups/20261216T010203Z
#   COMPOSE_FILE=docker-compose.yml ENV_FILE=.env ./scripts/restore.sh --yes backups/<TS>
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
MINIO_BUCKET="${MINIO_BUCKET:-}"

CONFIRMED=0
SKIP_DB=0
SKIP_MINIO=0
BACKUP_DIR=""

usage() {
  sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes) CONFIRMED=1; shift ;;
    --skip-db) SKIP_DB=1; shift ;;
    --skip-minio) SKIP_MINIO=1; shift ;;
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "ERROR: неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
    *) BACKUP_DIR="$1"; shift ;;
  esac
done

if [[ "$CONFIRMED" -ne 1 ]]; then
  echo "ERROR: восстановление перезаписывает данные. Добавьте флаг --yes." >&2
  usage >&2
  exit 2
fi
if [[ -z "$BACKUP_DIR" || ! -d "$BACKUP_DIR" ]]; then
  echo "ERROR: укажите существующий каталог бэкапа (см. --help)." >&2
  exit 2
fi
if [[ ! -f "$BACKUP_DIR/SHA256SUMS" ]]; then
  echo "ERROR: в каталоге бэкапа нет SHA256SUMS: $BACKUP_DIR" >&2
  exit 1
fi

compose() {
  if [[ -f "$ENV_FILE" ]]; then
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
  else
    docker compose -f "$COMPOSE_FILE" "$@"
  fi
}

env_value() {
  local key="$1" default="${2:-}"
  if [[ -f "$ENV_FILE" ]]; then
    local value
    value="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- | tr -d '\r' || true)"
    value="${value%\"}"; value="${value#\"}"
    if [[ -n "$value" ]]; then echo "$value"; return; fi
  fi
  echo "$default"
}

if [[ -z "$MINIO_BUCKET" ]]; then
  MINIO_BUCKET="$(env_value MINIO_BUCKET materials)"
fi

echo "[restore] проверка контрольных сумм ($BACKUP_DIR/SHA256SUMS)"
(
  cd "$BACKUP_DIR"
  sha256sum -c SHA256SUMS
)

APP_SERVICES=(backend worker worker-bulk bot scraper proxy)
STOPPED=()
for svc in "${APP_SERVICES[@]}"; do
  if [[ -n "$(compose ps -q "$svc" 2>/dev/null || true)" ]]; then
    compose stop "$svc" >/dev/null || true
    STOPPED+=("$svc")
  fi
done
restart_services() {
  if [[ "${#STOPPED[@]}" -gt 0 ]]; then
    echo "[restore] запуск обратно: ${STOPPED[*]}"
    compose start "${STOPPED[@]}" >/dev/null || echo "WARN: не все сервисы запущены — проверьте docker compose ps" >&2
  fi
}
trap restart_services EXIT

if [[ "$SKIP_DB" -eq 0 ]]; then
  if [[ ! -s "$BACKUP_DIR/db.dump" ]]; then
    echo "ERROR: дамп БД отсутствует или пуст: $BACKUP_DIR/db.dump" >&2
    exit 1
  fi
  echo "[restore] PostgreSQL (pg_restore --clean --if-exists)"
  if ! compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --no-acl --single-transaction --exit-on-error' < "$BACKUP_DIR/db.dump"; then
    echo "ERROR: pg_restore завершился с ошибкой (БД могла остаться в исходном состоянии благодаря --single-transaction)" >&2
    exit 1
  fi
  echo "[restore] PostgreSQL: OK"
fi

if [[ "$SKIP_MINIO" -eq 0 ]]; then
  if [[ ! -d "$BACKUP_DIR/minio" ]]; then
    echo "ERROR: каталог MinIO в бэкапе отсутствует: $BACKUP_DIR/minio (или используйте --skip-minio)" >&2
    exit 1
  fi
  MINIO_CONTAINER="$(compose ps -q minio)"
  if [[ -z "$MINIO_CONTAINER" ]]; then
    echo "ERROR: сервис minio не запущен" >&2
    exit 1
  fi
  echo "[restore] MinIO bucket '$MINIO_BUCKET'"
  compose exec -T minio rm -rf /tmp/minio-restore >/dev/null 2>&1 || true
  docker cp "$BACKUP_DIR/minio" "$MINIO_CONTAINER:/tmp/minio-restore" >/dev/null
  if ! compose exec -T minio sh -c '
    set -e
    export MC_CONFIG_DIR=/tmp/.mc-restore
    rm -rf "$MC_CONFIG_DIR"
    mc --config-dir "$MC_CONFIG_DIR" alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mc --config-dir "$MC_CONFIG_DIR" mirror --overwrite --remove /tmp/minio-restore "local/'"$MINIO_BUCKET"'" >/dev/null
    rm -rf "$MC_CONFIG_DIR" /tmp/minio-restore
  '; then
    echo "ERROR: восстановление MinIO (mc mirror) завершилось с ошибкой" >&2
    exit 1
  fi
  echo "[restore] MinIO: OK"
fi

echo "[restore] Готово. Проверьте GET /health/ready и логи сервисов."
