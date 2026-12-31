# Многостадийный образ backend (W5-03 / B-6.1: тонкие образы без torch при INSTALL_ML=false).
#   * `dev`  — локальный docker-compose.yml: bind-mount ./backend:/app, uvicorn --reload.
#   * `prod` — docker-compose.prod.yml: код внутри образа, non-root пользователь `app`,
#              uvicorn без --reload (число воркеров через BACKEND_WORKERS, дефолт 1) за Caddy.
# При INSTALL_ML=false (по умолчанию для prod) torch/sentence-transformers НЕ ставятся,
# а инференс идёт в выделенный `ml-service` по ML_SERVICE_URL.

FROM python:3.12-slim AS base
ARG INSTALL_ML=false
WORKDIR /app

# Пакет E: официальные сертификаты Минцифры РФ (Russian Trusted Root/Sub CA) в
# системный store — для внешних HTTPS-запросов с валидной проверкой TLS.
COPY certs/russian_trusted_root_ca.pem /usr/local/share/ca-certificates/russian_trusted_root_ca.crt
COPY certs/russian_trusted_sub_ca.pem /usr/local/share/ca-certificates/russian_trusted_sub_ca.crt

RUN apt-get update && apt-get install -y \
    ca-certificates \
    tesseract-ocr \
    tesseract-ocr-rus \
    poppler-utils \
    tzdata \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Конвертация legacy .doc в PDF через headless LibreOffice (выделенный кэшируемый слой).
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer-nogui \
    fonts-dejavu-core \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# 1. Опциональный локальный ML-стек (пинованные версии CPU torch + sentence-transformers).
RUN if [ "$INSTALL_ML" = "true" ]; then \
      pip install --no-cache-dir "torch==2.15.0" --index-url https://download.pytorch.org/whl/cpu \
      && pip install --no-cache-dir "sentence-transformers==6.3.0"; \
    fi

# 2. Копируем pyproject.toml и ставим базовые зависимости.
COPY pyproject.toml ./
RUN pip install --no-cache-dir -e . || pip install --no-cache-dir $(python -c "import tomllib;print(' '.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))")

COPY . .
COPY --from=mai_shared mai_common /opt/mai_common
RUN chmod -R a+rX /opt/mai_common
ENV PYTHONPATH=/app:/opt \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false

# --- dev: локальный стенд (bind-mount ./backend:/app, горячая перезагрузка) ---
FROM base AS dev
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

# --- prod: non-root, без --reload, BACKEND_WORKERS (дефолт 1) за reverse-proxy ---
FROM base AS prod
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/app \
    HF_HOME=/home/app/.cache/huggingface \
    BACKEND_WORKERS=1 \
    FORWARDED_ALLOW_IPS="127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /home/app/.cache/huggingface /app/.state /staging \
       /scraper/seed /scraper/.state \
    && chown -R app:app /home/app /app /staging /scraper

USER app
EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers \"${BACKEND_WORKERS:-1}\" --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\""]
