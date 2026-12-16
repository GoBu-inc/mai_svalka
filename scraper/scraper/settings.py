"""Конфигурация scraper из переменных окружения (без pydantic — минимальный вес)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _str(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool = False) -> bool:
    return _str(name, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str, default: str = "") -> tuple[str, ...]:
    """Список через запятую → кортеж без пустых элементов (для доменов)."""
    raw = _str(name, default)
    return tuple(item.strip().lower() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    ingest_url: str
    ingest_token: str
    gigachat_credentials: str

    llm_provider: str
    llm_model: str
    # Резервный провайдер: "" → фолбэк выключен (GigaChat отключён полностью).
    llm_fallback_provider: str
    llm_cooldown_seconds: float
    gigachat_scope: str
    gigachat_model: str
    gigachat_base_url: str
    # Резервный host GigaChat (legacy-поля, не используются — провайдер выключен).
    gigachat_fallback_base_url: str
    gigachat_timeout: float
    gigachat_verify_ssl: bool
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    llm_timeout: float
    llm_rps: float
    # --- Фаза 19: экономия токенов DeepSeek + Vision + дневной стоп-кран ---------
    llm_max_input_chars: int
    llm_max_output_tokens: int
    deepseek_autoheal_reasoning_effort: str
    deepseek_chat_reasoning_effort: str
    dossier_min_new_reviews: int
    vision_enabled: bool
    vision_min_ocr_chars: int
    vision_max_pages: int
    vision_max_image_px: int
    vision_jpeg_quality: int
    llm_max_calls_per_day: int
    vision_max_calls_per_day: int
    llm_max_daily_yuan: float
    llm_budget_state: str
    deepseek_price_cache_hit_per_m: float
    deepseek_price_input_per_m: float
    deepseek_price_output_per_m: float

    user_agent: str
    http_timeout: float
    verify_ssl: bool
    delay_min: float
    delay_max: float

    max_file_mb: int
    max_ingest_per_run: int
    # Сколько файлов `worker` может индексировать одновременно (защита от OOM).
    max_processing_materials: int
    auto_approve_confidence: float
    # Официальные домены МАИ: для них порог авто-одобрения ниже (файл заведомо учебный).
    trusted_domains: tuple[str, ...]
    auto_approve_confidence_official: float

    tick_seconds: int
    profile_batch: int
    min_reviews_for_profile: int
    # Сколько источников обходить за один тик (защита от «залпа» после добавления
    # источников: 10+ сайтов одновременно = бан/429).
    max_runs_per_tick: int

    health_port: int
    health_enabled: bool
    log_level: str

    allow_local_domains: bool
    max_depth_default: int
    max_pages_default: int

    # --- Фаза 3: Telegram-сборщик (сервис `tg_collector`, без ML) ---
    tg_enabled: bool
    tg_api_id: int
    tg_api_hash: str
    tg_session_string: str
    #: Файл сессии Telethon для интерактивного `tg-login` (Фаза 9A).
    tg_session_file: str
    #: Приоритет источников сессии: `file` (по умолчанию) или `string` (Фаза 12).
    #: `tg-login` обновляет файл, поэтому устаревшая `TG_SESSION_STRING` больше не
    #: блокирует сбор — при неавторизованной строке берётся файл (и наоборот).
    tg_session_prefer: str
    tg_admin_chat_id: int
    tg_proxy: str
    tg_max_file_mb: int
    tg_delay_min: float
    tg_delay_max: float
    tg_history_limit: int
    tg_album_wait: float
    tg_max_album_pages: int
    tg_auto_approve_confidence: float
    tg_reject_below: float
    tg_staging_dir: str
    tg_staging_max_mb: int
    tg_cloud_enabled: bool
    tg_github_token: str
    tg_ingest_batch: int
    tg_allowed_ext: tuple[str, ...]

    # --- Фото/сканы (все три источника) -------------------------------------
    #: Минимальная короткая сторона учебного изображения (мелкие превью/иконки — нет).
    image_min_side: int
    #: Минимальный размер файла изображения (аватарки/иконки часто 1–5 КБ).
    image_min_bytes: int
    #: Общий JSON-индекс перцептивных хэшей (dHash) для дедупа между источниками.
    image_hash_path: str
    #: Порог Хэмминга: ≤6 бит из 64 — «та же фотография, слегка пережатая».
    image_phash_distance: int
    #: Сколько групп изображений заливать с одного GitHub-репозитория.
    gh_max_image_groups_per_repo: int
    #: Максимум страниц в одной группе GitHub (альбом/папка конспекта).
    gh_max_images_per_group: int
    #: Максимум изображений одной веб-страницы в одном материале.
    web_max_images_per_page: int
    #: Telegram: минимальная короткая сторона фото (аватарки/стикеры — нет).
    tg_photo_min_side: int
    #: Telegram: окно серии подряд идущих фото одного автора (10–15 минут).
    tg_photo_series_minutes: int
    #: Telegram: максимум страниц в одном фото-конспекте (части сверх — отдельно).
    tg_max_photo_pages: int
    #: Файл с числовыми id приватных учебных чатов/форумов (по одному на строку).
    #: Пусто → `scraper/.state/tg_chats.txt` (в контейнере `/app/.state/tg_chats.txt`).
    tg_chats_file: str
    #: Сколько секунд ждать освобождения файлового lock Telegram-сессии.
    tg_lock_wait_seconds: int
    #: Автоматический инкрементальный TG-сбор из планировщика.
    tg_auto_sync_enabled: bool
    #: Интервал автосбора Telegram (минуты; по умолчанию 180 = каждые 3 часа).
    tg_sync_interval_minutes: int
    #: Сколько сообщений брать за один проход на канал (0/None — значение по умолчанию).
    tg_sync_max_messages: int
    #: Бюджет залитых файлов за прогон автосбора (0 — без лимита).
    tg_sync_max_files: int
    #: Бюджет файлов на один канал за прогон (0 — без лимита).
    tg_sync_max_per_channel: int
    #: Пакет D: порция сообщений на канал за один тик фонового сбора (150–200),
    #: чтобы историческая докачка не блокировала full-sync/планировщик.
    tg_sync_chunk_messages: int

    # --- Пакет D: автопоиск новых источников + адаптивное расписание -----------
    #: Включён ли периодический discovery-тик (GitHub-поиск, снежный ком и т.п.).
    discovery_enabled: bool
    #: Интервал discovery-тика, часы (по умолчанию раз в сутки).
    discovery_interval_hours: int
    #: Сколько репозиториев-кандидатов максимум добавлять за один discovery-тик.
    github_discovery_max_repos: int
    #: Пакет F1: не больше N новых репо одного GitHub-автора за цикл (анти-спам).
    github_discovery_max_per_author: int
    #: Пакет F1: автопилот источников (backend сам принимает/отсеивает кандидатов).
    auto_discovery_decide: bool
    #: Пакет F1: как часто дергать автопилот источников (минуты).
    auto_decide_interval_minutes: int
    #: Пакет F1: бюджет времени на тяжёлую часть тика (обход сайтов/TG), секунды.
    tick_budget_seconds: int
    #: Пакет H: глобальный поиск публичных Telegram-каналов (contacts.Search).
    tg_discovery_enabled: bool
    #: Интервал TG-разведки, часы (по умолчанию раз в сутки).
    tg_discovery_interval_hours: int
    #: Сколько поисковых запросов отправлять за суточный тик (4–6).
    tg_discovery_max_queries: int
    #: Пакет H: активный веб-поиск (DuckDuckGo/GitLab/Я.Диск/`t.me`).
    web_discovery_enabled: bool
    #: Интервал веб-поиска, часы (по умолчанию раз в сутки).
    web_discovery_interval_hours: int
    #: Сколько поисковых запросов отправлять за суточный тик (4–6).
    web_discovery_max_queries: int
    #: Дополнительный источник: публичные проекты GitLab.
    web_discovery_gitlab_enabled: bool

    # --- Фаза 14: ежедневное автоструктурирование («самохил») -----------------
    #: Включён ли ночной прогон из планировщика (`autonomous_maintenance`).
    maintenance_enabled: bool
    #: Ночное окно по локальному времени контейнера (часы 0–24, конец не включается).
    maintenance_hour_from: int
    maintenance_hour_to: int
    #: Минимальный интервал между прогонами, часы (24 = «раз в сутки»).
    maintenance_interval_hours: int
    #: 0 — обработать всю базу (limit для внешних прогонов через CLI).
    maintenance_limit: int
    #: Сколько досье обновлять за ночь (CLI может переопределить `--dossier-limit`).
    maintenance_dossier_limit: int
    maintenance_log: str
    maintenance_state: str

    # --- Полная автоматика: ночной full-sync + состояние планировщика -----------
    full_sync_enabled: bool
    full_sync_hour_from: int
    full_sync_hour_to: int
    full_sync_interval_hours: int
    full_sync_log: str
    scheduler_state: str

    # --- Фаза 18: автономная прод-архитектура (гибкие интервалы) ---------------
    #: Лимит файла GitHub-скрапера, МБ (GITHUB_MAX_FILE_MB, дефолт 100).
    github_max_file_mb: int
    #: GitHub-сбор раз в N часов (с проверкой SHA последнего коммита).
    github_sync_hours: int
    #: Сбор учебных материалов с сайтов раз в N часов.
    web_harvest_hours: int
    #: Обход отзывов о преподавателях раз в N дней.
    reviews_sync_days: int
    #: Быстрый инкрементальный автохил раз в N минут.
    autoheal_fast_minutes: int
    #: Глубокая ревизия: cron-выражение (5 полей, локальное время контейнера/МСК).
    autoheal_deep_cron: str
    #: Стартовый сбор, если полного прогона не было дольше N часов (0 — выкл).
    startup_sync_if_stale_hours: int
    #: Фаза 23 (P1-3): watchdog-лимит длительности стартового full-sync, минут
    #: (0 — без ограничения). После лимита оставшиеся этапы откладываются.
    startup_sync_max_minutes: int

    @property
    def tg_max_file_bytes(self) -> int:
        return self.tg_max_file_mb * 1024 * 1024

    @property
    def tg_ready(self) -> bool:
        """Все ли ключи на месте. Без ключей сервис корректно ждёт настройки.

        H-2 (аудит Фазы 10): раньше требовался ТОЛЬКО `TG_SESSION_STRING`, поэтому
        при живой файловой сессии (`tg-login` → `/app/.state/tg_user.session`)
        `tg_ready` был `False` и `probe`/`tg_collector` считали Telegram
        ненастроенным. Теперь достаточно строки сессии ИЛИ валидного файла.
        """
        return bool(self.tg_enabled and self.tg_api_id > 0 and self.tg_api_hash and self.tg_session_ready)

    @property
    def tg_keys_ready(self) -> bool:
        """Есть ли `TG_API_ID` + `TG_API_HASH` (значения не раскрываются)."""
        return bool(self.tg_api_id > 0 and self.tg_api_hash)

    @property
    def tg_session_ready(self) -> bool:
        """Есть ли авторизованная сессия: строка `TG_SESSION_STRING` или файл Telethon.

        Значения не печатаются никогда: только `bool`-факт наличия.
        """
        if self.tg_session_string:
            return True
        path = str(self.tg_session_file or "").strip()
        if not path:
            return False
        try:
            return Path(path).is_file()
        except OSError:
            return False

    def tg_auth_problems(self) -> list[str]:
        """Чего не хватает для read-only операций (`tg-discover`, `sync-tg-mai`)."""
        problems: list[str] = []
        if self.tg_api_id <= 0:
            problems.append("TG_API_ID не задан")
        if not self.tg_api_hash:
            problems.append("TG_API_HASH не задан")
        if not self.tg_session_ready:
            problems.append(
                "нет авторизованной сессии: docker compose exec -it scraper "
                "python -m scraper tg-login"
            )
        return problems

    def tg_config_problems(self) -> list[str]:
        """Человеко-читаемый список того, чего не хватает для старта сборщика."""
        problems: list[str] = []
        if not self.tg_enabled:
            problems.append("TG_COLLECTOR_ENABLED=false (сборщик выключен)")
        if self.tg_api_id <= 0:
            problems.append("TG_API_ID не задан")
        if not self.tg_api_hash:
            problems.append("TG_API_HASH не задан")
        if not self.tg_session_ready:
            problems.append(
                "нет сессии: задайте TG_SESSION_STRING или выполните "
                "`python -m scraper tg-login` (файл /app/.state/tg_user.session)"
            )
        if self.tg_admin_chat_id <= 0:
            problems.append("TG_ADMIN_CHAT_ID не задан (карточки модерации в бот не пойдут)")
        return problems

    @property
    def db_url(self) -> str:
        """Синхронный DSN для psycopg2 (в .env лежит asyncpg-вариант)."""
        url = self.database_url
        for prefix in ("postgresql+asyncpg://", "postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg2://" + url.split("://", 1)[1]
        return url

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024


LLM_PROVIDERS = {"deepseek", "stub"}
_LLM_DISABLED = {"", "none", "off", "disabled", "no"}


def _llm_provider() -> str:
    """SCRAPER_LLM_PROVIDER (новое) → SCRAPER_LLM_MODE (legacy) → LLM_PROVIDER → deepseek.

    Любое legacy-значение `gigachat` принудительно переводится на `deepseek`:
    GigaChat отключён во всех сервисах.
    """
    explicit = _str("SCRAPER_LLM_PROVIDER").strip().lower()
    legacy = _str("SCRAPER_LLM_MODE").strip().lower()
    value = explicit or legacy or _str("LLM_PROVIDER", "deepseek").strip().lower()
    if value == "gigachat":
        return "deepseek"
    return value if value in LLM_PROVIDERS else "deepseek"


def _llm_fallback_provider(primary: str) -> str:
    """Фолбэк по умолчанию выключен; GigaChat в цепочку не попадает никогда."""
    explicit = _str("SCRAPER_LLM_FALLBACK_PROVIDER").strip().lower()
    value = explicit or _str("LLM_FALLBACK_PROVIDER", "none").strip().lower()
    if value in _LLM_DISABLED or primary == "stub" or value == primary:
        return ""
    return value if value in LLM_PROVIDERS else ""


def _deepseek_model() -> str:
    return _str("DEEPSEEK_MODEL", "deepseek-flash")


def _gigachat_model() -> str:
    # Базовая GigaChat-2 доступна на бесплатном API_PERS; Pro/Max — платный тариф.
    return _str("GIGACHAT_MODEL", "GigaChat-2")


def _llm_model(provider: str) -> str:
    """Модель для логов/совместимости: явный SCRAPER_LLM_MODEL, иначе — модель провайдера."""
    explicit = _str("SCRAPER_LLM_MODEL").strip()
    if explicit:
        return explicit
    return _gigachat_model() if provider == "gigachat" else _deepseek_model()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    provider = _llm_provider()
    return Settings(
        database_url=_str("DATABASE_URL", "postgresql+asyncpg://forum:forum@db:5432/forum"),
        redis_url=_str("REDIS_URL", "redis://redis:6379/0"),
        ingest_url=_str(
            "SCRAPER_INGEST_URL", "http://backend:8000/internal/ingest/material"
        ),
        ingest_token=_str("SCRAPER_INGEST_TOKEN", "dev-ingest-token"),
        gigachat_credentials=_str("GIGACHAT_CREDENTIALS"),
        llm_provider=provider,
        llm_model=_llm_model(provider),
        llm_fallback_provider=_llm_fallback_provider(provider),
        llm_cooldown_seconds=_float("LLM_COOLDOWN_SECONDS", 300.0),
        gigachat_scope=_str("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
        gigachat_model=_gigachat_model(),
        gigachat_base_url=_str(
            "GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru/api/v1"
        ),
        gigachat_fallback_base_url=_str(
            "GIGACHAT_FALLBACK_BASE_URL", "https://api.giga.chat/v1"
        ),
        gigachat_timeout=_float("GIGACHAT_TIMEOUT", 60.0),
        # Цепочка TLS подписана корневым сертификатом Минцифры, которого нет в образе.
        gigachat_verify_ssl=_bool("GIGACHAT_VERIFY_SSL", False),
        deepseek_api_key=_str("DEEPSEEK_API_KEY"),
        deepseek_base_url=_str("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        deepseek_model=_deepseek_model(),
        llm_timeout=_float("SCRAPER_LLM_TIMEOUT", 60.0),
        llm_rps=_float("SCRAPER_LLM_RPS", 0.5),
        # --- Фаза 19: экономия токенов, Vision и дневной стоп-кран -----------------
        llm_max_input_chars=max(500, _int("LLM_MAX_INPUT_CHARS", 3000)),
        llm_max_output_tokens=max(50, _int("LLM_MAX_OUTPUT_TOKENS", 400)),
        deepseek_autoheal_reasoning_effort=(
            _str("DEEPSEEK_AUTOHEAL_REASONING_EFFORT", "none").strip().lower() or "none"
        ),
        deepseek_chat_reasoning_effort=(
            _str("DEEPSEEK_CHAT_REASONING_EFFORT", "low").strip().lower() or "low"
        ),
        dossier_min_new_reviews=max(1, _int("DOSSIER_MIN_NEW_REVIEWS", 3)),
        vision_enabled=_bool("VISION_ENABLED", True),
        vision_min_ocr_chars=max(0, _int("VISION_MIN_OCR_CHARS", 80)),
        vision_max_pages=max(1, min(5, _int("VISION_MAX_PAGES", 2))),
        vision_max_image_px=max(256, _int("VISION_MAX_IMAGE_PX", 1280)),
        vision_jpeg_quality=max(40, min(95, _int("VISION_JPEG_QUALITY", 75))),
        llm_max_calls_per_day=max(0, _int("LLM_MAX_CALLS_PER_DAY", 800)),
        vision_max_calls_per_day=max(0, _int("VISION_MAX_CALLS_PER_DAY", 300)),
        llm_max_daily_yuan=max(0.0, _float("LLM_MAX_DAILY_YUAN", 4.0)),
        llm_budget_state=_str("LLM_BUDGET_STATE", "/app/.state/llm_budget.json"),
        deepseek_price_cache_hit_per_m=_float("DEEPSEEK_PRICE_CACHE_HIT_PER_M", 0.1),
        deepseek_price_input_per_m=_float("DEEPSEEK_PRICE_INPUT_PER_M", 1.0),
        deepseek_price_output_per_m=_float("DEEPSEEK_PRICE_OUTPUT_PER_M", 4.0),
        user_agent=_str(
            "SCRAPER_USER_AGENT",
            "MAIStudentHubBot/0.1 (+https://github.com/mai-svalka; educational crawler)",
        ),
        http_timeout=_float("SCRAPER_HTTP_TIMEOUT", 20.0),
        # Госсайты РФ (mai.ru) часто отдают цепочку от корневого сертификата Минцифры,
        # которого нет в контейнере. Отключается глобально или per-source (config_json.verify_ssl).
        verify_ssl=_bool("SCRAPER_VERIFY_SSL", True),
        delay_min=_float("SCRAPER_DELAY_MIN", 1.5),
        delay_max=_float("SCRAPER_DELAY_MAX", 3.0),
        # Фаза 18: единый лимит 100 МБ (веб-скрапер, как MAX_UPLOAD_MB/TG_MAX_FILE_MB).
        max_file_mb=max(1, min(100, _int("SCRAPER_MAX_FILE_MB", 100))),
        max_ingest_per_run=_int("SCRAPER_MAX_INGEST_PER_RUN", 5),
        # Не отправляем следующий файл, пока `worker` не разгребёт очередь: PDF
        # реального пособия = 500–900 чанков и ~1 ГиБ RAM пика.
        max_processing_materials=max(1, _int("SCRAPER_MAX_PROCESSING_MATERIALS", 3)),
        auto_approve_confidence=_float("SCRAPER_AUTO_APPROVE_CONFIDENCE", 0.75),
        trusted_domains=_list("SCRAPER_TRUSTED_DOMAINS", "mai.ru,institutes.mai.ru"),
        auto_approve_confidence_official=_float(
            "SCRAPER_AUTO_APPROVE_CONFIDENCE_OFFICIAL", 0.6
        ),
        tick_seconds=_int("SCRAPER_TICK_SECONDS", 60),
        profile_batch=_int("SCRAPER_PROFILE_BATCH", 2),
        min_reviews_for_profile=_int("SCRAPER_MIN_REVIEWS", 3),
        max_runs_per_tick=max(1, _int("SCRAPER_MAX_RUNS_PER_TICK", 2)),
        health_port=_int("SCRAPER_HEALTH_PORT", 9100),
        health_enabled=_bool("SCRAPER_HEALTH_ENABLED", True),
        log_level=_str("SCRAPER_LOG_LEVEL", "INFO").upper(),
        allow_local_domains=_bool("SCRAPER_ALLOW_LOCAL_DOMAINS", False),
        max_depth_default=_int("SCRAPER_MAX_DEPTH", 2),
        max_pages_default=_int("SCRAPER_MAX_PAGES", 50),
        # --- Фаза 3: Telegram ---
        tg_enabled=_bool("TG_COLLECTOR_ENABLED", False),
        tg_api_id=_int("TG_API_ID", 0),
        tg_api_hash=_str("TG_API_HASH"),
        tg_session_string=_str("TG_SESSION_STRING"),
        tg_session_file=_str("TG_SESSION_FILE", "/app/.state/tg_user.session"),
        # Фаза 12: чем проверять сессию в первую очередь. `tg-login` пишет файл,
        # а в `.env` может остаться устаревшая TG_SESSION_STRING — берём файл первым
        # и автоматически откатываемся на строку, если файл не авторизован.
        tg_session_prefer=_str("TG_SESSION_PREFER", "file").strip().lower(),
        tg_admin_chat_id=_int("TG_ADMIN_CHAT_ID", 0),
        # Тот же приём, что у сервиса bot: если TG_PROXY не задан, берём ALL_PROXY.
        tg_proxy=_str("TG_PROXY") or _str("ALL_PROXY"),
        # Фаза 18: лимит согласован с backend MAX_UPLOAD_MB=100; сверх 100 МБ не пускаем
        # (скачивание стримится на диск, но worker всё равно не должен получать больше).
        tg_max_file_mb=max(1, min(100, _int("TG_MAX_FILE_MB", 100))),
        tg_delay_min=_float("TG_DELAY_MIN", 2.0),
        tg_delay_max=_float("TG_DELAY_MAX", 5.0),
        tg_history_limit=_int("TG_HISTORY_LIMIT", 100),
        tg_album_wait=_float("TG_ALBUM_WAIT", 2.5),
        tg_max_album_pages=_int("TG_MAX_ALBUM_PAGES", 12),
        tg_auto_approve_confidence=_float("TG_AUTO_APPROVE_CONFIDENCE", 0.80),
        tg_reject_below=_float("TG_REJECT_BELOW", 0.45),
        tg_staging_dir=_str("TG_STAGING_DIR", "/staging"),
        tg_staging_max_mb=_int("TG_STAGING_MAX_MB", 2048),
        tg_cloud_enabled=_bool("TG_CLOUD_ENABLED", True),
        tg_github_token=_str("GITHUB_TOKEN"),
        tg_ingest_batch=_int("TG_INGEST_BATCH", 3),
        tg_allowed_ext=_list(
            "TG_ALLOWED_EXT",
            ".pdf,.doc,.docx,.txt,.md,.py,.cpp,.c,.h,.ipynb,.zip,.rar,.7z",
        ),
        # --- Фото/сканы: безопасные дефолты, переопределяются в .env ----------
        image_min_side=max(200, _int("SCRAPER_IMAGE_MIN_SIDE", 350)),
        image_min_bytes=max(1024, _int("SCRAPER_IMAGE_MIN_BYTES", 12 * 1024)),
        image_hash_path=_str("SCRAPER_IMAGE_HASHES", "/app/.state/image_hashes.json"),
        image_phash_distance=max(0, _int("SCRAPER_IMAGE_PHASH_DISTANCE", 6)),
        gh_max_image_groups_per_repo=max(1, _int("SCRAPER_GH_MAX_IMAGE_GROUPS", 4)),
        gh_max_images_per_group=max(1, _int("SCRAPER_GH_MAX_IMAGES_PER_GROUP", 30)),
        web_max_images_per_page=max(1, _int("SCRAPER_WEB_MAX_IMAGES_PER_PAGE", 25)),
        tg_photo_min_side=max(200, _int("TG_PHOTO_MIN_SIDE", 360)),
        tg_photo_series_minutes=max(1, _int("TG_PHOTO_SERIES_MINUTES", 12)),
        tg_max_photo_pages=max(1, _int("TG_MAX_PHOTO_PAGES", 40)),
        # --- Автоматический Telegram-сбор (defaults безопасны) -------------------
        tg_chats_file=_str("TG_CHATS_FILE"),
        tg_lock_wait_seconds=max(0, _int("TG_LOCK_WAIT_SECONDS", 60)),
        tg_auto_sync_enabled=_bool("TG_AUTO_SYNC_ENABLED", True),
        # Фаза 18: TG_SYNC_MINUTES (30) — основной ключ; TG_SYNC_INTERVAL_MINUTES — legacy.
        tg_sync_interval_minutes=max(
            1, _int("TG_SYNC_MINUTES", _int("TG_SYNC_INTERVAL_MINUTES", 30))
        ),
        tg_sync_max_messages=max(50, _int("TG_SYNC_MAX_MESSAGES", 1500)),
        tg_sync_max_files=max(0, _int("TG_SYNC_MAX_FILES", 0)),
        tg_sync_max_per_channel=max(0, _int("TG_SYNC_MAX_PER_CHANNEL", 0)),
        tg_sync_chunk_messages=max(50, _int("TG_SYNC_CHUNK_MESSAGES", 200)),
        # --- Пакет D: автопоиск источников ---
        discovery_enabled=_bool("DISCOVERY_ENABLED", True),
        discovery_interval_hours=max(1, _int("DISCOVERY_INTERVAL_HOURS", 24)),
        github_discovery_max_repos=max(1, _int("GITHUB_DISCOVERY_MAX_REPOS", 20)),
        # --- Пакет F1: автопилот источников и бюджет тика ---
        github_discovery_max_per_author=max(
            1, _int("GITHUB_DISCOVERY_MAX_PER_AUTHOR", 4)
        ),
        auto_discovery_decide=_bool("AUTO_DISCOVERY_DECIDE", True),
        auto_decide_interval_minutes=max(5, _int("AUTO_DECIDE_INTERVAL_MINUTES", 60)),
        tick_budget_seconds=max(60, _int("SCRAPER_TICK_BUDGET_SECONDS", 600)),
        # --- Пакет H: глобальный поиск источников (TG + веб + Я.Диск) ----------
        tg_discovery_enabled=_bool("TG_DISCOVERY_ENABLED", True),
        tg_discovery_interval_hours=max(1, _int("TG_DISCOVERY_INTERVAL_HOURS", 24)),
        tg_discovery_max_queries=max(1, min(8, _int("TG_DISCOVERY_MAX_QUERIES", 5))),
        web_discovery_enabled=_bool("WEB_DISCOVERY_ENABLED", True),
        web_discovery_interval_hours=max(1, _int("WEB_DISCOVERY_INTERVAL_HOURS", 24)),
        web_discovery_max_queries=max(1, min(8, _int("WEB_DISCOVERY_MAX_QUERIES", 5))),
        web_discovery_gitlab_enabled=_bool("WEB_DISCOVERY_GITLAB_ENABLED", True),
        # --- Фаза 14: самохил (безопасные дефолты, переопределяются в .env) -----
        maintenance_enabled=_bool("SCRAPER_MAINTENANCE_ENABLED", True),
        maintenance_hour_from=max(0, min(23, _int("SCRAPER_MAINTENANCE_HOUR_FROM", 2))),
        maintenance_hour_to=max(0, min(24, _int("SCRAPER_MAINTENANCE_HOUR_TO", 5))),
        maintenance_interval_hours=max(1, _int("SCRAPER_MAINTENANCE_INTERVAL_HOURS", 24)),
        maintenance_limit=max(0, _int("SCRAPER_MAINTENANCE_LIMIT", 0)),
        maintenance_dossier_limit=max(1, _int("SCRAPER_MAINTENANCE_DOSSIER_LIMIT", 25)),
        maintenance_log=_str("SCRAPER_MAINTENANCE_LOG", "/app/.state/maintenance.log"),
        maintenance_state=_str(
            "SCRAPER_MAINTENANCE_STATE", "/app/.state/maintenance_state.json"
        ),
        # --- Ночной full-sync из планировщика (legacy; ручной CLI всегда доступен) -
        full_sync_enabled=_bool("SCRAPER_FULL_SYNC_ENABLED", False),
        full_sync_hour_from=max(0, min(23, _int("SCRAPER_FULL_SYNC_HOUR_FROM", 2))),
        full_sync_hour_to=max(0, min(24, _int("SCRAPER_FULL_SYNC_HOUR_TO", 5))),
        full_sync_interval_hours=max(1, _int("SCRAPER_FULL_SYNC_INTERVAL_HOURS", 24)),
        full_sync_log=_str("SCRAPER_FULL_SYNC_LOG", "/app/.state/full_sync.log"),
        scheduler_state=_str(
            "SCRAPER_SCHEDULER_STATE", "/app/.state/scheduler_state.json"
        ),
        # --- Фаза 18: автономный планировщик ------------------------------------
        github_max_file_mb=max(1, min(100, _int("GITHUB_MAX_FILE_MB", 100))),
        github_sync_hours=max(1, _int("GITHUB_SYNC_HOURS", 24)),
        web_harvest_hours=max(1, _int("WEB_HARVEST_HOURS", 24)),
        reviews_sync_days=max(1, _int("REVIEWS_SYNC_DAYS", 7)),
        autoheal_fast_minutes=max(1, _int("AUTOHEAL_FAST_MINUTES", 45)),
        autoheal_deep_cron=_str("AUTOHEAL_DEEP_CRON", "0 4 * * 0").strip() or "0 4 * * 0",
        startup_sync_if_stale_hours=max(0, _int("STARTUP_SYNC_IF_STALE_HOURS", 6)),
        startup_sync_max_minutes=max(0, _int("STARTUP_SYNC_MAX_MINUTES", 60)),
    )
