"""Двухуровневый инкрементальный автохил — фасад (Фаза 18, сплит F.3).

Декомпозирован на `autoheal_fast.py`, `autoheal_deep.py` и `autoheal_reports.py`
с сохранением 100 % обратных реэкспортов и перехвата `monkeypatch` через `autoheal.*`.
"""
from __future__ import annotations

import atexit
import threading

import httpx

from . import repository
from .logging_setup import get_logger
from .maintenance import (
    TreeResolver,
    _row_text,
    run_reports,
    run_storage,
    run_tree,
)

logger = get_logger("autoheal")

_DEFAULT_HTTPX_CLIENT = httpx.Client
_HTTP_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: httpx.Client | None = None


def _shared_http_client() -> httpx.Client:
    """Потокобезопасный пул `httpx.Client` для internal-вызовов автохила."""
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                timeout=30.0,
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
            )
        return _HTTP_CLIENT


def _close_shared_http_client() -> None:
    global _HTTP_CLIENT
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is not None and not _HTTP_CLIENT.is_closed:
            try:
                _HTTP_CLIENT.close()
            except Exception:  # noqa: BLE001
                pass
            _HTTP_CLIENT = None


atexit.register(_close_shared_http_client)

from .autoheal_deep import (  # noqa: E402
    DEEP_DUPLICATES_LIMIT,
    run_applicability_refresh_missing,
    run_autoheal_deep,
    run_legacy_backup_gc,
    run_recheck_all,
)
from .autoheal_fast import (  # noqa: E402
    FAST_DEFAULT_LIMIT,
    _llm_repair_material,
    is_clean_state,
    run_autoheal_fast,
    run_title_recheck,
    should_call_llm_for_material,
)
from .autoheal_reports import (  # noqa: E402
    DEEP_VISION_AUDIT_LIMIT,
    FAST_VISION_AUDIT_LIMIT,
    LEGACY_BACKUP_GC_TIMEOUT,
    PROCESSING_WATCHDOG_LIMIT,
    UGC_AUDIT_LIMIT,
    VISION_AUDIT_TIMEOUT,
    _backend_base_url,
    _is_transient_error,
    _post_reprocess,
    run_processing_watchdog,
    run_ugc_pending_audit,
    run_vision_audit,
)

__all__ = [
    "DEEP_DUPLICATES_LIMIT",
    "DEEP_VISION_AUDIT_LIMIT",
    "FAST_DEFAULT_LIMIT",
    "FAST_VISION_AUDIT_LIMIT",
    "LEGACY_BACKUP_GC_TIMEOUT",
    "PROCESSING_WATCHDOG_LIMIT",
    "TreeResolver",
    "UGC_AUDIT_LIMIT",
    "VISION_AUDIT_TIMEOUT",
    "_backend_base_url",
    "_is_transient_error",
    "_llm_repair_material",
    "_post_reprocess",
    "_row_text",
    "httpx",
    "is_clean_state",
    "repository",
    "run_applicability_refresh_missing",
    "run_autoheal_deep",
    "run_autoheal_fast",
    "run_legacy_backup_gc",
    "run_processing_watchdog",
    "run_recheck_all",
    "run_reports",
    "run_storage",
    "run_title_recheck",
    "run_tree",
    "run_ugc_pending_audit",
    "run_vision_audit",
    "should_call_llm_for_material",
]
