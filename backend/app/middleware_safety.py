"""Чистый ASGI-middleware отсечения NUL-байтов и непарных UTF-16 суррогатов (API-005)."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MAX_JSON_INSPECT_BYTES = 2 * 1024 * 1024
_SURROGATE_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\u([0-9a-fA-F]{4})")


def _has_raw_nul_or_surrogate(text: str) -> bool:
    return any(ord(ch) == 0 or 0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _has_unsafe_json_escapes(text: str) -> bool:
    matches = list(_SURROGATE_ESCAPE_RE.finditer(text))
    idx = 0
    while idx < len(matches):
        code = int(matches[idx].group(1), 16)
        if code == 0 or 0xDC00 <= code <= 0xDFFF:
            return True
        if 0xD800 <= code <= 0xDBFF:
            if idx + 1 >= len(matches):
                return True
            nxt = matches[idx + 1]
            if nxt.start() != matches[idx].end() or not (0xDC00 <= int(nxt.group(1), 16) <= 0xDFFF):
                return True
            idx += 2
            continue
        idx += 1
    return False


def _parsed_json_has_unsafe(value: Any) -> bool:
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str) and _has_raw_nul_or_surrogate(item):
            return True
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            if any(isinstance(k, str) and _has_raw_nul_or_surrogate(k) for k in item):
                return True
            stack.extend(item.values())
    return False


def _is_unsafe_path_or_query(scope: Scope) -> bool:
    raw_path = scope.get("raw_path") or b""
    qs = scope.get("query_string") or b""
    if b"\x00" in raw_path or b"%00" in raw_path.lower() or b"\x00" in qs or b"%00" in qs.lower():
        return True
    path = str(scope.get("path") or "")
    try:
        if _has_raw_nul_or_surrogate(path) or _has_raw_nul_or_surrogate(unquote(path, errors="surrogatepass")):
            return True
        if qs:
            qs_text = qs.decode("utf-8", errors="surrogatepass")
            if _has_raw_nul_or_surrogate(qs_text) or _has_raw_nul_or_surrogate(
                unquote(qs_text, encoding="utf-8", errors="surrogatepass")
            ):
                return True
    except Exception:  # noqa: BLE001
        return True
    return False


def _is_unsafe_json_bytes(raw: bytes) -> bool:
    if not raw:
        return False
    if b"\x00" in raw:
        return True
    try:
        text = raw.decode("utf-8", errors="surrogatepass")
    except Exception:  # noqa: BLE001
        return True
    if _has_raw_nul_or_surrogate(text):
        return True
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return _has_unsafe_json_escapes(text)
    return _parsed_json_has_unsafe(parsed)


def _content_type_is_json(scope: Scope) -> bool:
    for name, value in scope.get("headers") or ():
        if name.lower() == b"content-type":
            ctype = value.decode("latin-1").split(";", 1)[0].strip().lower()
            return ctype == "application/json" or ctype.endswith("+json")
    return False


class NulAndSurrogateRejectMiddleware:
    """Отклоняет HTTP 400 запросы с NUL-байтами или lone UTF-16 суррогатами."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if _is_unsafe_path_or_query(scope):
            await JSONResponse({"detail": "invalid_characters"}, status_code=400)(scope, receive, send)
            return
        if not _content_type_is_json(scope):
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        total, more_body = 0, True
        while more_body:
            message: Message = await receive()
            if message.get("type") != "http.request":
                chunks.append(b"")
                more_body = False
                break
            chunk = message.get("body") or b""
            if chunk:
                chunks.append(chunk)
                total += len(chunk)
            more_body = bool(message.get("more_body", False))
            if total > _MAX_JSON_INSPECT_BYTES:
                break

        buffered = b"".join(chunks)
        if _is_unsafe_json_bytes(buffered):
            await JSONResponse({"detail": "invalid_characters"}, status_code=400)(scope, receive, send)
            return

        sent_buffered = False

        async def _replay_receive() -> Message:
            nonlocal sent_buffered
            if not sent_buffered:
                sent_buffered = True
                return {"type": "http.request", "body": buffered, "more_body": more_body}
            return await receive()

        await self.app(scope, _replay_receive, send)


__all__ = ["NulAndSurrogateRejectMiddleware"]
