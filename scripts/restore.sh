#!/usr/bin/env bash
# Восстановление PostgreSQL + MinIO из резервной копии scripts/backup.sh
# (W0-05, P1-29).
#
# Безопасность:
#   * umask 077 и строгая валидация MINIO_BUCKET (защита от shell-инъекции);
#   * обязателен флаг подтверждения `--yes` (или `--verify-only` для сухой проверки);
#   * поддержка каталогов и зашифрованных архивов `*.tar.gz.enc` / `*.tar.gz.age`
#     с проверкой внешнего `.sha256` и очисткой временного каталога расшифровки;
#   * ДО остановки сервисов проверяется `SHA256SUMS` и ТОЧНОЕ совпадение списка
#     файлов `minio/` с манифестом (лишний подброшенный файл блокирует restore);
#   * при сбое pg_restore/mc mirror сервисы НЕ поднимаются автоматически,
#     чтобы не запустить стек в рассинхронизированном состоянии БД↔MinIO;
#   * секреты и имя бакета НЕ подставляются в строку sh -c.
#
# Использование:
#   ./scripts/restore.sh --verify-only backups/20261216T010203Z.tar.gz.enc
#   ./scripts/restore.sh --yes /path/to/backups/20261216T010203Z
#   ./scripts/restore.sh --yes --skip-minio backups/20261216T010203Z.tar.gz.age
#   COMPOSE_FILE=docker-compose.yml ENV_FILE=.env ./scripts/restore.sh --yes backups/<TS>
set -euo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
MINIO_BUCKET="${MINIO_BUCKET:-}"
BACKUP_PASSPHRASE_FILE="${BACKUP_PASSPHRASE_FILE:-}"
BACKUP_PASSPHRASE="${BACKUP_PASSPHRASE:-}"
BACKUP_AGE_IDENTITY="${BACKUP_AGE_IDENTITY:-}"

CONFIRMED=0
VERIFY_ONLY=0
SKIP_DB=0
SKIP_MINIO=0
BACKUP_PATH=""

usage() {
  sed -n '2,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes) CONFIRMED=1; shift ;;
    --verify-only) VERIFY_ONLY=1; shift ;;
    --skip-db) SKIP_DB=1; shift ;;
    --skip-minio) SKIP_MINIO=1; shift ;;
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "ERROR: неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
    *) BACKUP_PATH="$1"; shift ;;
  esac
done

validate_bucket() {
  local name="$1"
  if [[ ! "$name" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] || [[ "$name" == *".."* ]]; then
    echo "ERROR: недопустимое имя бакета MINIO_BUCKET (ожидается ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ без '..')" >&2
    exit 1
  fi
}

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
validate_bucket "$MINIO_BUCKET"

if [[ -z "$BACKUP_PASSPHRASE_FILE" ]]; then
  BACKUP_PASSPHRASE_FILE="$(env_value BACKUP_PASSPHRASE_FILE "")"
fi
if [[ -z "$BACKUP_AGE_IDENTITY" ]]; then
  BACKUP_AGE_IDENTITY="$(env_value BACKUP_AGE_IDENTITY "")"
fi

if [[ "$VERIFY_ONLY" -ne 1 && "$CONFIRMED" -ne 1 ]]; then
  echo "ERROR: восстановление перезаписывает данные. Добавьте флаг --yes (или используйте --verify-only)." >&2
  usage >&2
  exit 2
fi
if [[ -z "$BACKUP_PATH" || ! -e "$BACKUP_PATH" ]]; then
  echo "ERROR: укажите существующий каталог или зашифрованный архив бэкапа (см. --help)." >&2
  exit 2
fi

RUN_ID="$$"
EXTRACT_TMP=""
MANIFEST_LIST=""
ACTUAL_LIST=""
BACKUP_DIR=""
MINIO_TOUCHED=0
RESTORE_IN_PROGRESS=0
STOPPED=()

cleanup_minio_tmp() {
  if [[ "$MINIO_TOUCHED" -eq 1 ]]; then
    compose exec -T -e RUN_ID="$RUN_ID" minio sh -c 'rm -rf "/tmp/minio-restore-$1" "/tmp/.mc-restore-$1"' _ "$RUN_ID" >/dev/null 2>&1 || true
  fi
}

cleanup() {
  local rc=$?
  cleanup_minio_tmp
  if [[ -n "$MANIFEST_LIST" ]]; then
    rm -f "$MANIFEST_LIST" || true
  fi
  if [[ -n "$ACTUAL_LIST" ]]; then
    rm -f "$ACTUAL_LIST" || true
  fi
  if [[ -n "$EXTRACT_TMP" && -d "$EXTRACT_TMP" ]]; then
    rm -rf "$EXTRACT_TMP" || true
  fi
  if [[ "$RESTORE_IN_PROGRESS" -eq 1 ]]; then
    echo "CRITICAL: восстановление прервано, сервисы оставлены остановленными для предотвращения рассинхрона БД и MinIO" >&2
    if [[ "${#STOPPED[@]}" -gt 0 ]]; then
      echo "CRITICAL: остановленные сервисы: ${STOPPED[*]}" >&2
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT

if [[ -d "$BACKUP_PATH" ]]; then
  BACKUP_DIR="$BACKUP_PATH"
elif [[ "$BACKUP_PATH" == *.tar.gz.enc || "$BACKUP_PATH" == *.tar.gz.age ]]; then
  SHA_SIDE="${BACKUP_PATH}.sha256"
  if [[ ! -f "$SHA_SIDE" ]]; then
    echo "ERROR: отсутствует внешний файл контрольной суммы: $SHA_SIDE" >&2
    exit 1
  fi
  echo "[restore] проверка внешнего sha256 ($SHA_SIDE)"
  (
    cd "$(dirname "$BACKUP_PATH")"
    sha256sum -c "$(basename "$SHA_SIDE")"
  )
  EXTRACT_TMP="$(mktemp -d "${TMPDIR:-/tmp}/mai-restore-${RUN_ID}.XXXXXX")"
  chmod 700 "$EXTRACT_TMP"
  if [[ "$BACKUP_PATH" == *.tar.gz.enc ]]; then
    if ! command -v openssl >/dev/null 2>&1; then
      echo "ERROR: для расшифровки .enc требуется openssl" >&2
      exit 1
    fi
    echo "[restore] расшифровка (openssl) во временный каталог"
    if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
      if [[ ! -r "$BACKUP_PASSPHRASE_FILE" || ! -s "$BACKUP_PASSPHRASE_FILE" ]]; then
        echo "ERROR: BACKUP_PASSPHRASE_FILE отсутствует или пуст: $BACKUP_PASSPHRASE_FILE" >&2
        exit 1
      fi
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
        -pass "file:${BACKUP_PASSPHRASE_FILE}" -in "$BACKUP_PATH" \
        | tar -xzf - --no-same-owner --no-same-permissions -C "$EXTRACT_TMP"
    elif [[ -n "$BACKUP_PASSPHRASE" ]]; then
      export BACKUP_PASSPHRASE
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
        -pass "env:BACKUP_PASSPHRASE" -in "$BACKUP_PATH" \
        | tar -xzf - --no-same-owner --no-same-permissions -C "$EXTRACT_TMP"
    else
      echo "ERROR: для расшифровки .enc задайте BACKUP_PASSPHRASE_FILE или BACKUP_PASSPHRASE" >&2
      exit 1
    fi
  else
    if ! command -v age >/dev/null 2>&1; then
      echo "ERROR: для расшифровки .age требуется age" >&2
      exit 1
    fi
    if [[ -z "$BACKUP_AGE_IDENTITY" || ! -r "$BACKUP_AGE_IDENTITY" ]]; then
      echo "ERROR: для расшифровки .age задайте читаемый BACKUP_AGE_IDENTITY" >&2
      exit 1
    fi
    echo "[restore] расшифровка (age) во временный каталог"
    age -d -i "$BACKUP_AGE_IDENTITY" "$BACKUP_PATH" \
      | tar -xzf - --no-same-owner --no-same-permissions -C "$EXTRACT_TMP"
  fi
  BACKUP_DIR="$EXTRACT_TMP"
else
  echo "ERROR: неподдерживаемый формат бэкапа: $BACKUP_PATH (нужен каталог, *.tar.gz.enc или *.tar.gz.age)" >&2
  exit 2
fi

if [[ ! -f "$BACKUP_DIR/SHA256SUMS" ]]; then
  echo "ERROR: в каталоге бэкапа нет SHA256SUMS: $BACKUP_DIR" >&2
  exit 1
fi

echo "[restore] проверка контрольных сумм ($BACKUP_DIR/SHA256SUMS)"
(
  cd "$BACKUP_DIR"
  sha256sum -c SHA256SUMS
)

if [[ "$SKIP_MINIO" -eq 0 ]]; then
  if [[ ! -d "$BACKUP_DIR/minio" ]]; then
    echo "ERROR: каталог MinIO в бэкапе отсутствует: $BACKUP_DIR/minio (или используйте --skip-minio)" >&2
    exit 1
  fi
  echo "[restore] сверка точного списка файлов minio/ с SHA256SUMS"
  MANIFEST_LIST="$(mktemp "${TMPDIR:-/tmp}/mai-manifest-${RUN_ID}.XXXXXX")"
  ACTUAL_LIST="$(mktemp "${TMPDIR:-/tmp}/mai-actual-${RUN_ID}.XXXXXX")"
  (
    cd "$BACKUP_DIR"
    awk '{ sub(/^[0-9a-fA-F]+ [ *]/, "", $0); sub(/^\.\//, "", $0); if ($0 ~ /^minio\//) print $0 }' SHA256SUMS | LC_ALL=C sort > "$MANIFEST_LIST"
    find minio -type f | LC_ALL=C sort > "$ACTUAL_LIST"
  )
  if ! diff -u "$MANIFEST_LIST" "$ACTUAL_LIST" >&2; then
    rm -f "$MANIFEST_LIST" "$ACTUAL_LIST"
    echo "ERROR: список файлов в minio/ не совпадает с манифестом SHA256SUMS — восстановление отменено" >&2
    exit 1
  fi
  rm -f "$MANIFEST_LIST" "$ACTUAL_LIST"
fi

if [[ "$SKIP_DB" -eq 0 && ! -s "$BACKUP_DIR/db.dump" ]]; then
  echo "ERROR: дамп БД отсутствует или пуст: $BACKUP_DIR/db.dump" >&2
  exit 1
fi

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
  echo "[restore][verify-only] OK: целостность и манифест minio/ подтверждены."
  exit 0
fi

APP_SERVICES=(backend worker worker-bulk bot scraper proxy)
for svc in "${APP_SERVICES[@]}"; do
  if [[ -n "$(compose ps -q "$svc" 2>/dev/null || true)" ]]; then
    compose stop "$svc" >/dev/null || true
    STOPPED+=("$svc")
  fi
done
RESTORE_IN_PROGRESS=1

if [[ "$SKIP_DB" -eq 0 ]]; then
  echo "[restore] PostgreSQL (pg_restore --clean --if-exists)"
  if ! compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --no-acl --single-transaction --exit-on-error' < "$BACKUP_DIR/db.dump"; then
    echo "ERROR: pg_restore завершился с ошибкой (БД могла остаться в исходном состоянии благодаря --single-transaction)" >&2
    exit 1
  fi
  echo "[restore] PostgreSQL: OK"
fi

if [[ "$SKIP_MINIO" -eq 0 ]]; then
  MINIO_CONTAINER="$(compose ps -q minio)"
  if [[ -z "$MINIO_CONTAINER" ]]; then
    echo "ERROR: сервис minio не запущен" >&2
    exit 1
  fi
  echo "[restore] MinIO bucket '$MINIO_BUCKET'"
  MINIO_TOUCHED=1
  cleanup_minio_tmp
  MINIO_TOUCHED=1
  if ! docker cp "$BACKUP_DIR/minio" "$MINIO_CONTAINER:/tmp/minio-restore-${RUN_ID}" >/dev/null; then
    echo "ERROR: не удалось скопировать файлы MinIO в контейнер (docker cp)" >&2
    exit 1
  fi
  # Имя бакета и RUN_ID передаются через env и позиционные параметры (не в строку sh -c).
  if ! compose exec -T -e BKT="$MINIO_BUCKET" -e RUN_ID="$RUN_ID" minio sh -c '
    set -e
    umask 077
    BKT="$1"
    RUN_ID="$2"
    MC_DIR="/tmp/.mc-restore-${RUN_ID}"
    SRC_DIR="/tmp/minio-restore-${RUN_ID}"
    trap '\''rm -rf "$MC_DIR" "$SRC_DIR"'\'' EXIT
    rm -rf "$MC_DIR"
    mkdir -m 700 -p "$MC_DIR"
    mc --config-dir "$MC_DIR" alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mc --config-dir "$MC_DIR" mirror --overwrite --remove "$SRC_DIR" "local/${BKT}" >/dev/null
  ' _ "$MINIO_BUCKET" "$RUN_ID"; then
    echo "ERROR: восстановление MinIO (mc mirror) завершилось с ошибкой" >&2
    exit 1
  fi
  MINIO_TOUCHED=0
  echo "[restore] MinIO: OK"
fi

# Поднимаем сервисы обратно ТОЛЬКО после успешного завершения обоих шагов.
RESTORE_IN_PROGRESS=0
if [[ "${#STOPPED[@]}" -gt 0 ]]; then
  echo "[restore] запуск обратно: ${STOPPED[*]}"
  compose start "${STOPPED[@]}" >/dev/null || {
    echo "CRITICAL: не все сервисы удалось запустить — проверьте docker compose ps" >&2
    exit 1
  }
fi

echo "[restore] Готово. Проверьте GET /health/ready и логи сервисов."
