"""Состояние, cooldown и skip-списки для глобального поиска TG-каналов."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..logging_setup import get_logger

logger = get_logger("tg_discovery")

#: Запас к cooldown после FloodWait (сек).
FLOOD_COOLDOWN_EXTRA = 60
#: Ключи state-файла планировщика.
COOLDOWN_KEY = "tg_discovery_cooldown_until"
CURSOR_KEY = "tg_discovery_cursor"


def _now(now: datetime | None = None) -> datetime:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _iso(moment: datetime) -> str:
    return _now(moment).isoformat()


def _parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif value:
        try:
            moment = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    else:
        return None
    return _now(moment)


def _state_path(settings: Any, state_path: str | Path | None = None) -> str:
    if state_path:
        return str(state_path)
    return str(getattr(settings, "scheduler_state", "") or "")


def _read_state(settings: Any, state_path: str | Path | None = None) -> dict[str, Any]:
    from ..maintenance import read_state

    return read_state(_state_path(settings, state_path))


def _write_state(
    settings: Any, updates: dict[str, Any], state_path: str | Path | None = None
) -> None:
    from ..maintenance import read_state, write_state

    path = _state_path(settings, state_path)
    if not path:
        return
    state = read_state(path)
    state.update(updates)
    write_state(path, state)


def _skip_sets() -> tuple[set[str], set[str]]:
    """Известные/уже одобренные и отклонённые (`rejected` = чёрный список) каналы."""
    from .. import repository

    known: set[str] = set()
    blocked: set[str] = set()
    for getter, bucket in (
        (repository.known_source_identifiers, known),
        (lambda: repository.discovered_identifiers_by_status("approved"), known),
        (lambda: repository.discovered_identifiers_by_status("rejected"), blocked),
    ):
        try:
            bucket.update(str(item).strip().lower() for item in getter() if str(item).strip())
        except Exception as exc:  # noqa: BLE001 — БД недоступна: работаем без skip-сетов
            logger.debug("skip-сет недоступен: %s", exc)
    return known, blocked


class TgDiscoveryState:
    """Обёртка чтения/записи состояния TG discovery в `scheduler_state.json`."""

    def __init__(self, settings: Any, state_path: str | Path | None = None) -> None:
        self.settings = settings
        self.state_path = state_path

    def read(self) -> dict[str, Any]:
        return _read_state(self.settings, self.state_path)

    def write(self, updates: dict[str, Any]) -> None:
        _write_state(self.settings, updates, self.state_path)
