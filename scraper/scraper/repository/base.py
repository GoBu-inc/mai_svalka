"""Общие хелперы и импорты слоя БД скрапера (W5-02 / P2-02)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..db import session
from ..logging_setup import get_logger

logger = get_logger("repository")
TG_SOURCE_TYPE = "telegram"
_UNSET: Any = object()


def _now() -> datetime:
    return datetime.now(timezone.utc)
