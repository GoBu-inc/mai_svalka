FROM python:3.12-slim

WORKDIR /app

# Фаза 18: часовой пояс Europe/Moscow для расписаний (TZ=Europe/Moscow в compose).
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# Лёгкий образ: НИКАКИХ torch / sentence-transformers / локальных ML-моделей.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "-m", "scraper", "scheduler"]
