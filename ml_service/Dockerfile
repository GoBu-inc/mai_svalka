# Выделенный образ ML-инференса (`USER-bge-m3` + `DiTy/cross-encoder-russian-msmarco`).
FROM python:3.12-slim AS base
WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false

RUN pip install --no-cache-dir "torch==2.15.0" --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir \
       "sentence-transformers==6.3.0" \
       "fastapi>=0.110,<1" \
       "uvicorn[standard]>=0.27,<1" \
       "pydantic>=2.6,<3"

COPY . /app/ml_service

FROM base AS dev
EXPOSE 8090
CMD ["uvicorn", "ml_service.main:app", "--host", "0.0.0.0", "--port", "8090"]

FROM base AS prod
ENV HOME=/home/app \
    HF_HOME=/home/app/.cache/huggingface

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /home/app/.cache/huggingface \
    && chown -R app:app /home/app /app

USER app
EXPOSE 8090
CMD ["uvicorn", "ml_service.main:app", "--host", "0.0.0.0", "--port", "8090", "--workers", "1"]
