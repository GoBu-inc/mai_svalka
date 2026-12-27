"""Разведка Telegram-каналов МАИ: поиск кандидатов и оценка без скачивания файлов.

Три механики (Фаза 9A):

1. **Глобальный поиск** `contacts.Search` по запросам МАИ (`МАИ`, `М8О`, `билеты МАИ`…);
2. **Похожие каналы** `channels.GetChannelRecommendations` от seed-каналов и от
   найденных релевантных каналов;
3. **Снежный ком** — упоминания `@username` и ссылок `t.me/...` из описания и
   последних постов найденных каналов (1–2 уровня глубины).

Нормализация, скоринг и хранилище кандидатов вынесены в `tg/discover_scoring.py`.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..logging_setup import get_logger
from ..settings import Settings
from .discover_scoring import (
    DEFAULT_BLOCKED_KEYWORDS,
    DEFAULT_CANDIDATES_PATH,
    DEFAULT_CHATS_PATH,
    DEFAULT_CONFIG_PATH,
    DEFAULT_DEPTH,
    FLOODWAIT_GRACEFUL_LIMIT,
    MAX_POSTS_PER_CHANNEL,
    MIN_SUBSCRIBERS_FOR_APPROVE,
    SCRAPER_ROOT,
    SEARCH_QUERIES,
    SKIP_HANDLES,
    VERDICT_PRIORITY,
    ChannelCandidate,
    PostSummary,
    channel_evidence,
    channel_row,
    dedupe,
    empty_store,
    evaluate_channel,
    extract_mentions,
    is_noise_channel,
    load_candidates,
    load_channels_config,
    load_chat_list,
    merge_candidate,
    normalize_handle,
    post_summary,
    render_table,
    save_candidates,
    score_candidate,
    score_posts,
    summarize_store,
    verdict_for,
)
from .limiter import flood_wait_seconds

logger = get_logger("tg.discover")


class DiscoveryStopped(RuntimeError):
    """`FloodWait` больше лимита: прогресс сохранён, разведка остановлена штатно."""


async def floodwait_step(
    exc: BaseException,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    limit: int = FLOODWAIT_GRACEFUL_LIMIT,
) -> str:
    """Реакция на `FloodWaitError`: `waited` | `stop` | `none` (не FloodWait)."""
    seconds = flood_wait_seconds(exc)
    if seconds is None:
        return "none"
    if seconds > int(limit):
        return "stop"
    await sleep(seconds + 3)
    return "waited"


async def _client_call(
    step: Callable[[], Awaitable[Any]],
    *,
    label: str,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    """Один сетевой шаг разведки с политикой FloodWait Фазы 9A."""
    while True:
        try:
            return await step()
        except DiscoveryStopped:
            raise
        except BaseException as exc:  # noqa: BLE001 — классифицируем ниже
            state = await floodwait_step(exc, sleep=sleep)
            if state == "waited":
                logger.warning(
                    "%s: FloodWait ≤ %s с — ждём и повторяем", label, FLOODWAIT_GRACEFUL_LIMIT
                )
                continue
            if state == "stop":
                raise DiscoveryStopped(
                    f"{label}: FloodWait больше {FLOODWAIT_GRACEFUL_LIMIT} с — прогресс сохранён"
                ) from exc
            raise


async def run_discover(
    settings: Settings,
    *,
    dry_run: bool = False,
    limit_queries: int = 0,
    depth: int = DEFAULT_DEPTH,
    max_channels: int = 0,
    channels: list[str] | None = None,
    config_path: str | Path | None = None,
    candidates_path: str | Path | None = None,
    fresh: bool = False,
    posts_limit: int = MAX_POSTS_PER_CHANNEL,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """Read-only разведка: поиск → рекомендации → упоминания → таблица кандидатов."""
    config = load_channels_config(config_path)
    report: dict[str, Any] = {
        "ready": False,
        "dry_run": bool(dry_run),
        "stopped": False,
        "authorized": False,
        "problems": settings.tg_auth_problems(),
        "queries": [],
        "channels_checked": 0,
        "candidates": {},
        "summary": {},
        "table": "",
        "saved_to": "",
        "error": "",
    }
    if report["problems"]:
        return report

    store = empty_store() if fresh else load_candidates(candidates_path)
    blocked = set(config["blocked"])
    keywords = list(config["blocked_keywords"])
    queries = list(config["queries"])
    if limit_queries and int(limit_queries) > 0:
        queries = queries[: int(limit_queries)]
    report["queries"] = queries

    explicit = [normalize_handle(item) for item in channels or []]
    start = dedupe([*explicit, *config["seeds"], *config["approved"]])
    queue: list[tuple[str, int, str]] = [(handle, 0, "start") for handle in start]
    visited: set[str] = set()
    checked = 0
    max_depth = max(0, min(int(depth), 2))

    from .telethon import TelegramGateway  # ленивый импорт: нужен только при живой сессии
    from .types import message_view

    try:
        async with TelegramGateway(settings) as gateway:
            me = await _client_call(
                lambda: gateway.paced_call(lambda: gateway.client.get_me(), "get_me"),
                label="get_me",
                sleep=sleep,
            )
            report["authorized"] = me is not None

            for query in queries:
                chats = await _client_call(
                    lambda q=query: gateway.search_public(q, limit=20),
                    label=f"contacts.Search({query})",
                    sleep=sleep,
                )
                for entity in chats:
                    handle = normalize_handle(getattr(entity, "username", ""))
                    if handle and handle not in visited:
                        queue.append((handle, 0, f"search:{query}"))

            while queue and (int(max_channels) <= 0 or checked < int(max_channels)):
                handle, level, source = queue.pop(0)
                if not handle or handle in visited:
                    continue
                visited.add(handle)
                checked += 1
                try:
                    entity = await _client_call(
                        lambda h=handle: gateway.paced_call(
                            lambda: gateway.client.get_entity(h), f"get_entity({h})"
                        ),
                        label=f"get_entity({handle})",
                        sleep=sleep,
                    )
                except DiscoveryStopped:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.info("Канал @%s недоступен: %s", handle, exc)
                    merge_candidate(
                        store,
                        ChannelCandidate(
                            handle=handle,
                            verdict="reject",
                            reason=f"недоступен: {type(exc).__name__}",
                            depth=level,
                            sources=[source],
                        ),
                    )
                    continue

                title = str(getattr(entity, "title", "") or handle)
                username = normalize_handle(getattr(entity, "username", "")) or handle
                subscribers = int(getattr(entity, "participants_count", 0) or 0)
                about = ""
                if getattr(entity, "broadcast", False):
                    about = (
                        await _client_call(
                            lambda e=entity: gateway.channel_about(e),
                            label=f"GetFullChannel({handle})",
                            sleep=sleep,
                        )
                        or ""
                    )
                noise = is_noise_channel(
                    title, username, about, blocked=blocked, keywords=keywords
                )
                posts: list[PostSummary] = []
                if not noise:
                    raw_messages = await _client_call(
                        lambda e=entity: gateway.paced_call(
                            lambda: gateway.client.get_messages(e, limit=int(posts_limit)),
                            f"get_messages({handle})",
                        ),
                        label=f"get_messages({handle})",
                        sleep=sleep,
                    )
                    posts = [
                        post_summary(
                            message_view(item, chat_title=title, chat_username=username)
                        )
                        for item in (raw_messages or [])
                    ]

                evidence = channel_evidence(
                    title, username, about, *[post.text for post in posts[:10]]
                )
                candidate = evaluate_channel(
                    handle=username,
                    title=title,
                    subscribers=subscribers,
                    posts=posts,
                    title_about_evidence=evidence,
                    noise=noise,
                    depth=level,
                    source=source,
                )
                merge_candidate(store, candidate)
                logger.info(
                    "Кандидат @%s: файлов %s, учебный текст %.2f, МАИ %s → %s",
                    username,
                    candidate.files,
                    candidate.edu_ratio,
                    evidence,
                    candidate.verdict,
                )

                if level < max_depth:
                    for mention in extract_mentions(
                        about, *[post.text for post in posts]
                    ):
                        if mention not in visited:
                            queue.append((mention, level + 1, f"mention:@{handle}"))
                    if evidence != "none":
                        related = await _client_call(
                            lambda e=entity: gateway.recommendations(e),
                            label=f"recommendations({handle})",
                            sleep=sleep,
                        )
                        for item in related or []:
                            related_handle = normalize_handle(getattr(item, "username", ""))
                            if related_handle and related_handle not in visited:
                                queue.append(
                                    (related_handle, level + 1, f"similar:@{handle}")
                                )

                if not dry_run and checked % 10 == 0:
                    store["updated_at"] = time.time()
                    save_candidates(store, candidates_path)
    except DiscoveryStopped as exc:
        report["stopped"] = True
        report["error"] = str(exc)
        logger.warning("Разведка остановлена: %s", exc)
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Разведка упала")

    store["updated_at"] = time.time()
    report["channels_checked"] = checked
    if not dry_run:
        report["saved_to"] = str(save_candidates(store, candidates_path))
    report["candidates"] = dict(store.get("candidates") or {})
    report["summary"] = summarize_store(store)
    report["table"] = render_table(store)
    report["ready"] = True
    return report


__all__ = [
    "DEFAULT_BLOCKED_KEYWORDS",
    "DEFAULT_CANDIDATES_PATH",
    "DEFAULT_CHATS_PATH",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_DEPTH",
    "DiscoveryStopped",
    "FLOODWAIT_GRACEFUL_LIMIT",
    "MAX_POSTS_PER_CHANNEL",
    "MIN_SUBSCRIBERS_FOR_APPROVE",
    "SCRAPER_ROOT",
    "SEARCH_QUERIES",
    "SKIP_HANDLES",
    "VERDICT_PRIORITY",
    "ChannelCandidate",
    "PostSummary",
    "channel_evidence",
    "channel_row",
    "dedupe",
    "empty_store",
    "evaluate_channel",
    "extract_mentions",
    "floodwait_step",
    "is_noise_channel",
    "load_candidates",
    "load_channels_config",
    "load_chat_list",
    "merge_candidate",
    "normalize_handle",
    "post_summary",
    "render_table",
    "run_discover",
    "save_candidates",
    "score_candidate",
    "score_posts",
    "summarize_store",
    "verdict_for",
]
