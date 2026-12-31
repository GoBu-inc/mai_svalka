from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    database_url: str
    redis_url: str
    minio_endpoint: str
    minio_public_endpoint: str = "localhost:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str = "materials"
    minio_secure: bool = False
    cookie_secure: bool = False

    # --- Пул подключений PostgreSQL (API, W1-02 / B-1.2, W5-03 / PgBouncer) ---
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_timeout: int = 10
    db_pool_recycle: int = 1800
    db_statement_timeout_ms: int = 15000
    db_use_pgbouncer: bool = False
    database_direct_url: str = ""

    # --- Разделение Redis (W5-03 / B-6.2): broker/state vs cache ---
    redis_cache_url: str = ""

    # --- Изоляция ML-инференса (W5-03 / B-6.1) ---
    ml_service_url: str = ""
    ml_service_timeout: float = 60.0
    ml_service_retries: int = 2

    # --- Наблюдаемость и Prod-hardening (W5-04 / B-5.1, P2-18, P2-20, F.1) ---
    app_env: str = "dev"
    backend_workers: int = Field(default=2, ge=1, le=32)
    enable_api_docs: bool | None = None
    enable_openapi_docs: bool | None = None
    allowed_hosts: str = "*"
    log_format: str = ""
    log_level: str = "INFO"
    metrics_token: str = ""
    sentry_dsn: str = ""
    redis_app_user: str = "default"
    block_legacy_unsanitized_downloads: bool = True
    teacher_card_cache_ttl_sec: int = Field(default=300, ge=10, le=86_400)
    ml_embed_max_length: int = Field(default=512, ge=64, le=8192)
    ml_queue_timeout_sec: float = Field(default=2.0, gt=0.0, le=60.0)
    ml_http_read_timeout_sec: float = Field(default=15.0, gt=0.5, le=300.0)

    @property
    def effective_redis_cache_url(self) -> str:
        """URL кэш-инстанса Redis (`allkeys-lru`), fallback на основной `redis_url`."""
        return str(self.redis_cache_url or "").strip() or str(self.redis_url or "").strip()

    @property
    def is_prod(self) -> bool:
        return str(self.app_env or "").strip().lower() in {"prod", "production"}

    @property
    def api_docs_enabled(self) -> bool:
        if self.enable_api_docs is not None:
            return bool(self.enable_api_docs)
        if self.enable_openapi_docs is not None:
            return bool(self.enable_openapi_docs)
        return not self.is_prod

    @property
    def effective_log_format(self) -> str:
        raw = str(self.log_format or "").strip().lower()
        if raw in {"json", "text"}:
            return raw
        return "json" if self.is_prod else "text"

    @property
    def allowed_host_list(self) -> list[str]:
        hosts = [item.strip() for item in str(self.allowed_hosts or "").split(",") if item.strip()]
        return hosts or ["*"]

    # --- Transactional Outbox relay (W1-04 / B-2.1) ---
    outbox_relay_enabled: bool = True
    outbox_poll_interval_seconds: float = 2.0
    outbox_batch_size: int = 20
    outbox_max_attempts: int = 8
    outbox_claim_timeout_seconds: int = 180
    outbox_done_retention_days: int = 7

    # --- GC 14-дневных бэкапов legacy_storage_key через Outbox (Трек B.2) ---
    legacy_backup_gc_enabled: bool = False
    legacy_backup_retention_days: int = Field(default=14, ge=1, le=365)
    legacy_backup_gc_batch_size: int = Field(default=200, ge=1, le=2000)

    # --- Реестр takedown_hashes (Трек B.4) ---
    #: Максимальное расстояние Хэмминга 64-битного dHash для блокировки (0..12).
    takedown_dhash_max_distance: int = Field(default=4, ge=0, le=12)

    # --- Подсистема сбора знаний (scraper) ---
    # Токен для внутреннего эндпоинта приёма найденных файлов (fail-closed: пусто → 503).
    # Должен совпадать с SCRAPER_INGEST_TOKEN в сервисе scraper.
    scraper_ingest_token: str = ""
    # Адрес сервиса scraper для /scraper/health (docker-сеть).
    scraper_health_url: str = "http://scraper:9100/health"
    # Обязательный токен админских ручек (fail-closed: пусто → 403).
    admin_api_token: str | None = None
    # Подмешивать досье преподавателей в /search/ai.
    ai_teacher_context: bool = True
    # Единый скоуп применимости материалов (`origin_*` + `material_applicability`, W2-05).
    enable_applicability_scope: bool = True

    # --- Фронтенд и отладка (значения по умолчанию безопасны для локалки) ---
    # Источники CORS через запятую: «http://localhost:5173,https://hub.example».
    cors_origins: str = "http://localhost:5173"
    # Отдавать ли в /search/ai служебный `debug_context` (сырые чанки). В проде — False.
    ai_debug_context: bool = False
    # Порог релевантности реранкера (сигмоида 0…1): чанки ниже порога не идут в
    # `sources`/`source_items`. Без него на вопрос без совпадений в документах
    # («Кто такой светлый джедай?») в источники попадал случайный PDF.
    ai_rerank_min_score: float = 0.30
    # Трек A.1b: сколько RRF-кандидатов отдавать в CrossEncoder реранкер (10..60).
    ai_rerank_candidates: int = Field(default=24, ge=10, le=60)
    # W3-02 (B-4.1, B-0.4): опциональный fallback на LLM-извлечение ключевых слов
    # при 0 принятых чанках (по умолчанию выключен — 0 лишних вызовов DeepSeek).
    ai_llm_keyword_fallback: bool = False
    # Сколько релевантных чанков после реранкера передавать в LLM и бюджет контекста.
    ai_rag_top_chunks: int = 6
    ai_rag_max_context_chars: int = 6000
    ai_rag_max_chunks_per_material: int = 3
    # Привязывать первого найденного автора, если в строке «Иванов И.И., Петров П.П.»
    # распознано несколько преподавателей (иначе teacher_id остаётся NULL).
    auto_link_first_author: bool = True
    # Максимальный размер одного загружаемого файла, МБ.
    max_upload_mb: int = 100
    # Суммарный лимит всех файлов одного запроса, МБ (защита от 5×100 МБ залпом).
    max_upload_request_mb: int = 300
    # Доверенные прокси для `X-Forwarded-For`: список IP/CIDR через запятую.
    # По умолчанию — внутренние docker-сети и localhost: заголовок от внешнего
    # клиента (не из этого списка) игнорируется, IP берётся из сокета.
    trusted_proxies: str = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    # Окно дедупликации просмотров материала (сек): один IP/токен = один +1 views.
    view_dedup_seconds: int = 3600
    # Публичный адрес сайта для ссылок в Telegram-боте (H-6).
    public_web_url: str = "http://localhost:5173"

    # --- Лимиты платного ИИ-поиска (`/search/ai`) ---
    # Аудит 11.12.2026 (P0-5): без лимитов платный DeepSeek можно было тратить
    # неограниченно. Значения можно переопределить в `.env`.
    ai_rate_per_token_hour: int = 10
    ai_rate_per_ip_hour: int = 60
    ai_rate_per_day: int = 300

    # --- Анти-спам анонимной загрузки (`POST /materials`) ---
    # Аудит 12.12.2026 (P2-9): лимитов не было вовсе, а количество файлов в одной
    # multipart-загрузке ничем не ограничивалось.
    upload_rate_per_token_hour: int = 10
    upload_rate_per_ip_hour: int = 30
    upload_rate_per_day: int = 200
    #: Максимум файлов в одной загрузке (совпадает с проверкой в `POST /materials`).
    max_upload_files: int = 5

    # --- UGC: студенческие загрузки (web + Telegram-бот) ----------------------
    # Отдельный набор лимитов: массовый сбор `scraper` (/internal/ingest/material)
    # сюда не попадает и продолжает жить по `max_upload_mb`.
    #: Максимальный размер одного файла UGC, МБ (единый лимит 100 МБ, как MAX_UPLOAD_MB).
    ugc_max_file_mb: int = 100
    #: Сколько фото разрешено в одном наборе (альбом склеивается в один PDF).
    ugc_max_photos: int = 40
    #: Скользящее окно: не более N загрузок за WINDOW_MINUTES минут на пользователя.
    ugc_rate_per_window: int = 5
    ugc_window_minutes: int = 10
    #: Суточная квота загрузок на пользователя/IP (скользящее окно 24 ч).
    ugc_rate_per_day: int = 20
    #: Минимальная сторона фото, px: меньше — иконка/скриншот, а не конспект.
    ugc_min_image_side: int = 350
    #: Даунскейл длинной стороны и качество JPEG (как в `scraper/tg/merge.py`).
    ugc_photo_max_side: int = 1600
    ugc_photo_jpeg_quality: int = 80
    #: Порог Хэмминга для 64-битного dHash (перцептивный дедуп фото).
    ugc_phash_distance: int = 6
    #: Максимум записей dHash, которые сравниваем за один запрос.
    ugc_phash_scan: int = 20_000
    #: Админ/доверенный автор может публиковать сразу, минуя карантин.
    ugc_autoapprove_admins: bool = True
    #: Токен внутреннего UGC-эндпоинта бота; при allow_bot_token_fallback=False обязан
    #: быть задан и отличаться от SCRAPER_INGEST_TOKEN (иначе 503).
    bot_ingest_token: str | None = None
    #: Явное разрешение dev-фолбэка BOT_INGEST_TOKEN → SCRAPER_INGEST_TOKEN (строго false в prod).
    allow_bot_token_fallback: bool = False
    #: Секрет HMAC-SHA256 для производных anon_token и owner_key Telegram-пользователей (P1-26).
    anon_token_hmac_secret: str = ""
    #: Производный hex-ключ HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN) для проверки initData TMA (W4-05).
    #: В prod backend НЕ получает сырой TELEGRAM_BOT_TOKEN (инвариант least-privilege W1-05).
    tg_webapp_data_secret: str = ""
    #: Максимальный возраст auth_date для initData Telegram Mini App (секунды).
    tg_webapp_max_age_seconds: int = Field(default=86_400, ge=30)
    #: Флаг включения пилота Telegram Mini App (W4-05).
    enable_tma: bool = True
    #: Срок жизни подписанной HttpOnly cookie `tg_verified` (Трек A.3 / F.1).
    tg_verified_cookie_ttl_seconds: int = Field(default=30 * 24 * 3600, ge=300)

    @property
    def tg_webapp_max_age_sec(self) -> int:
        return int(self.tg_webapp_max_age_seconds)

    @property
    def tg_verified_cookie_ttl_sec(self) -> int:
        return int(self.tg_verified_cookie_ttl_seconds)

    # --- NAT-устойчивый двухуровневый Rate Limiting (Трек A.3) ----------------
    #: Множитель per-IP потолка для HMAC-подтверждённых TG/TMA-пользователей (`verified_tg`).
    nat_ip_limit_multiplier: int = Field(default=8, ge=1, le=20)
    #: Персональные минутные лимиты поиска и автодополнения для `verified_tg`.
    search_rate_per_user_minute: int = Field(default=60, ge=1)
    autocomplete_rate_per_user_minute: int = Field(default=90, ge=1)

    # --- Self-hosted SHA-256 Proof-of-Work на запись для `anon_web` (Трек A.3) -
    #: В dev по умолчанию выключен (`false`), в prod (`docker-compose.prod.yml`) — `true`.
    pow_write_enabled: bool = False
    #: Сложность PoW в ведущих нулевых битах SHA-256 (~150–300 мс в браузере при 18).
    pow_difficulty_bits: int = Field(default=18, ge=10, le=24)
    #: Время жизни выданного PoW-challenge (секунды).
    pow_challenge_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    #: Мягкий лимит на выдачу PoW-задач (`GET /auth/pow-challenge`), запросов/мин на IP.
    pow_challenge_rate_per_ip_minute: int = Field(default=60, ge=1)

    # --- Голосование (`POST /materials/{id}/vote`, W1-05 / P2-11) -------------
    vote_rate_per_token_hour: int = 30
    vote_rate_per_ip_hour: int = 60
    vote_rate_per_day: int = 300

    # --- Форум: антиспам (Фаза 24, Пакет B1, аудит P1-4) ----------------------
    # `POST /threads` и `POST /threads/{id}/posts` без лимитов позволяли анонимно
    # писать мегабайтные посты и спамить. Лимиты — namespace `forum`.
    forum_rate_per_token_hour: int = 5
    forum_rate_per_ip_hour: int = 30
    forum_rate_per_day: int = 100
    # --- Отзывы о преподавателях (Пакет F2: из бота и API) -------------------
    # Тот же антиспам-подход, что у форума: 5/час на пользователя, 20/час на IP,
    # 100 в сутки (значения переопределяются через `.env`).
    review_rate_per_token_hour: int = 5
    review_rate_per_ip_hour: int = 20
    review_rate_per_day: int = 100
    # --- Поиск и автодополнение: мягкий лимит на IP (защита БД от парсинга) ---
    # Не мешает обычному пользователю (120 запросов в минуту), но режет скрипты.
    search_rate_per_ip_minute: int = 120
    autocomplete_rate_per_ip_minute: int = 120

    # --- Жалобы на материалы и баг-репорты (Фаза 16) -------------------------
    #: Скользящее окно приёма жалоб: не более N за час на reporter_key/IP.
    reports_rate_per_hour: int = 5
    #: Суточный предохранитель на reporter_key/IP.
    reports_rate_per_day: int = 25
    #: Максимальный размер скриншота-вложения, МБ.
    reports_max_attachment_mb: int = 10

    # --- Пакет F1: автопилот источников (без ручного approve в Telegram) -------
    # `AUTO_DISCOVERY_DECIDE=true` (по умолчанию) — автопилот сам принимает и
    # отсеивает кандидатов `discovered_sources` и отключает мусорные источники
    # после реальных прогонов; `false` возвращает ручной `/discover`.
    auto_discovery_decide: bool = True
    #: Сколько пограничных кандидатов за проход проверять коротким AI-классификатором.
    auto_discovery_max_ai_calls: int = 5

    @property
    def cors_origin_list(self) -> list[str]:
        """`CORS_ORIGINS` как список без пустых элементов и хвостовых слэшей."""
        return [
            origin.strip().rstrip("/")
            for origin in str(self.cors_origins).split(",")
            if origin and origin.strip()
        ]

    # --- LLM: единый провайдер DeepSeek ---
    # Смена значения подхватывается после рестарта контейнеров
    # (`docker compose restart backend worker`), кэш HF при этом не трогается.
    llm_provider: str = "deepseek"
    # Резервный провайдер отключён (всегда None).
    llm_fallback_provider: str | None = None
    # Circuit-breaker: сколько секунд пропускать провайдера после «жёсткой» ошибки
    # (402 «кончились средства», 401/403 «битый ключ»). Транзиентные ошибки — не дольше 30 с.
    llm_cooldown_seconds: float = 300.0
    # Фоновое извлечение метаданных в `worker`/`worker-bulk` тоже через DeepSeek,
    # но под жёстким дневным стоп-краном (`llm_budget.py`).
    worker_llm_provider: str = "deepseek"
    # --- Фаза 19: экономия токенов, Vision и дневной стоп-кран ------------------
    llm_max_input_chars: int = 3000
    llm_max_output_tokens: int = 400
    vision_max_output_tokens: int = Field(default=800, ge=64, le=4096)
    deepseek_autoheal_reasoning_effort: str = "none"
    deepseek_chat_reasoning_effort: str = "low"
    dossier_min_new_reviews: int = 3
    vision_enabled: bool = True
    vision_min_ocr_chars: int = 80
    vision_max_pages: int = 2
    vision_max_image_px: int = 1280
    vision_jpeg_quality: int = 75
    llm_max_calls_per_day: int = 800
    vision_max_calls_per_day: int = 300
    llm_max_daily_yuan: float = 4.0
    llm_budget_state: str = "/app/.state/llm_budget.json"
    deepseek_price_cache_hit_per_m: float = 0.1
    deepseek_price_input_per_m: float = 1.0
    deepseek_price_output_per_m: float = 4.0

    # --- OCR фото/сканов в worker (tesseract/poppler уже в образе) ------------
    #: Сколько страниц PDF-скана распознавать (legacy; см. `ocr_max_scan_pages`).
    worker_ocr_max_pages: int = 40
    #: OCR-бомбы: если у PDF нет текстового слоя и страниц больше N — распознаём
    #: только первые N (титульник/оглавление/начало), сам PDF сохраняется целиком.
    ocr_max_scan_pages: int = 25
    #: Языки tesseract: русский + английский (формулы/латиница в конспектах).
    worker_ocr_lang: str = "rus+eng"
    #: DPI рендера страницы PDF перед OCR (200 — компромисс качество/память).
    worker_ocr_dpi: int = 200

    # --- Фаза 20: индексация аномально больших файлов (worker-bulk) ------------
    # W0-03 (P0-01): `visibility_timeout` Redis-брокера Celery (сек), согласован
    # с таймаутами задач индексации (задача завершается раньше перевыдачи).
    celery_visibility_timeout: int = 900
    # Таймауты задач индексации (`process_document`/`process_pdf_file`).
    # Фаза 24 (аудит P1-1): согласованы с `VISIBILITY_TIMEOUT=900` — задача обязана
    # завершиться раньше, чем Redis переотдаст её второму воркеру.
    index_task_soft_time_limit: int = 840
    index_task_time_limit: int = 880
    #: Сколько чанков аномального файла считаем эмбеддингами (CPU): остальные
    #: сохраняются с `embedding IS NULL` (поиск по `search_tsv` работает), файл и
    #: `materials.search_tsv`/`content_text` остаются полными.
    max_embed_chunks: int = 1500
    #: Жёсткий потолок строк `document_chunks` для аномальных файлов (68 МБ
    #: markdown = ~113k чанков — в БД столько не пишем).
    max_index_chunks: int = 5000

    deepseek_api_key: str | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    # Таймаут одного HTTP-запроса к DeepSeek (сек).
    deepseek_timeout: float = 60.0

    # `extra="ignore"` обязателен: в локальном `.env` могут оставаться legacy-ключи.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    def validate_prod_security(self) -> None:
        """Fail-closed валидация секретов и токенов при старте в `prod`."""
        if not self.is_prod:
            return
        insecure = {"", "dev-ingest-token", "change-me", "changeme"}
        required_secrets: dict[str, str] = {
            "ADMIN_API_TOKEN": str(self.admin_api_token or "").strip(),
            "SCRAPER_INGEST_TOKEN": str(self.scraper_ingest_token or "").strip(),
            "BOT_INGEST_TOKEN": str(self.bot_ingest_token or "").strip(),
            "ANON_TOKEN_HMAC_SECRET": str(self.anon_token_hmac_secret or "").strip(),
        }
        missing = [name for name, val in required_secrets.items() if val.lower() in insecure]
        if missing:
            raise RuntimeError(
                f"Prod security check failed: missing/insecure secrets: {', '.join(missing)}"
            )
        if self.allow_bot_token_fallback:
            raise RuntimeError("ALLOW_BOT_TOKEN_FALLBACK must be false in prod")
        if self.enable_tma:
            tma_secret = str(self.tg_webapp_data_secret or "").strip()
            if len(tma_secret) != 64:
                raise RuntimeError("TG_WEBAPP_DATA_SECRET must be configured in prod when ENABLE_TMA=true")
            try:
                bytes.fromhex(tma_secret)
            except ValueError as exc:
                raise RuntimeError("TG_WEBAPP_DATA_SECRET must be valid 64-char hex in prod") from exc

        distinct_check = dict(required_secrets)
        metrics_tok = str(self.metrics_token or "").strip()
        if metrics_tok:
            distinct_check["METRICS_TOKEN"] = metrics_tok
        seen: dict[str, str] = {}
        for name, val in distinct_check.items():
            prev = seen.get(val)
            if prev is not None:
                raise RuntimeError(f"Prod security check failed: {name} must differ from {prev}")
            seen[val] = name

settings = Settings()