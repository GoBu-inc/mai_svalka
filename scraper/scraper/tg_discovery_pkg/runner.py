"""Исполнитель глобального поиска публичных Telegram-каналов МАИ."""
from __future__ import annotations

import asyncio
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from ..logging_setup import get_logger
from .filters import TG_DISCOVERY_QUERIES, blacklist_hit, strict_tg_channel_filter
from .state import (
    COOLDOWN_KEY,
    CURSOR_KEY,
    FLOOD_COOLDOWN_EXTRA,
    _iso,
    _now,
    _parse_iso,
    _read_state,
    _skip_sets,
    _write_state,
)

logger = get_logger("tg_discovery")

#: Сколько последних сообщений канала смотреть для превью.
PREVIEW_MESSAGES = 8
#: Сколько каналов за тик проверять «глубоко» (описание + посты).
DEFAULT_PREVIEWS_LIMIT = 8
#: Максимум кандидатов за тик.
DEFAULT_MAX_CANDIDATES = 20
#: Пауза между сетевыми запросами (сек) — антибан.
PAUSE_RANGE = (3.0, 5.0)


def _facade_attr(name: str, default: Any) -> Any:
    """Lazy lookup через фасад `scraper.tg_discovery` для monkeypatch-тестов."""
    facade = sys.modules.get("scraper.tg_discovery")
    return getattr(facade, name, default) if facade is not None else default


_TME_LINK_RE = re.compile(
    r"(?:https?://)?(?:t(?:elegram)?\.me|telegram\.dog)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,63})\b",
    re.I,
)
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_]{3,63})\b")
_SKIP_TME = frozenset({"joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage", "s"})


def extract_snowball_handles(messages: Iterable[Any], *, normalize_handle: Callable[[str], str]) -> list[str]:
    """Извлекает публичные `@handle` из `t.me/...`, `@упоминаний` и пересылок в сообщениях."""
    found: list[str] = []
    seen: set[str] = set()

    def _push(raw: str) -> None:
        cleaned = normalize_handle(raw)
        if not cleaned or cleaned in _SKIP_TME or cleaned.endswith("bot") or cleaned in seen:
            return
        seen.add(cleaned)
        found.append(cleaned)

    for msg in messages or []:
        text = str(getattr(msg, "text", "") or getattr(msg, "message", "") or "")
        for rx in (_TME_LINK_RE, _MENTION_RE):
            for m in rx.finditer(text):
                _push(m.group(1))
        for attr in ("fwd_from_username", "forward_username", "fwd_from"):
            val = getattr(msg, attr, None)
            if isinstance(val, str):
                _push(val)
            elif val is not None:
                uname = getattr(val, "username", None) or getattr(val, "from_name", None)
                if isinstance(uname, str):
                    _push(uname)
    return found


def _message_preview(messages: Any) -> tuple[list[str], list[str]]:
    """Тексты и имена документов из последних сообщений канала."""
    from ..tg.discover import post_summary

    texts: list[str] = []
    documents: list[str] = []
    for raw in messages or []:
        summary = post_summary(raw)
        if summary.text and len(texts) < PREVIEW_MESSAGES:
            texts.append(summary.text[:600])
        if summary.document_name and len(documents) < PREVIEW_MESSAGES:
            documents.append(summary.document_name[:200])
    return texts, documents


def _preview_meta(
    *,
    title: str,
    handle: str,
    about: str,
    texts: list[str],
    documents: list[str],
    subscribers: int,
    evidence: str,
) -> dict[str, Any]:
    from .. import discovery

    haystack = " ".join([title, about, *texts, *documents])
    markers = discovery.marker_hits(haystack)
    files = sum(1 for name in documents if name)
    return discovery.preview_payload(
        files=files,
        samples=documents,
        markers=markers,
        description=str(about or "")[:300],
        subscribers=int(subscribers or 0),
        evidence=evidence,
        sample_has_files=bool(files),
        title=str(title or "")[:200],
        handle=f"@{handle}",
    )


class _FloodStop(Exception):
    """FloodWaitError: разведка останавливается, ставится cooldown."""

    def __init__(self, cooldown_until: datetime, seconds: int) -> None:
        super().__init__(f"FloodWait {seconds}s")
        self.cooldown_until = cooldown_until
        self.seconds = int(seconds)


def _flood_seconds(exc: BaseException) -> int | None:
    from ..tg.limiter import flood_wait_seconds

    return flood_wait_seconds(exc)


async def _guarded(
    factory: Callable[[], Awaitable[Any]],
    *,
    now: datetime,
    sleep: Callable[[float], Awaitable[None]],
    pause_range: tuple[float, float],
    pace_before: bool = True,
) -> Any:
    """Один сетевой шаг: пауза 3–5 с + превращение FloodWait в `_FloodStop`."""
    if pace_before and float(pause_range[1]) > 0:
        await sleep(random.uniform(float(pause_range[0]), float(pause_range[1])))
    try:
        return await factory()
    except Exception as exc:  # noqa: BLE001 — классифицируем FloodWait ниже
        seconds = _flood_seconds(exc)
        if seconds is not None:
            extra = int(_facade_attr("FLOOD_COOLDOWN_EXTRA", FLOOD_COOLDOWN_EXTRA))
            cooldown = now + timedelta(seconds=int(seconds) + extra)
            raise _FloodStop(cooldown, int(seconds)) from exc
        raise


class TgChannelDiscoverer:
    """Асинхронно-синхронный оркестратор глобального поиска TG-каналов МАИ."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def _inspect_chats(
        self,
        chats: Iterable[Any],
        *,
        query: str,
        gateway: Any,
        sleep: Callable[[float], Awaitable[None]],
        pause_range: tuple[float, float],
        previews_limit: int,
        max_candidates: int,
        known: set[str],
        blocked: set[str],
        dry_run: bool,
        now: datetime,
        report: dict[str, Any],
        seen_handles: set[str],
        channel_evidence: Callable[..., str],
        normalize_handle: Callable[[str], str],
        discovery: Any,
    ) -> None:
        skipped: dict[str, int] = report["skipped"]
        hit_fn = _facade_attr("blacklist_hit", blacklist_hit)
        filter_fn = _facade_attr("strict_tg_channel_filter", strict_tg_channel_filter)
        for entity in chats or []:
            if report["proposed_count"] >= max_candidates:
                break
            handle = normalize_handle(str(getattr(entity, "username", "") or ""))
            if not handle:
                skipped["no_username"] = skipped.get("no_username", 0) + 1
                continue
            if handle in seen_handles:
                continue
            seen_handles.add(handle)
            identifier = f"@{handle}"
            if identifier in known or identifier in blocked:
                skipped["known"] = skipped.get("known", 0) + 1
                continue
            if bool(getattr(entity, "bot", False)) or not getattr(entity, "title", None):
                skipped["not_channel"] = skipped.get("not_channel", 0) + 1
                continue
            title = str(getattr(entity, "title", "") or handle)
            noise = hit_fn(title)
            if noise:
                skipped["noise"] = skipped.get("noise", 0) + 1
                logger.info("TG discovery: @%s отсеян по названию (%s)", handle, noise)
                continue
            if report["previews"] >= previews_limit:
                skipped["preview_limit"] = skipped.get("preview_limit", 0) + 1
                continue
            report["previews"] += 1
            about = ""
            if bool(getattr(entity, "broadcast", False)):
                try:
                    about = await _guarded(
                        lambda e=entity: gateway.channel_about(e),
                        now=now,
                        sleep=sleep,
                        pause_range=pause_range,
                    )
                except _FloodStop:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.debug("TG discovery: описание @%s недоступно: %s", handle, exc)
            if hit_fn(about):
                skipped["noise"] = skipped.get("noise", 0) + 1
                continue
            messages: list[Any] = []
            try:
                messages = await _guarded(
                    lambda e=entity: gateway.paced_call(
                        lambda: gateway.client.get_messages(e, limit=PREVIEW_MESSAGES),
                        f"get_messages({handle})",
                    ),
                    now=now,
                    sleep=sleep,
                    pause_range=pause_range,
                )
            except _FloodStop:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("TG discovery: посты @%s недоступны: %s", handle, exc)
            texts, documents = _message_preview(messages)
            allowed, reason = filter_fn(
                title=title, username=handle, about=about, post_texts=texts, document_names=documents
            )
            if not allowed:
                bucket = str(reason).split(":", 1)[0] or "filtered"
                skipped[bucket] = skipped.get(bucket, 0) + 1
                logger.info("TG discovery: @%s отсеян фильтром (%s)", handle, reason)
                continue
            evidence = channel_evidence(title, handle, about, *texts[:5])
            preview = _preview_meta(
                title=title,
                handle=handle,
                about=about,
                texts=texts,
                documents=documents,
                subscribers=int(getattr(entity, "participants_count", 0) or 0),
                evidence=evidence,
            )
            proposed = discovery.propose_candidate(
                "telegram",
                identifier,
                title=title[:200],
                url=f"https://t.me/{handle}",
                discovered_from=f"tg-search:{query}",
                preview_meta=preview,
                dry_run=dry_run,
            )
            report["proposed"].append(proposed)
            report["proposed_count"] = sum(
                1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
            )
            logger.info(
                "TG discovery: @%s → %s (файлов=%s, evidence=%s, score=%s)",
                handle,
                proposed.get("status"),
                preview.get("files"),
                evidence,
                proposed.get("score"),
            )

    async def _discover_async(
        self,
        *,
        queries: list[str],
        gateway: Any,
        sleep: Callable[[float], Awaitable[None]],
        pause_range: tuple[float, float],
        previews_limit: int,
        max_candidates: int,
        known: set[str],
        blocked: set[str],
        dry_run: bool,
        now: datetime,
        report: dict[str, Any],
    ) -> None:
        from .. import discovery
        from ..tg.discover import channel_evidence, normalize_handle

        seen_handles: set[str] = set()
        snowball_pool: list[str] = []
        for query_index, query in enumerate(queries):
            if report["proposed_count"] >= max_candidates:
                break
            try:
                chats = await _guarded(
                    lambda q=query: gateway.search_public(q, limit=20),
                    now=now,
                    sleep=sleep,
                    pause_range=pause_range,
                    pace_before=query_index > 0,
                )
            except _FloodStop:
                raise
            except Exception as exc:  # noqa: BLE001
                report["errors"] += 1
                logger.warning("TG discovery: запрос %r не выполнен: %s", query, exc)
                continue
            report["queries"] += 1
            report["found"] += len(chats or [])
            await self._inspect_chats(
                chats or [],
                query=query,
                gateway=gateway,
                sleep=sleep,
                pause_range=pause_range,
                previews_limit=previews_limit,
                max_candidates=max_candidates,
                known=known,
                blocked=blocked,
                dry_run=dry_run,
                now=now,
                report=report,
                seen_handles=seen_handles,
                channel_evidence=channel_evidence,
                normalize_handle=normalize_handle,
                discovery=discovery,
            )

        # Снежный ком: обходим пересылки и `t.me/...` ссылки внутри уже одобренных каналов.
        if (
            report["proposed_count"] < max_candidates
            and report["previews"] < previews_limit
            and hasattr(gateway, "resolve_chat")
            and hasattr(getattr(gateway, "client", None), "get_messages")
        ):
            approved_seeds = [h for h in sorted(known) if h.startswith("@")][:5]
            for seed_ident in approved_seeds:
                if report["proposed_count"] >= max_candidates or report["previews"] >= previews_limit:
                    break
                try:
                    seed_entity = await _guarded(
                        lambda target=seed_ident: gateway.resolve_chat(target),
                        now=now, sleep=sleep, pause_range=pause_range,
                    )
                    seed_msgs = await _guarded(
                        lambda e=seed_entity: gateway.paced_call(
                            lambda: gateway.client.get_messages(e, limit=15),
                            f"snowball({seed_ident})",
                        ),
                        now=now, sleep=sleep, pause_range=pause_range,
                    )
                except _FloodStop:
                    raise
                except Exception:  # noqa: BLE001
                    continue
                for candidate_handle in extract_snowball_handles(seed_msgs, normalize_handle=normalize_handle):
                    if candidate_handle not in seen_handles and candidate_handle not in snowball_pool:
                        snowball_pool.append(candidate_handle)

            if snowball_pool:
                resolved_entities: list[Any] = []
                for cand_handle in snowball_pool[: max(1, previews_limit - report["previews"] + 2)]:
                    ident = f"@{cand_handle}"
                    if ident in known or ident in blocked or cand_handle in seen_handles:
                        continue
                    try:
                        ent = await _guarded(
                            lambda target=ident: gateway.resolve_chat(target),
                            now=now, sleep=sleep, pause_range=pause_range,
                        )
                        if ent is not None:
                            resolved_entities.append(ent)
                    except _FloodStop:
                        raise
                    except Exception:  # noqa: BLE001
                        continue
                if resolved_entities:
                    report["found"] += len(resolved_entities)
                    await self._inspect_chats(
                        resolved_entities,
                        query="snowball",
                        gateway=gateway,
                        sleep=sleep,
                        pause_range=pause_range,
                        previews_limit=previews_limit,
                        max_candidates=max_candidates,
                        known=known,
                        blocked=blocked,
                        dry_run=dry_run,
                        now=now,
                        report=report,
                        seen_handles=seen_handles,
                        channel_evidence=channel_evidence,
                        normalize_handle=normalize_handle,
                        discovery=discovery,
                    )

    def run(
        self,
        *,
        dry_run: bool = False,
        max_queries: int | None = None,
        queries: Iterable[str] | None = None,
        gateway: Any = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        pause_range: tuple[float, float] = PAUSE_RANGE,
        previews_limit: int = DEFAULT_PREVIEWS_LIMIT,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        state_path: str | Path | None = None,
        now: datetime | None = None,
        respect_lock: bool = True,
        check_cooldown: bool = True,
    ) -> dict[str, Any]:
        moment = _now(now)
        report: dict[str, Any] = {
            "status": "ok",
            "dry_run": bool(dry_run),
            "queries": 0,
            "found": 0,
            "previews": 0,
            "proposed": [],
            "proposed_count": 0,
            "skipped": {},
            "errors": 0,
            "reason": "",
            "error": "",
            "cooldown_until": None,
            "chosen_queries": [],
        }
        problems_fn = getattr(self.settings, "tg_auth_problems", None)
        if callable(problems_fn):
            try:
                problems = list(problems_fn() or [])
            except Exception:  # noqa: BLE001
                problems = []
            if problems:
                report["status"] = "skipped"
                report["reason"] = "tg_not_configured"
                report["error"] = "; ".join(str(item) for item in problems)
                return report

        read_state_fn = _facade_attr("_read_state", _read_state)
        write_state_fn = _facade_attr("_write_state", _write_state)
        skip_sets_fn = _facade_attr("_skip_sets", _skip_sets)
        persisted = read_state_fn(self.settings, state_path)
        if check_cooldown:
            cooldown = _parse_iso(persisted.get(COOLDOWN_KEY))
            if cooldown is not None and cooldown > moment:
                report["status"] = "skipped"
                report["reason"] = "cooldown"
                report["cooldown_until"] = _iso(cooldown)
                logger.info("TG discovery пропущен: cooldown до %s", report["cooldown_until"])
                return report
        if respect_lock:
            try:
                from .. import locks
                from ..tg.telethon import session_lock_path

                lock_path = session_lock_path(self.settings)
                if locks.lock_is_held(lock_path, kind="telegram"):
                    report["status"] = "skipped"
                    report["reason"] = "telegram_lock_busy"
                    logger.info("TG discovery пропущен: сессия занята (%s)", lock_path)
                    return report
            except Exception as exc:  # noqa: BLE001
                logger.debug("TG discovery: не удалось проверить telegram lock: %s", exc)

        pool = [
            str(item).strip()
            for item in (list(queries) if queries is not None else list(TG_DISCOVERY_QUERIES))
            if str(item).strip()
        ]
        if not pool:
            report["status"] = "skipped"
            report["reason"] = "no_queries"
            return report
        limit = int(max_queries or getattr(self.settings, "tg_discovery_max_queries", 5) or 5)
        limit = max(1, min(8, limit, len(pool)))
        try:
            cursor = int(persisted.get(CURSOR_KEY) or 0)
        except (TypeError, ValueError):
            cursor = 0
        start = cursor % len(pool)
        chosen = [pool[(start + index) % len(pool)] for index in range(limit)]
        report["chosen_queries"] = chosen
        known, blocked = skip_sets_fn()
        sleep_fn = sleep or asyncio.sleep
        gateway_obj = gateway
        if gateway_obj is None:
            from ..tg.limiter import TgRateLimiter
            from ..tg.telethon import TelegramGateway

            gateway_obj = TelegramGateway(self.settings, limiter=TgRateLimiter(0.0, 0.0))

        async def runner() -> None:
            try:
                async with gateway_obj:
                    await self._discover_async(
                        queries=chosen,
                        gateway=gateway_obj,
                        sleep=sleep_fn,
                        pause_range=pause_range,
                        previews_limit=max(1, int(previews_limit)),
                        max_candidates=max(1, int(max_candidates)),
                        known=known,
                        blocked=blocked,
                        dry_run=dry_run,
                        now=moment,
                        report=report,
                    )
            except _FloodStop as stop:
                report["status"] = "floodwait"
                report["cooldown_until"] = _iso(stop.cooldown_until)
                report["reason"] = f"floodwait_{stop.seconds}s"
                write_state_fn(self.settings, {COOLDOWN_KEY: report["cooldown_until"]}, state_path)
                logger.warning("TG discovery остановлен FloodWait (%ss)", stop.seconds)
            except Exception as exc:  # noqa: BLE001
                name = type(exc).__name__
                text = str(exc)
                if name == "TelegramConfigError" and "занят" in text.lower():
                    report["status"] = "skipped"
                    report["reason"] = "telegram_lock_busy"
                elif name == "TelegramAuthError":
                    report["status"] = "skipped"
                    report["reason"] = "tg_auth"
                    report["error"] = text[:300]
                else:
                    report["status"] = "error"
                    report["error"] = f"{name}: {text}"[:300]
                    logger.exception("TG discovery упал")

        try:
            asyncio.run(runner())
        except Exception as exc:  # noqa: BLE001
            report["status"] = "error"
            report["error"] = f"{type(exc).__name__}: {exc}"[:300]
            logger.exception("TG discovery: asyncio.run упал")
        if report["queries"] > 0:
            write_state_fn(self.settings, {CURSOR_KEY: (start + len(chosen)) % len(pool)}, state_path)
        report["proposed_count"] = sum(
            1 for p in report["proposed"] if isinstance(p, dict) and p.get("status") == "created"
        )
        logger.info(
            "TG discovery: status=%s, запросов=%s, найдено=%s, превью=%s, кандидатов=%s%s",
            report["status"],
            report["queries"],
            report["found"],
            report["previews"],
            report["proposed_count"],
            f", reason={report['reason']}" if report["reason"] else "",
        )
        return report


def run_tg_discovery(
    settings: Any,
    *,
    dry_run: bool = False,
    max_queries: int | None = None,
    queries: Iterable[str] | None = None,
    gateway: Any = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    pause_range: tuple[float, float] = PAUSE_RANGE,
    previews_limit: int = DEFAULT_PREVIEWS_LIMIT,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    state_path: str | Path | None = None,
    now: datetime | None = None,
    respect_lock: bool = True,
    check_cooldown: bool = True,
) -> dict[str, Any]:
    """Глобальный поиск публичных TG-каналов МАИ → `discovered_sources`."""
    return TgChannelDiscoverer(settings).run(
        dry_run=dry_run,
        max_queries=max_queries,
        queries=queries,
        gateway=gateway,
        sleep=sleep,
        pause_range=pause_range,
        previews_limit=previews_limit,
        max_candidates=max_candidates,
        state_path=state_path,
        now=now,
        respect_lock=respect_lock,
        check_cooldown=check_cooldown,
    )
