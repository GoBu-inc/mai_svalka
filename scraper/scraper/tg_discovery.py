"""Пакет H: глобальный поиск публичных Telegram-каналов МАИ (read-only).

Отличия от `tg.discover.run_discover` (ручная разведка в таблицу
`tg_candidates.json`): результат сразу идёт в единую очередь находок
`discovered_sources` (`propose_candidate("telegram", ...)`), откуда его забирает
автопилот Пакета F1.

Защиты:
* работает строго под `telegram.lock`: если сессию уже держит `auto_tg_sync` /
  ручной сбор — тик аккуратно пропускается (`status=skipped`), повторим позже;
* ротация пула запросов (4–6 за суточный тик, курсор в `scheduler_state.json`);
* пауза 3–5 секунд между сетевыми запросами (антибан);
* `FloodWaitError` → немедленная остановка + `tg_discovery_cooldown_until`
  (now + seconds + 60) в state-файле; до конца cooldown поиск не повторяется;
* строгий фильтр каналов ДО записи в `discovered_sources`: только публичные
  каналы/супергруппы с `username`, не боты, не из чёрного списка, без
  «мусорных» тематик в названии/описании/постах, с маркерами МАИ + реальными
  учебными признаками (файлы/лекции/лабы/билеты/конспекты/семинары/методички).
"""
from __future__ import annotations

import asyncio
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from .logging_setup import get_logger

logger = get_logger("tg_discovery")

#: Пул поисковых запросов (ротация: за суточный тик уходит 4–6 штук).
TG_DISCOVERY_QUERIES: tuple[str, ...] = (
    "МАИ конспекты",
    "МАИ лабы",
    "МАИ экзамены",
    "МАИ учебные",
    "МАИ лекции",
    "МАИ билеты",
    "М3О МАИ",
    "М8О МАИ",
    "М4О МАИ",
    "М6О МАИ",
    "институт МАИ материалы",
)
#: Сколько последних сообщений канала смотреть для превью.
PREVIEW_MESSAGES = 8
#: Сколько каналов за тик проверять «глубоко» (описание + посты).
DEFAULT_PREVIEWS_LIMIT = 8
#: Максимум кандидатов за тик.
DEFAULT_MAX_CANDIDATES = 20
#: Пауза между сетевыми запросами (сек) — антибан.
PAUSE_RANGE = (3.0, 5.0)
#: Запас к cooldown после FloodWait (сек).
FLOOD_COOLDOWN_EXTRA = 60
#: Ключи state-файла планировщика.
COOLDOWN_KEY = "tg_discovery_cooldown_until"
CURSOR_KEY = "tg_discovery_cursor"

#: Жёсткий чёрный список тематик (подстроки в нижнем регистре).
_TG_BLACKLIST_PHRASES: tuple[str, ...] = (
    "знакомств",
    "подслушано",
    "курсовые на заказ",
    "помощь студентам за деньги",
    "дипломы на заказ",
    "18+",
    "маинчик",
)
#: Короткие/подвижные слова — как префикс.
_TG_BLACKLIST_PREFIXES: tuple[str, ...] = (
    "анонк",
    "мем",
    "спорт",
    "молодежк",
    "профком",
    "новост",
    "барахолк",
    "ваканс",
    "крипт",
    "ставк",
    "казино",
)
_TG_BLACKLIST_WORD_RE = re.compile(
    r"(?<![а-яa-z])(работ[аеуы]?|ваканси[яи]|знакомств\w*)(?![а-яa-z])",
    re.IGNORECASE,
)
#: Учебный контекст: «работа» рядом с этими словами — не «работа/вакансии».
_EDU_WORK_CONTEXT_RE = re.compile(
    r"лабораторн|курсов|контрольн|практическ|самостоятельн|научн|расчетн|расчётн|"
    r"домашн|дипломн|выпускн|семестров",
    re.IGNORECASE,
)

#: Маркеры принадлежности к МАИ (сильные).
_MAI_STRONG_RE = re.compile(
    r"(?<![a-zа-яё])маи(?![a-zа-яё])|(?<![a-z])mai(?![a-z])|"
    r"(?<![a-z0-9])[мm](?:1[0-24]|[1-9])\s*[оo0](?![a-z0-9])|"
    r"московск\w*\s+авиационн|moscow\s*aviation\s*institute",
    re.IGNORECASE,
)
#: Учебные маркеры (лекции, лабы, билеты, экзамены, конспекты, семинары, методички).
_TG_EDU_RE = re.compile(
    r"лекц|лаборатор|\bлаб[аы]?\b|билет|экзамен|конспект|семинар|методичк|"
    r"шпаргал|курсов|зач[её]т|контрольн|пособ|учебн|задани|решенн|"
    r"lecture|exam|notes|seminar",
    re.IGNORECASE,
)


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
    from .maintenance import read_state

    return read_state(_state_path(settings, state_path))


def _write_state(
    settings: Any, updates: dict[str, Any], state_path: str | Path | None = None
) -> None:
    from .maintenance import read_state, write_state

    path = _state_path(settings, state_path)
    if not path:
        return
    state = read_state(path)
    state.update(updates)
    write_state(path, state)


def blacklist_hit(text: str) -> str:
    """Первое «мусорное» слово в тексте (пустая строка — чисто)."""
    lowered = str(text or "").lower().replace("ё", "е")
    if not lowered.strip():
        return ""
    for phrase in _TG_BLACKLIST_PHRASES:
        if phrase in lowered:
            return phrase
    for prefix in _TG_BLACKLIST_PREFIXES:
        if prefix in lowered:
            return prefix
    for match in _TG_BLACKLIST_WORD_RE.finditer(lowered):
        word = match.group(0)
        if word.startswith("работ"):
            window = lowered[max(0, match.start() - 24) : match.end() + 12]
            if _EDU_WORK_CONTEXT_RE.search(window):
                continue
        return word
    return ""


def has_mai_marker(text: str) -> bool:
    return bool(_MAI_STRONG_RE.search(str(text or "")))


def has_edu_marker(text: str) -> bool:
    return bool(_TG_EDU_RE.search(str(text or "")))


def strict_tg_channel_filter(
    *,
    title: str,
    username: str,
    about: str = "",
    post_texts: Iterable[str] | None = None,
    document_names: Iterable[str] | None = None,
) -> tuple[bool, str]:
    """Строгий фильтр TG-канала: `(ok, reason)`.

    Требует: публичный `username`, не бот, чистый от мусорных тематик текст,
    сильный маркер МАИ и реальные учебные признаки (файлы/учебные слова).
    """
    handle = str(username or "").strip().lstrip("@").lower()
    if not handle:
        return False, "no_username"
    if handle.endswith("bot") or handle in {"bot", "channel"}:
        return False, "bot_or_service"
    texts = [str(item or "") for item in (post_texts or ()) if str(item or "").strip()]
    docs = [str(item or "") for item in (document_names or ()) if str(item or "").strip()]
    haystack = " ".join([str(title or ""), str(about or ""), *texts, *docs]).strip()
    if not haystack:
        return False, "empty"
    noise = blacklist_hit(" ".join([str(title or ""), str(about or ""), *texts[:3]]))
    if noise:
        return False, f"blacklist:{noise}"
    from .tg.signals import edu_marker_hits, is_edu_document

    files = sum(1 for name in docs if is_edu_document(name))
    edu_markers = edu_marker_hits(haystack)
    has_files = bool(docs) and files >= 1
    if not has_mai_marker(haystack):
        return False, "no_mai_markers"
    if not (has_files or edu_markers >= 2 or has_edu_marker(haystack)):
        return False, "no_edu_markers"
    return True, "ok"


def _skip_sets() -> tuple[set[str], set[str]]:
    """Известные/уже одобренные и отклонённые (`rejected` = чёрный список) каналы."""
    from . import repository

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


def _message_preview(messages: Any) -> tuple[list[str], list[str]]:
    """Тексты и имена документов из последних сообщений канала."""
    from .tg.discover import post_summary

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
    from . import discovery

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
    from .tg.limiter import flood_wait_seconds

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
            cooldown = now + timedelta(seconds=int(seconds) + FLOOD_COOLDOWN_EXTRA)
            raise _FloodStop(cooldown, int(seconds)) from exc
        raise


async def _discover_async(
    settings: Any,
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
    from . import discovery
    from .tg.discover import channel_evidence, normalize_handle

    skipped: dict[str, int] = report["skipped"]
    seen_handles: set[str] = set()
    for query_index, query in enumerate(queries):
        if report["proposed_count"] >= max_candidates:
            break
        # Между поисковыми запросами — обязательная пауза 3–5 с (антибан).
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
        except Exception as exc:  # noqa: BLE001 — один запрос не рвёт разведку
            report["errors"] += 1
            logger.warning("TG discovery: запрос %r не выполнен: %s", query, exc)
            continue
        report["queries"] += 1
        report["found"] += len(chats or [])
        await _inspect_chats(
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


async def _inspect_chats(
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
    """Фильтр + превью (`описание` + последние посты) для каналов из поиска."""
    skipped: dict[str, int] = report["skipped"]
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
        # Только публичные каналы/супергруппы: личные пользователи и боты — мимо.
        if bool(getattr(entity, "bot", False)) or not getattr(entity, "title", None):
            skipped["not_channel"] = skipped.get("not_channel", 0) + 1
            continue
        title = str(getattr(entity, "title", "") or handle)
        noise = blacklist_hit(title)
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
            except Exception as exc:  # noqa: BLE001 — описание не критично
                logger.debug("TG discovery: описание @%s недоступно: %s", handle, exc)
                about = ""
        if blacklist_hit(about):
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
        except Exception as exc:  # noqa: BLE001 — канал без истории не рвёт тик
            logger.debug("TG discovery: посты @%s недоступны: %s", handle, exc)
            messages = []
        texts, documents = _message_preview(messages)
        allowed, reason = strict_tg_channel_filter(
            title=title,
            username=handle,
            about=about,
            post_texts=texts,
            document_names=documents,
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
    """Глобальный поиск публичных TG-каналов МАИ → `discovered_sources`.

    `status`: `ok` | `floodwait` | `skipped` (`cooldown`, `telegram_lock_busy`,
    `tg_not_configured`) | `error`. Ошибки не выбрасываются наружу — тик
    планировщика не должен падать из-за разведки.
    """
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
    problems_fn = getattr(settings, "tg_auth_problems", None)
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
    persisted = _read_state(settings, state_path)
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
            from . import locks
            from .tg.telethon import session_lock_path

            lock_path = session_lock_path(settings)
            if locks.lock_is_held(lock_path, kind="telegram"):
                report["status"] = "skipped"
                report["reason"] = "telegram_lock_busy"
                logger.info("TG discovery пропущен: Telegram-сессия занята (%s)", lock_path)
                return report
        except Exception as exc:  # noqa: BLE001 — проверка lock не должна ронять тик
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
    limit = int(max_queries or getattr(settings, "tg_discovery_max_queries", 5) or 5)
    limit = max(1, min(8, limit, len(pool)))
    try:
        cursor = int(persisted.get(CURSOR_KEY) or 0)
    except (TypeError, ValueError):
        cursor = 0
    start = cursor % len(pool)
    chosen = [pool[(start + index) % len(pool)] for index in range(limit)]
    report["chosen_queries"] = chosen
    known, blocked = _skip_sets()
    sleep_fn = sleep or asyncio.sleep
    gateway_obj = gateway
    if gateway_obj is None:
        from .tg.limiter import TgRateLimiter
        from .tg.telethon import TelegramGateway

        # Паузы 3–5 с делает сам модуль (`_guarded`), лимитер шлюза — нулевой.
        gateway_obj = TelegramGateway(settings, limiter=TgRateLimiter(0.0, 0.0))

    async def runner() -> None:
        try:
            async with gateway_obj:
                await _discover_async(
                    settings,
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
            _write_state(settings, {COOLDOWN_KEY: report["cooldown_until"]}, state_path)
            logger.warning(
                "TG discovery остановлен FloodWait (%ss): cooldown до %s",
                stop.seconds,
                report["cooldown_until"],
            )
        except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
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
    except Exception as exc:  # noqa: BLE001 — asyncio.run не должен ронять тик
        report["status"] = "error"
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.exception("TG discovery: asyncio.run упал")
    if report["queries"] > 0:
        _write_state(settings, {CURSOR_KEY: (start + len(chosen)) % len(pool)}, state_path)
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


__all__ = [
    "COOLDOWN_KEY",
    "CURSOR_KEY",
    "DEFAULT_MAX_CANDIDATES",
    "DEFAULT_PREVIEWS_LIMIT",
    "FLOOD_COOLDOWN_EXTRA",
    "PAUSE_RANGE",
    "PREVIEW_MESSAGES",
    "TG_DISCOVERY_QUERIES",
    "blacklist_hit",
    "has_edu_marker",
    "has_mai_marker",
    "run_tg_discovery",
    "strict_tg_channel_filter",
]

