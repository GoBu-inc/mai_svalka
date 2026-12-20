# Многостадийный образ backend (Фаза 24, Пакет B2).
#   * `dev`  — локальный docker-compose.yml: bind-mount ./backend:/app, uvicorn --reload.
#   * `prod` — docker-compose.prod.yml: код внутри образа, non-root пользователь `app`,
#              uvicorn без --reload (число воркеров через BACKEND_WORKERS, дефолт 1) за Caddy (--proxy-headers).
# Внимание: HF-кэш в прод-образе живёт в /home/app/.cache/huggingface (HF_HOME),
# в dev — в /root/.cache/huggingface (external-том mai_svalka_hf_cache).

FROM python:3.12-slim AS base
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
# 1. Устанавливаем CPU-версию PyTorch (вместо тяжелой CUDA-версии)
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
# 2. Копируем pyproject.toml и ставим остальные зависимости
COPY pyproject.toml ./
RUN pip install --no-cache-dir -e . || pip install --no-cache-dir $(python -c "import tomllib;print(' '.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))")

COPY . .
COPY --from=mai_shared mai_common /opt/mai_common
RUN chmod -R a+rX /opt/mai_common
ENV PYTHONPATH=/app:/opt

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

# Пакет F1: non-root `app` (uid 10001) должен иметь права на запись:
#   * объединённого CA-бандла Минцифры — он пишется в /tmp (tls_ca.py, 1777);
#   * HF_HOME=/home/app/.cache/huggingface, /app/.state (llm_budget.json);
#   * /staging (общий том tg_staging для бота);
#   * /scraper/seed и /scraper/.state — сюда backend пишет tg_channels.yaml /
#     tg_chats.txt (админ-команды /add_tg, пост-чек автопилота). Без явного
#     mkdir+chown Docker создавал эти точки монтирования от root (PermissionError).
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /home/app/.cache/huggingface /app/.state /staging \
       /scraper/seed /scraper/.state \
    && chown -R app:app /home/app /app /staging /scraper

USER app
EXPOSE 8000

# W1-05 (P2-17): ограничиваем доверие X-Forwarded-* переменной FORWARDED_ALLOW_IPS (без '*').
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers \"${BACKEND_WORKERS:-1}\" --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}\""]