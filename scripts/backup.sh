#!/usr/bin/env bash
# Резервное копирование PostgreSQL + MinIO для стека mai_svalka (Фаза 24, Пакет B2).
#
# Что делает:
#   1. pg_dump -Fc --no-owner --no-acl (бинарный сжатый дамп) + проверка размера и
#      `pg_restore --list` (дамп читается и содержит таблицы);
#   2. резервная копия бакета MinIO через `mc mirror` (объекты копируются в
#      контейнер, затем `docker cp` на хост) — с понятной ошибкой при сбое;
#   3. контрольные суммы sha256 (SHA256SUMS) по дампу и объектам MinIO;
#   4. ротация: каталоги бэкапов старше RETENTION_DAYS (по умолчанию 14) удаляются.
#
# Использование (на Linux VPS, из корня репозитория):
#   ./scripts/backup.sh
#   COMPOSE_FILE=docker-compose.yml ENV_FILE=.env ./scripts/backup.sh   # локальный dev-стенд
#   ./scripts/backup.sh --backup-root /var/backups/mai_svalka --retention-days 30
#
# Результат: $BACKUP_ROOT/<UTC-дата>/db.dump, db.toc.txt, minio/, SHA256SUMS
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
BACKUP_ROOT="${BACKUP_ROOT:-$ROOT_DIR/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
MINIO_BUCKET="${MINIO_BUCKET:-}"

usage() {
  sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --backup-root) BACKUP_ROOT="$2"; shift 2 ;;
    --retention-days) RETENTION_DAYS="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ ! -f "$COMPOSE_FILE" ]]; then
  echo "ERROR: compose-файл не найден: $COMPOSE_FILE" >&2
  exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "WARN: env-файл не найден: $ENV_FILE (используются переменные окружения/дефолты)" >&2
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

for svc in db minio; do
  if [[ -z "$(compose ps -q "$svc" 2>/dev/null || true)" ]]; then
    echo "ERROR: сервис '$svc' не запущен (compose: $COMPOSE_FILE)." >&2
    exit 1
  fi
done

TS="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$BACKUP_ROOT/$TS"
mkdir -p "$DEST"

echo "[backup] PostgreSQL -> $DEST/db.dump"
if ! compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl' > "$DEST/db.dump"; then
  echo "ERROR: pg_dump завершился с ошибкой" >&2
  rm -f "$DEST/db.dump"
  exit 1
fi
if [[ ! -s "$DEST/db.dump" ]]; then
  echo "ERROR: дамп PostgreSQL пустой" >&2
  rm -f "$DEST/db.dump"
  exit 1
fi
if ! compose exec -T db pg_restore --list < "$DEST/db.dump" > "$DEST/db.toc.txt"; then
  echo "ERROR: pg_restore --list не смог прочитать дамп" >&2
  exit 1
fi
TABLE_COUNT="$(grep -c ' TABLE ' "$DEST/db.toc.txt" || true)"
echo "[backup] pg_restore --list: OK (TABLE-записей: $TABLE_COUNT)"

echo "[backup] MinIO bucket '$MINIO_BUCKET'"
MINIO_CONTAINER="$(compose ps -q minio)"
if ! compose exec -T minio sh -c '
  set -e
  export MC_CONFIG_DIR=/tmp/.mc-backup
  rm -rf "$MC_CONFIG_DIR" /tmp/minio-backup
  mkdir -p /tmp/minio-backup
  mc --config-dir "$MC_CONFIG_DIR" alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
  mc --config-dir "$MC_CONFIG_DIR" mirror --overwrite "local/'"$MINIO_BUCKET"'" /tmp/minio-backup >/dev/null
  rm -rf "$MC_CONFIG_DIR"
'; then
  echo "ERROR: резервное копирование MinIO (mc mirror) завершилось с ошибкой" >&2
  exit 1
fi
rm -rf "$DEST/minio"
if ! docker cp "$MINIO_CONTAINER:/tmp/minio-backup" "$DEST/minio" >/dev/null; then
  echo "ERROR: не удалось скопировать объекты MinIO на хост (docker cp)" >&2
  exit 1
fi
compose exec -T minio rm -rf /tmp/minio-backup >/dev/null 2>&1 || true
mkdir -p "$DEST/minio"
MINIO_FILES="$(find "$DEST/minio" -type f | wc -l | tr -d ' ')"
echo "[backup] MinIO: файлов $MINIO_FILES"

echo "[backup] sha256sum"
(
  cd "$DEST"
  find db.dump db.toc.txt minio -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
echo "[backup] SHA256SUMS: $(wc -l < "$DEST/SHA256SUMS" | tr -d ' ') строк"

echo "[backup] ротация старше $RETENTION_DAYS дней в $BACKUP_ROOT"
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
  -regex '.*/[0-9]{8}T[0-9]{6}Z' -mtime +"$RETENTION_DAYS" -print -exec rm -rf {} + || true

echo "[backup] OK: $DEST ($(du -sh "$DEST" | cut -f1))"
