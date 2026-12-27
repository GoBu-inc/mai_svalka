"""Пакет глобального поиска публичных Telegram-каналов МАИ."""
from __future__ import annotations

from .filters import (
    TG_DISCOVERY_QUERIES,
    TgChannelFilter,
    blacklist_hit,
    has_edu_marker,
    has_mai_marker,
    strict_tg_channel_filter,
)
from .runner import (
    DEFAULT_MAX_CANDIDATES,
    DEFAULT_PREVIEWS_LIMIT,
    PAUSE_RANGE,
    PREVIEW_MESSAGES,
    TgChannelDiscoverer,
    run_tg_discovery,
)
from .state import COOLDOWN_KEY, CURSOR_KEY, FLOOD_COOLDOWN_EXTRA, TgDiscoveryState

__all__ = [
    "COOLDOWN_KEY",
    "CURSOR_KEY",
    "DEFAULT_MAX_CANDIDATES",
    "DEFAULT_PREVIEWS_LIMIT",
    "FLOOD_COOLDOWN_EXTRA",
    "PAUSE_RANGE",
    "PREVIEW_MESSAGES",
    "TG_DISCOVERY_QUERIES",
    "TgChannelDiscoverer",
    "TgChannelFilter",
    "TgDiscoveryState",
    "blacklist_hit",
    "has_edu_marker",
    "has_mai_marker",
    "run_tg_discovery",
    "strict_tg_channel_filter",
]
