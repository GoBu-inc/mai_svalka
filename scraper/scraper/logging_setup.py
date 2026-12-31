"""Единая настройка логов с поддержкой `LOG_FORMAT=json|text` (stdout, без файлов, W5-04)."""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone

from .settings import get_settings

_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"


class JsonLogFormatter(logging.Formatter):
    """Структурированный JSON-форматтер с едиными полями `ts`, `level`, `logger`, `msg`."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _resolve_log_format() -> str:
    raw = str(os.getenv("LOG_FORMAT") or "").strip().lower()
    return raw if raw in {"json", "text"} else "text"


def setup_logging(*, log_format: str | None = None) -> None:
    level = getattr(logging, get_settings().log_level, logging.INFO)
    fmt = (log_format or _resolve_log_format()).strip().lower()
    formatter: logging.Formatter = (
        JsonLogFormatter() if fmt == "json" else logging.Formatter(_FORMAT)
    )
    root = logging.getLogger()
    if root.handlers:
        root.setLevel(level)
        for handler in root.handlers:
            handler.setFormatter(formatter)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("pypdf._cmap").setLevel(logging.ERROR)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"scraper.{name}")
