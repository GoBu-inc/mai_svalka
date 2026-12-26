#!/usr/bin/env bash
# Восстановление PostgreSQL + MinIO + state из резервной копии scripts/backup.sh
# (W0-05, W1-05 / P1-29, P2-19).
#
# Безопасность:
#   * umask 077 и строгая валидация MINIO_BUCKET (защита от shell-инъекции);
#   * обязателен флаг подтверждения `--yes` (или `--verify-only` для сухой проверки);
#   * поддержка каталогов и зашифрованных архивов `*.tar.gz.enc` / `*.tar.gz.age`
#     с проверкой внешнего `.sha256` и очисткой временного каталога расшифровки;
#   * ДО остановки сервисов проверяется `SHA256SUMS` и ТОЧНОЕ совпадение списков
#     файлов `minio/` и `state/` с манифестом (лишний подброшенный файл блокирует restore);
#   * восстановление MinIO через одноразовый `docker run --rm --network container:<minio>`
#     с read-only bind-mount (без `/tmp` ×3 в контейнере minio и без `docker cp`);
#   * при сбое pg_restore/mc mirror/state сервисы НЕ поднимаются автоматически;
#   * `state/env.prod` никогда не перезаписывается автоматически (только предупреждение).
#
# Использование:
#   ./scripts/restore.sh --verify-only backups/20261216T010203Z.tar.gz.enc
#   ./scripts/restore.sh --yes /path/to/backups/20261216T010203Z
#   ./scripts/restore.sh --yes --skip-minio --skip-state backups/20261216T010203Z.tar.gz.age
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
SKIP_STATE=0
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
    --skip-state) SKIP_STATE=1; shift ;;
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "ERROR: неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [[ -n "$BACKUP_PATH" ]]; then
        echo "ERROR: лишний позиционный аргумент: $1" >&2
        usage >&2
        exit 2
      fi
      BACKUP_PATH="$1"
      shift
      ;;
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
    local line value
    line="$(grep -E "^[[:space:]]*${key}=" "$ENV_FILE" | tail -n 1 | tr -d '\r' || true)"
    if [[ -n "$line" ]]; then
      value="${line#*=}"
      value="${value#"${value%%[![:space:]]*}"}"
      if [[ "$value" == \"*\" ]]; then
        value="${value#\"}"
        value="${value%%\"*}"
      elif [[ "$value" == \'*\' ]]; then
        value="${value#\'}"
        value="${value%%\'*}"
      else
        value="${value%%[[:space:]]#*}"
        value="${value%"${value##*[![:space:]]}"}"
      fi
      if [[ -n "$value" ]]; then echo "$value"; return; fi
    fi
  fi
  echo "$default"
}

abs_path() {
  local target="$1"
  if command -v realpath >/dev/null 2>&1; then
    realpath "$target"
  else
    (cd "$target" && pwd -P)
  fi
}

resolve_volume() {
  local short_name="$1" project_name="${2:-}"
  local candidates=()
  if [[ -n "$project_name" ]]; then
    candidates+=("${project_name}_prod_${short_name}" "${project_name}_${short_name}")
  fi
  candidates+=("prod_${short_name}" "${short_name}")
  local cand
  for cand in "${candidates[@]}"; do
    if docker volume inspect "$cand" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

check_manifest_exact() {
  local dir_name="$1"
  local manifest_list actual_list
  manifest_list="$(mktemp "${TMPDIR:-/tmp}/mai-manifest-${RUN_ID}.XXXXXX")"
  actual_list="$(mktemp "${TMPDIR:-/tmp}/mai-actual-${RUN_ID}.XXXXXX")"
  TEMP_FILES+=("$manifest_list" "$actual_list")
  (
    cd "$BACKUP_DIR"
    awk -v p="${dir_name}/" '{ sub(/^[0-9a-fA-F]+ [ *]/, "", $0); sub(/^\.\//, "", $0); if (index($0, p) == 1) print $0 }' SHA256SUMS | LC_ALL=C sort > "$manifest_list"
    find "$dir_name" -type f | LC_ALL=C sort > "$actual_list"
  )
  if ! diff -u "$manifest_list" "$actual_list" >&2; then
    echo "ERROR: список файлов в ${dir_name}/ не совпадает с манифестом SHA256SUMS — восстановление отменено" >&2
    exit 1
  fi
}

if [[ -z "$MINIO_BUCKET" ]]; then
  MINIO_BUCKET="$(env_value MINIO_BUCKET materials)"
fi
validate_bucket "$MINIO_BUCKET"

[[ -z "$BACKUP_PASSPHRASE_FILE" ]] && BACKUP_PASSPHRASE_FILE="$(env_value BACKUP_PASSPHRASE_FILE "")"
[[ -z "$BACKUP_AGE_IDENTITY" ]] && BACKUP_AGE_IDENTITY="$(env_value BACKUP_AGE_IDENTITY "")"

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
BACKUP_DIR=""
TEMP_FILES=()
RESTORE_IN_PROGRESS=0
STOPPED=()

cleanup() {
  local rc=$?
  unset MINIO_ROOT_USER MINIO_ROOT_PASSWORD || true
  local tf
  for tf in "${TEMP_FILES[@]:-}"; do
    [[ -n "$tf" && -f "$tf" ]] && rm -f "$tf" || true
  done
  if [[ -n "$EXTRACT_TMP" && -d "$EXTRACT_TMP" ]]; then
    rm -rf "$EXTRACT_TMP" || true
  fi
  if [[ "$RESTORE_IN_PROGRESS" -eq 1 ]]; then
    echo "CRITICAL: восстановление прервано, сервисы оставлены остановленными для предотвращения рассинхрона данных" >&2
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
  check_manifest_exact "minio"
fi

if [[ "$SKIP_STATE" -eq 0 && -d "$BACKUP_DIR/state" ]]; then
  echo "[restore] сверка точного списка файлов state/ с SHA256SUMS"
  check_manifest_exact "state"
fi

if [[ "$SKIP_DB" -eq 0 && ! -s "$BACKUP_DIR/db.dump" ]]; then
  echo "ERROR: дамп БД отсутствует или пуст: $BACKUP_DIR/db.dump" >&2
  exit 1
fi

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
  echo "[restore][verify-only] OK: целостность и манифесты minio/ (и state/, если есть) подтверждены."
  exit 0
fi

APP_SERVICES=(proxy backend worker worker-bulk bot scraper tg_collector pgbouncer)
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
  compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "ANALYZE;"' >/dev/null || true
  echo "[restore] PostgreSQL: OK"
fi

MINIO_CONTAINER="$(compose ps -q minio 2>/dev/null || true)"
if [[ "$SKIP_MINIO" -eq 0 ]]; then
  if [[ -z "$MINIO_CONTAINER" ]]; then
    echo "ERROR: сервис minio не запущен" >&2
    exit 1
  fi
  echo "[restore] MinIO bucket '$MINIO_BUCKET' (потоковый mirror через временный контейнер)"
  MINIO_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$MINIO_CONTAINER")"
  BACKUP_MINIO_ABS="$(abs_path "$BACKUP_DIR/minio")"
  MINIO_ROOT_USER="$(compose exec -T minio printenv MINIO_ROOT_USER | tr -d '\r')"
  MINIO_ROOT_PASSWORD="$(compose exec -T minio printenv MINIO_ROOT_PASSWORD | tr -d '\r')"
  export MINIO_ROOT_USER MINIO_ROOT_PASSWORD

  if ! docker run --rm \
    --network "container:${MINIO_CONTAINER}" \
    -e MINIO_ROOT_USER \
    -e MINIO_ROOT_PASSWORD \
    -v "${BACKUP_MINIO_ABS}:/backup-in:ro" \
    --entrypoint sh \
    "$MINIO_IMAGE" -c '
      set -e
      umask 077
      BKT="$1"
      RUN_ID="$2"
      MC_DIR="/tmp/.mc-restore-${RUN_ID}"
      trap '\''rm -rf "$MC_DIR"'\'' EXIT
      mkdir -m 700 -p "$MC_DIR"
      mc --config-dir "$MC_DIR" alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
      mc --config-dir "$MC_DIR" mb --ignore-existing "local/${BKT}" >/dev/null
      mc --config-dir "$MC_DIR" mirror --overwrite --remove /backup-in "local/${BKT}" >/dev/null
    ' _ "$MINIO_BUCKET" "$RUN_ID"; then
    echo "ERROR: восстановление MinIO (mc mirror) завершилось с ошибкой" >&2
    exit 1
  fi
  unset MINIO_ROOT_USER MINIO_ROOT_PASSWORD
  echo "[restore] MinIO: OK"
fi

if [[ "$SKIP_STATE" -eq 0 && -d "$BACKUP_DIR/state" ]]; then
  PROJECT_NAME=""
  if [[ -n "$MINIO_CONTAINER" ]]; then
    PROJECT_NAME="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$MINIO_CONTAINER" 2>/dev/null || true)"
  fi
  REDIS_CONTAINER="$(compose ps -q redis 2>/dev/null || true)"
  if [[ -n "$REDIS_CONTAINER" ]]; then
    STATE_HELPER_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$REDIS_CONTAINER")"
  else
    STATE_HELPER_IMAGE="redis:7-alpine"
  fi
  for archive in "$BACKUP_DIR"/state/*.tar.gz; do
    [[ -f "$archive" ]] || continue
    name="$(basename "$archive" .tar.gz)"
    if vol="$(resolve_volume "$name" "$PROJECT_NAME")"; then
      echo "[restore] state/${name}.tar.gz -> volume '$vol'"
      gzip -dc "$archive" | docker run --rm -i --entrypoint sh -v "${vol}:/dst" "$STATE_HELPER_IMAGE" -c 'find /dst -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C /dst -xf -'
    else
      echo "[restore] WARN: volume для state/${name} не найден — пропуск (распакуйте вручную)" >&2
    fi
  done
  if [[ -f "$BACKUP_DIR/state/env.prod" ]]; then
    echo "[restore] WARN: в бэкапе найден state/env.prod — он НЕ перезаписывается автоматически; проверьте и скопируйте вручную." >&2
  fi
fi

# Поднимаем сервисы обратно ТОЛЬКО после успешного завершения всех шагов.
RESTORE_IN_PROGRESS=0
if [[ "${#STOPPED[@]}" -gt 0 ]]; then
  echo "[restore] запуск обратно: ${STOPPED[*]}"
  compose start "${STOPPED[@]}" >/dev/null || {
    echo "CRITICAL: не все сервисы удалось запустить — проверьте docker compose ps" >&2
    exit 1
  }
fi

echo "[restore] Готово. Проверьте GET /health/ready и логи сервисов."
