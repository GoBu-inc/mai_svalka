#!/usr/bin/env bash
# Резервное копирование PostgreSQL + MinIO + state для стека mai_svalka (W0-05, W1-05 / P1-29, P2-19).
#
# Что делает:
#   1. Валидирует MINIO_BUCKET (защита от shell-инъекции), RETENTION_DAYS,
#      настройки шифрования и запрет BACKUP_INCLUDE_ENV=1 без шифрования;
#   2. Собирает бэкап атомарно во временную директорию `.tmp.<PID>` с umask 077;
#   3. pg_dump -Fc --no-owner --no-acl + обязательный assert TABLE_COUNT > 0;
#   4. mc mirror бакета MinIO через одноразовый `docker run --rm --network container:<minio>`
#      с bind-mount `$WORK_DEST/minio:/backup-out` (без копии ×3 в /tmp контейнера minio!)
#      + assert MINIO_FILES > 0 (если не задан ALLOW_EMPTY_MINIO=1);
#   5. При BACKUP_INCLUDE_STATE=1 архивирует stateful-тома/каталоги
#      (`scraper_state`, `scraper_seed`, `app_state`, `tg_staging`, `caddy_data`)
#      в `state/*.tar.gz` (отсутствующие цели пропускаются с информативным логом);
#   6. При BACKUP_INCLUDE_ENV=1 (СТРОГО при включённом шифровании age/openssl!)
#      добавляет `state/env.prod` (chmod 600);
#   7. SHA256SUMS, chmod 700/600, опциональное шифрование (age или openssl
#      aes-256-cbc pbkdf2 iter=600000) с .sha256 и опциональный offsite (rclone / dir);
#   8. Ротация каталогов и зашифрованных архивов старше RETENTION_DAYS (14 дней).
#
# Использование:
#   ./scripts/backup.sh
#   ./scripts/backup.sh --dry-run
#   ./scripts/backup.sh --skip-state
#   BACKUP_INCLUDE_ENV=1 BACKUP_PASSPHRASE_FILE=/path/to/pass ./scripts/backup.sh
#   COMPOSE_FILE=docker-compose.yml ENV_FILE=.env ./scripts/backup.sh
#   ./scripts/backup.sh --backup-root /var/backups/mai_svalka --retention-days 30
#
# Результат:
#   * без шифрования: $BACKUP_ROOT/<UTC-дата>/{db.dump,db.toc.txt,minio/,state/,SHA256SUMS}
#   * с age:          $BACKUP_ROOT/<UTC-дата>.tar.gz.age (+ .sha256)
#   * с openssl:      $BACKUP_ROOT/<UTC-дата>.tar.gz.enc (+ .sha256)
set -euo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
BACKUP_ROOT="${BACKUP_ROOT:-$ROOT_DIR/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
MINIO_BUCKET="${MINIO_BUCKET:-}"
ALLOW_EMPTY_MINIO="${ALLOW_EMPTY_MINIO:-}"
BACKUP_REQUIRE_ENCRYPTION="${BACKUP_REQUIRE_ENCRYPTION:-}"
BACKUP_AGE_RECIPIENT="${BACKUP_AGE_RECIPIENT:-}"
BACKUP_AGE_RECIPIENTS_FILE="${BACKUP_AGE_RECIPIENTS_FILE:-}"
BACKUP_PASSPHRASE_FILE="${BACKUP_PASSPHRASE_FILE:-}"
BACKUP_PASSPHRASE="${BACKUP_PASSPHRASE:-}"
BACKUP_OFFSITE_RCLONE_DEST="${BACKUP_OFFSITE_RCLONE_DEST:-}"
BACKUP_OFFSITE_DIR="${BACKUP_OFFSITE_DIR:-}"
BACKUP_INCLUDE_STATE="${BACKUP_INCLUDE_STATE:-}"
BACKUP_INCLUDE_ENV="${BACKUP_INCLUDE_ENV:-}"
BACKUP_DISK_ALERT_PCT="${BACKUP_DISK_ALERT_PCT:-}"
TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-}"
TG_ADMIN_CHAT_ID="${TG_ADMIN_CHAT_ID:-0}"
DRY_RUN=0

send_tg_alert() {
  local msg="$1"
  if [[ -z "$TELEGRAM_BOT_TOKEN" || -z "$TG_ADMIN_CHAT_ID" || "$TG_ADMIN_CHAT_ID" == "0" ]]; then
    return 0
  fi
  if ! command -v curl >/dev/null 2>&1; then
    return 0
  fi
  curl -fsS -m 10 \
    -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TG_ADMIN_CHAT_ID}" \
    --data-urlencode "text=${msg}" >/dev/null 2>&1 || true
}

usage() {
  sed -n '2,32p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --backup-root) BACKUP_ROOT="$2"; shift 2 ;;
    --retention-days) RETENTION_DAYS="$2"; shift 2 ;;
    --skip-state) BACKUP_INCLUDE_STATE=0; shift ;;
    --include-env) BACKUP_INCLUDE_ENV=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: неизвестный аргумент: $1" >&2; usage >&2; exit 2 ;;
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

if [[ -z "$MINIO_BUCKET" ]]; then
  MINIO_BUCKET="$(env_value MINIO_BUCKET materials)"
fi
validate_bucket "$MINIO_BUCKET"

if [[ ! "$RETENTION_DAYS" =~ ^[0-9]+$ ]]; then
  echo "ERROR: некорректное значение RETENTION_DAYS: $RETENTION_DAYS" >&2
  exit 1
fi

[[ -z "$ALLOW_EMPTY_MINIO" ]] && ALLOW_EMPTY_MINIO="$(env_value ALLOW_EMPTY_MINIO 0)"
[[ -z "$BACKUP_REQUIRE_ENCRYPTION" ]] && BACKUP_REQUIRE_ENCRYPTION="$(env_value BACKUP_REQUIRE_ENCRYPTION 0)"
[[ -z "$BACKUP_AGE_RECIPIENT" ]] && BACKUP_AGE_RECIPIENT="$(env_value BACKUP_AGE_RECIPIENT "")"
[[ -z "$BACKUP_AGE_RECIPIENTS_FILE" ]] && BACKUP_AGE_RECIPIENTS_FILE="$(env_value BACKUP_AGE_RECIPIENTS_FILE "")"
[[ -z "$BACKUP_PASSPHRASE_FILE" ]] && BACKUP_PASSPHRASE_FILE="$(env_value BACKUP_PASSPHRASE_FILE "")"
[[ -z "$BACKUP_OFFSITE_RCLONE_DEST" ]] && BACKUP_OFFSITE_RCLONE_DEST="$(env_value BACKUP_OFFSITE_RCLONE_DEST "")"
[[ -z "$BACKUP_OFFSITE_DIR" ]] && BACKUP_OFFSITE_DIR="$(env_value BACKUP_OFFSITE_DIR "")"
[[ -z "$BACKUP_INCLUDE_STATE" ]] && BACKUP_INCLUDE_STATE="$(env_value BACKUP_INCLUDE_STATE 1)"
[[ -z "$BACKUP_INCLUDE_ENV" ]] && BACKUP_INCLUDE_ENV="$(env_value BACKUP_INCLUDE_ENV 0)"
[[ -z "$TELEGRAM_BOT_TOKEN" ]] && TELEGRAM_BOT_TOKEN="$(env_value TELEGRAM_BOT_TOKEN "")"
[[ "$TG_ADMIN_CHAT_ID" == "0" ]] && TG_ADMIN_CHAT_ID="$(env_value TG_ADMIN_CHAT_ID 0)"
[[ -z "$BACKUP_DISK_ALERT_PCT" ]] && BACKUP_DISK_ALERT_PCT="$(env_value BACKUP_DISK_ALERT_PCT 85)"

if [[ ! -f "$COMPOSE_FILE" ]]; then
  echo "ERROR: compose-файл не найден: $COMPOSE_FILE" >&2
  exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "WARN: env-файл не найден: $ENV_FILE (используются переменные окружения/дефолты)" >&2
fi

# Выбор режима шифрования.
ENC_MODE="none"
if [[ -n "$BACKUP_AGE_RECIPIENT" || -n "$BACKUP_AGE_RECIPIENTS_FILE" ]]; then
  ENC_MODE="age"
  if ! command -v age >/dev/null 2>&1; then
    echo "ERROR: запрошено шифрование age, но утилита 'age' не найдена" >&2
    exit 1
  fi
  if [[ -n "$BACKUP_AGE_RECIPIENTS_FILE" && ! -r "$BACKUP_AGE_RECIPIENTS_FILE" ]]; then
    echo "ERROR: BACKUP_AGE_RECIPIENTS_FILE недоступен для чтения: $BACKUP_AGE_RECIPIENTS_FILE" >&2
    exit 1
  fi
elif [[ -n "$BACKUP_PASSPHRASE_FILE" || -n "$BACKUP_PASSPHRASE" ]]; then
  ENC_MODE="openssl"
  if ! command -v openssl >/dev/null 2>&1; then
    echo "ERROR: запрошено шифрование openssl, но утилита 'openssl' не найдена" >&2
    exit 1
  fi
  if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
    if [[ ! -r "$BACKUP_PASSPHRASE_FILE" || ! -s "$BACKUP_PASSPHRASE_FILE" ]]; then
      echo "ERROR: BACKUP_PASSPHRASE_FILE отсутствует, пуст или недоступен для чтения: $BACKUP_PASSPHRASE_FILE" >&2
      exit 1
    fi
  fi
elif [[ "$BACKUP_REQUIRE_ENCRYPTION" == "1" ]]; then
  echo "ERROR: BACKUP_REQUIRE_ENCRYPTION=1, но не задан ни BACKUP_AGE_RECIPIENT(S_FILE), ни BACKUP_PASSPHRASE(_FILE)" >&2
  exit 1
fi

# W1-05 (P2-19): включение ENV_FILE (.env.prod) допустимо ТОЛЬКО с шифрованием!
if [[ "$BACKUP_INCLUDE_ENV" == "1" ]]; then
  if [[ "$ENC_MODE" == "none" ]]; then
    echo "ERROR: BACKUP_INCLUDE_ENV=1 требует включённого шифрования (age или openssl). Отказ сохранять ENV_FILE в открытом виде." >&2
    exit 1
  fi
  if [[ ! -r "$ENV_FILE" ]]; then
    echo "ERROR: BACKUP_INCLUDE_ENV=1, но файл $ENV_FILE отсутствует или недоступен для чтения" >&2
    exit 1
  fi
fi

if [[ -n "$BACKUP_OFFSITE_RCLONE_DEST" ]] && ! command -v rclone >/dev/null 2>&1; then
  echo "ERROR: задан BACKUP_OFFSITE_RCLONE_DEST, но утилита 'rclone' не найдена" >&2
  exit 1
fi

for svc in db minio; do
  if [[ -z "$(compose ps -q "$svc" 2>/dev/null || true)" ]]; then
    echo "ERROR: сервис '$svc' не запущен (compose: $COMPOSE_FILE)." >&2
    exit 1
  fi
done

# Проверка прав записи в BACKUP_ROOT (или ближайший существующий родитель).
check_dir="$BACKUP_ROOT"
while [[ ! -d "$check_dir" ]]; do
  parent_dir="$(dirname "$check_dir")"
  if [[ "$parent_dir" == "$check_dir" ]]; then
    break
  fi
  check_dir="$parent_dir"
done
if [[ ! -w "$check_dir" ]]; then
  echo "ERROR: каталог недоступен для записи: $check_dir (для BACKUP_ROOT=$BACKUP_ROOT)" >&2
  exit 1
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[backup][dry-run] конфигурация корректна"
  echo "[backup][dry-run] compose=$COMPOSE_FILE env=$ENV_FILE bucket=$MINIO_BUCKET"
  echo "[backup][dry-run] backup_root=$BACKUP_ROOT retention_days=$RETENTION_DAYS"
  echo "[backup][dry-run] encryption=$ENC_MODE require_encryption=${BACKUP_REQUIRE_ENCRYPTION:-0} allow_empty_minio=${ALLOW_EMPTY_MINIO:-0}"
  echo "[backup][dry-run] include_state=${BACKUP_INCLUDE_STATE:-1} include_env=${BACKUP_INCLUDE_ENV:-0}"
  echo "[backup][dry-run] offsite_rclone=${BACKUP_OFFSITE_RCLONE_DEST:-none} offsite_dir=${BACKUP_OFFSITE_DIR:-none}"
  echo "[backup][dry-run] сервисы db и minio доступны; запись и удаление не выполняются."
  exit 0
fi

TS="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_ID="$$"
DEST="$BACKUP_ROOT/$TS"
WORK_DEST="${DEST}.tmp.${RUN_ID}"
WORK_ARCHIVE=""
WORK_SHA=""
FINAL_PATH=""
FINAL_SHA=""
BACKUP_OK=0

LOCK_FILE="${BACKUP_LOCK_FILE:-}"
if [[ -z "$LOCK_FILE" ]]; then
  if [[ -w /var/lock ]]; then
    LOCK_FILE="/var/lock/mai_svalka_backup.lock"
  else
    LOCK_FILE="${TMPDIR:-/tmp}/mai_svalka_backup.lock"
  fi
fi
if command -v flock >/dev/null 2>&1; then
  exec 200>"$LOCK_FILE"
  if ! flock -n 200; then
    echo "ERROR: резервное копирование уже выполняется (lock: $LOCK_FILE)" >&2
    exit 1
  fi
fi

mkdir -p "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"
mkdir -m 700 "$WORK_DEST"

cleanup() {
  local rc=$?
  unset MINIO_ROOT_USER MINIO_ROOT_PASSWORD || true
  if [[ "$BACKUP_OK" -ne 1 ]]; then
    [[ -n "$WORK_DEST" && -e "$WORK_DEST" ]] && rm -rf "$WORK_DEST" || true
    [[ -n "$WORK_ARCHIVE" && -e "$WORK_ARCHIVE" ]] && rm -f "$WORK_ARCHIVE" || true
    [[ -n "$WORK_SHA" && -e "$WORK_SHA" ]] && rm -f "$WORK_SHA" || true
    send_tg_alert "🚨 АЛЕРТ: резервное копирование mai_svalka завершилось с ошибкой (rc=$rc)"
  fi
  exit "$rc"
}
trap cleanup EXIT

echo "[backup] PostgreSQL -> $WORK_DEST/db.dump"
if ! compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl' > "$WORK_DEST/db.dump"; then
  echo "ERROR: pg_dump завершился с ошибкой" >&2
  exit 1
fi
if [[ ! -s "$WORK_DEST/db.dump" ]]; then
  echo "ERROR: дамп PostgreSQL пустой" >&2
  exit 1
fi
DB_CONTAINER="$(compose ps -q db)"
DB_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$DB_CONTAINER")"
WORK_DEST_ABS="$(abs_path "$WORK_DEST")"
if ! docker run --rm -v "${WORK_DEST_ABS}:/dump:ro" "$DB_IMAGE" pg_restore --list /dump/db.dump > "$WORK_DEST/db.toc.txt"; then
  echo "ERROR: pg_restore --list не смог прочитать дамп" >&2
  exit 1
fi
TABLE_COUNT="$(grep -c ' TABLE ' "$WORK_DEST/db.toc.txt" || true)"
if (( TABLE_COUNT <= 0 )); then
  echo "ERROR: дамп PostgreSQL не содержит таблиц (TABLE_COUNT=$TABLE_COUNT)" >&2
  exit 1
fi
echo "[backup] pg_restore --list: OK (TABLE-записей: $TABLE_COUNT)"

echo "[backup] MinIO bucket '$MINIO_BUCKET' (потоковый mirror через временный контейнер, без /tmp ×3)"
MINIO_CONTAINER="$(compose ps -q minio)"
MINIO_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$MINIO_CONTAINER")"
mkdir -m 700 -p "$WORK_DEST/minio"
WORK_MINIO_ABS="$(abs_path "$WORK_DEST/minio")"

# Читаем креды из работающего контейнера minio в env процесса (не в argv/логи!).
MINIO_ROOT_USER="$(compose exec -T minio printenv MINIO_ROOT_USER | tr -d '\r')"
MINIO_ROOT_PASSWORD="$(compose exec -T minio printenv MINIO_ROOT_PASSWORD | tr -d '\r')"
export MINIO_ROOT_USER MINIO_ROOT_PASSWORD

USER_ARGS=()
if [[ "$(id -u)" -ne 0 ]]; then
  USER_ARGS=(-u "$(id -u):$(id -g)")
fi

if ! docker run --rm \
  --network "container:${MINIO_CONTAINER}" \
  "${USER_ARGS[@]}" \
  -e MINIO_ROOT_USER \
  -e MINIO_ROOT_PASSWORD \
  -v "${WORK_MINIO_ABS}:/backup-out" \
  --entrypoint sh \
  "$MINIO_IMAGE" -c '
    set -e
    umask 077
    BKT="$1"
    RUN_ID="$2"
    MC_DIR="/tmp/.mc-backup-${RUN_ID}"
    trap '\''rm -rf "$MC_DIR"'\'' EXIT
    mkdir -m 700 -p "$MC_DIR"
    mc --config-dir "$MC_DIR" alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mc --config-dir "$MC_DIR" mirror --overwrite "local/${BKT}" /backup-out >/dev/null
  ' _ "$MINIO_BUCKET" "$RUN_ID"; then
  echo "ERROR: резервное копирование MinIO (mc mirror) завершилось с ошибкой" >&2
  exit 1
fi
unset MINIO_ROOT_USER MINIO_ROOT_PASSWORD

MINIO_FILES="$(find "$WORK_DEST/minio" -type f | wc -l | tr -d ' ')"
if (( MINIO_FILES == 0 )) && [[ "$ALLOW_EMPTY_MINIO" != "1" ]]; then
  echo "ERROR: бакет MinIO пуст (MINIO_FILES=0). Для явного разрешения задайте ALLOW_EMPTY_MINIO=1" >&2
  exit 1
fi
echo "[backup] MinIO: файлов $MINIO_FILES"

# W1-05 (P2-19): бэкап stateful-томов/каталогов (пропуск отсутствующих с логом).
STATE_TARGETS=(
  "scraper_state:scraper/.state"
  "scraper_seed:scraper/seed"
  "app_state:backend/.state"
  "tg_staging:"
  "caddy_data:"
)
if [[ "$BACKUP_INCLUDE_STATE" == "1" || "$BACKUP_INCLUDE_ENV" == "1" ]]; then
  PROJECT_NAME="$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$MINIO_CONTAINER" 2>/dev/null || true)"
  REDIS_CONTAINER="$(compose ps -q redis 2>/dev/null || true)"
  if [[ -n "$REDIS_CONTAINER" ]]; then
    STATE_HELPER_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$REDIS_CONTAINER")"
  else
    STATE_HELPER_IMAGE="redis:7-alpine"
  fi
  mkdir -m 700 -p "$WORK_DEST/state"
fi

if [[ "$BACKUP_INCLUDE_STATE" == "1" ]]; then
  for spec in "${STATE_TARGETS[@]}"; do
    name="${spec%%:*}"
    host_rel="${spec#*:}"
    if vol="$(resolve_volume "$name" "$PROJECT_NAME")"; then
      echo "[backup] state/${name}.tar.gz <- volume '$vol'"
      docker run --rm --entrypoint sh -v "${vol}:/src:ro" "$STATE_HELPER_IMAGE" -c 'tar -C /src -cf - .' \
        | gzip -c > "$WORK_DEST/state/${name}.tar.gz"
      chmod 600 "$WORK_DEST/state/${name}.tar.gz"
    elif [[ -n "$host_rel" && -d "$ROOT_DIR/$host_rel" ]]; then
      echo "[backup] state/${name}.tar.gz <- dir './${host_rel}'"
      tar -C "$ROOT_DIR/$host_rel" -cf - . | gzip -c > "$WORK_DEST/state/${name}.tar.gz"
      chmod 600 "$WORK_DEST/state/${name}.tar.gz"
    else
      echo "[backup] state/${name}: пропущен (volume/каталог не найден)"
    fi
  done
fi

if [[ "$BACKUP_INCLUDE_ENV" == "1" ]]; then
  echo "[backup] state/env.prod <- $ENV_FILE (внутри зашифрованного архива)"
  cp "$ENV_FILE" "$WORK_DEST/state/env.prod"
  chmod 600 "$WORK_DEST/state/env.prod"
fi

# Удаляем пустой каталог state/, если ничего не попало.
if [[ -d "$WORK_DEST/state" ]] && [[ -z "$(find "$WORK_DEST/state" -type f -print -quit)" ]]; then
  rmdir "$WORK_DEST/state"
fi

echo "[backup] sha256sum и права 700/600"
(
  cd "$WORK_DEST"
  hash_targets=(db.dump db.toc.txt minio)
  [[ -d state ]] && hash_targets+=(state)
  find "${hash_targets[@]}" -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
find "$WORK_DEST" -type d -exec chmod 700 {} +
find "$WORK_DEST" -type f -exec chmod 600 {} +
echo "[backup] SHA256SUMS: $(wc -l < "$WORK_DEST/SHA256SUMS" | tr -d ' ') строк"

if [[ "$ENC_MODE" == "age" ]]; then
  FINAL_PATH="${DEST}.tar.gz.age"
  FINAL_SHA="${FINAL_PATH}.sha256"
  WORK_ARCHIVE="${FINAL_PATH}.tmp.${RUN_ID}"
  WORK_SHA="${FINAL_SHA}.tmp.${RUN_ID}"
  echo "[backup] шифрование (age) -> $FINAL_PATH"
  if [[ -n "$BACKUP_AGE_RECIPIENTS_FILE" ]]; then
    tar -C "$WORK_DEST" -czf - . | age -R "$BACKUP_AGE_RECIPIENTS_FILE" -o "$WORK_ARCHIVE"
  else
    tar -C "$WORK_DEST" -czf - . | age -r "$BACKUP_AGE_RECIPIENT" -o "$WORK_ARCHIVE"
  fi
  chmod 600 "$WORK_ARCHIVE"
  printf '%s  %s\n' "$(sha256sum "$WORK_ARCHIVE" | awk '{print $1}')" "$(basename "$FINAL_PATH")" > "$WORK_SHA"
  chmod 600 "$WORK_SHA"
  mv "$WORK_ARCHIVE" "$FINAL_PATH"
  mv "$WORK_SHA" "$FINAL_SHA"
  rm -rf "$WORK_DEST"
  WORK_DEST=""
  WORK_ARCHIVE=""
  WORK_SHA=""
elif [[ "$ENC_MODE" == "openssl" ]]; then
  FINAL_PATH="${DEST}.tar.gz.enc"
  FINAL_SHA="${FINAL_PATH}.sha256"
  WORK_ARCHIVE="${FINAL_PATH}.tmp.${RUN_ID}"
  WORK_SHA="${FINAL_SHA}.tmp.${RUN_ID}"
  echo "[backup] шифрование (openssl aes-256-cbc pbkdf2) -> $FINAL_PATH"
  if [[ -n "$BACKUP_PASSPHRASE_FILE" ]]; then
    tar -C "$WORK_DEST" -czf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
      -salt -pass "file:${BACKUP_PASSPHRASE_FILE}" -out "$WORK_ARCHIVE"
  else
    export BACKUP_PASSPHRASE
    tar -C "$WORK_DEST" -czf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 \
      -salt -pass "env:BACKUP_PASSPHRASE" -out "$WORK_ARCHIVE"
  fi
  chmod 600 "$WORK_ARCHIVE"
  printf '%s  %s\n' "$(sha256sum "$WORK_ARCHIVE" | awk '{print $1}')" "$(basename "$FINAL_PATH")" > "$WORK_SHA"
  chmod 600 "$WORK_SHA"
  mv "$WORK_ARCHIVE" "$FINAL_PATH"
  mv "$WORK_SHA" "$FINAL_SHA"
  rm -rf "$WORK_DEST"
  WORK_DEST=""
  WORK_ARCHIVE=""
  WORK_SHA=""
else
  FINAL_PATH="$DEST"
  mv "$WORK_DEST" "$FINAL_PATH"
  chmod 700 "$FINAL_PATH"
  WORK_DEST=""
fi

BACKUP_OK=1

if [[ -n "$BACKUP_OFFSITE_RCLONE_DEST" ]]; then
  echo "[backup] offsite rclone -> $BACKUP_OFFSITE_RCLONE_DEST"
  if ! rclone copy "$FINAL_PATH" "$BACKUP_OFFSITE_RCLONE_DEST"; then
    echo "ERROR: offsite rclone copy не удался для $FINAL_PATH" >&2
    exit 1
  fi
  if [[ -n "$FINAL_SHA" && -f "$FINAL_SHA" ]]; then
    if ! rclone copy "$FINAL_SHA" "$BACKUP_OFFSITE_RCLONE_DEST"; then
      echo "ERROR: offsite rclone copy не удался для $FINAL_SHA" >&2
      exit 1
    fi
  fi
fi

if [[ -n "$BACKUP_OFFSITE_DIR" ]]; then
  echo "[backup] offsite dir -> $BACKUP_OFFSITE_DIR"
  mkdir -p "$BACKUP_OFFSITE_DIR"
  chmod 700 "$BACKUP_OFFSITE_DIR"
  if [[ -d "$FINAL_PATH" ]]; then
    tmp_off="$BACKUP_OFFSITE_DIR/$(basename "$FINAL_PATH").tmp.${RUN_ID}"
    dst_off="$BACKUP_OFFSITE_DIR/$(basename "$FINAL_PATH")"
    cp -a "$FINAL_PATH" "$tmp_off"
    (cd "$tmp_off" && sha256sum -c SHA256SUMS >/dev/null)
    mv "$tmp_off" "$dst_off"
  else
    base_art="$(basename "$FINAL_PATH")"
    base_sha="$(basename "$FINAL_SHA")"
    cp "$FINAL_PATH" "$BACKUP_OFFSITE_DIR/${base_art}.tmp.${RUN_ID}"
    cp "$FINAL_SHA" "$BACKUP_OFFSITE_DIR/${base_sha}.tmp.${RUN_ID}"
    chmod 600 "$BACKUP_OFFSITE_DIR/${base_art}.tmp.${RUN_ID}" "$BACKUP_OFFSITE_DIR/${base_sha}.tmp.${RUN_ID}"
    mv "$BACKUP_OFFSITE_DIR/${base_art}.tmp.${RUN_ID}" "$BACKUP_OFFSITE_DIR/$base_art"
    mv "$BACKUP_OFFSITE_DIR/${base_sha}.tmp.${RUN_ID}" "$BACKUP_OFFSITE_DIR/$base_sha"
    (cd "$BACKUP_OFFSITE_DIR" && sha256sum -c "$base_sha" >/dev/null)
  fi
fi

echo "[backup] ротация старше $RETENTION_DAYS дней в $BACKUP_ROOT"
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
  -regex '.*/[0-9]{8}T[0-9]{6}Z' -mtime +"$RETENTION_DAYS" -print -exec rm -rf {} + || true
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type f -regextype posix-extended \
  -regex '.*/[0-9]{8}T[0-9]{6}Z\.tar\.gz\.(enc|age)(\.sha256)?' -mtime +"$RETENTION_DAYS" -print -exec rm -f {} + || true

echo "[backup] OK: $FINAL_PATH ($(du -sh "$FINAL_PATH" | cut -f1))"
if command -v df >/dev/null 2>&1 && [[ "$BACKUP_DISK_ALERT_PCT" =~ ^[0-9]+$ ]]; then
  DISK_PCT="$(df -P "$BACKUP_ROOT" 2>/dev/null | awk 'NR==2 {sub(/%/,"",$5); print $5}' || true)"
  if [[ "$DISK_PCT" =~ ^[0-9]+$ ]] && (( DISK_PCT > BACKUP_DISK_ALERT_PCT )); then
    echo "WARN: диск для бэкапов заполнен на ${DISK_PCT}% (> ${BACKUP_DISK_ALERT_PCT}%)" >&2
    send_tg_alert "⚠️ АЛЕРТ: диск для бэкапов mai_svalka заполнен на ${DISK_PCT}% (> ${BACKUP_DISK_ALERT_PCT}%)"
  fi
fi
