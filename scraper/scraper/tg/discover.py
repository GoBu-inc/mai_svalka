"""Разведка Telegram-каналов МАИ: поиск кандидатов и оценка без скачивания файлов.

Три механики (Фаза 9A):

1. **Глобальный поиск** `contacts.Search` по запросам МАИ (`МАИ`, `М8О`, `билеты МАИ`…);
2. **Похожие каналы** `channels.GetChannelRecommendations` от seed-каналов и от
   найденных релевантных каналов;
3. **Снежный ком** — упоминания `@username` и ссылок `t.me/...` из описания и
   последних постов найденных каналов (1–2 уровня глубины).

Оценка канала — **без скачивания файлов**: последние 40 сообщений, число
подписчиков, количество учебных документов, доля учебного текста и сила
подтверждения «это МАИ» (переиспользуется антишум `looks_like_mai` из Фазы 8).
Результат — `scraper/.state/tg_candidates.json` + компактная таблица для ручного
утверждения (канал попадает в `approved` только руками).

Вежливость: пауза 1–2 с между запросами (`TelegramGateway`/`TgRateLimiter`),
`FloodWaitError` до 120 с — ждём `e.seconds + 3`; больше — сохраняем прогресс и
штатно останавливаемся (`DiscoveryStopped`).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..adapters.github_mai import mai_evidence
from ..logging_setup import get_logger
from ..settings import Settings
from .limiter import flood_wait_seconds
from .signals import is_edu_document, looks_like_edu_text

logger = get_logger("tg.discover")

#: Корень `scraper/` (в контейнере — `/app`): рядом лежат `seed/` и `.state/`.
SCRAPER_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = SCRAPER_ROOT / "seed" / "tg_channels.yaml"
DEFAULT_CANDIDATES_PATH = SCRAPER_ROOT / ".state" / "tg_candidates.json"
#: Локальный (gitignored) список числовых id приватных учебных чатов/форумов.
DEFAULT_CHATS_PATH = SCRAPER_ROOT / ".state" / "tg_chats.txt"

#: Запросы глобального поиска (можно переопределить `queries:` в YAML).
SEARCH_QUERIES: tuple[str, ...] = (
    "МАИ",
    "М8О",
    "М3О",
    "М1О",
    "М4О",
    "М6О",
    "И8 МАИ",
    "билеты МАИ",
    "конспекты МАИ",
    "методички МАИ",
    "учёба МАИ",
    "сессия МАИ",
)

#: Сколько последних сообщений смотреть при оценке канала.
MAX_POSTS_PER_CHANNEL = 40
#: Глубина «снежного кома» по умолчанию (1–2 уровня).
DEFAULT_DEPTH = 1
#: `FloodWait` до этого лимита — ждём, дольше — сохраняем прогресс и выходим.
FLOODWAIT_GRACEFUL_LIMIT = 120
#: Минимальный горизонт канала, чтобы вердикт `approve` не был случайным.
MIN_SUBSCRIBERS_FOR_APPROVE = 30
#: Шумные категории каналов, которые не рассматриваются вообще.
DEFAULT_BLOCKED_KEYWORDS: tuple[str, ...] = (
    "новости", "мем", "флуд", "барахолк", "подслушано", "реклам",
    "казино", "ставки", "крипт", "знакомств", "18+",
)
#: Служебные пути `t.me/...`, которые не являются каналами.
SKIP_HANDLES = frozenset(
    {"joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage", "s"}
)

#: Приоритет вердиктов при слиянии наблюдений одного канала.
VERDICT_PRIORITY = {"approve": 3, "review": 2, "reject": 1, "noise": 0}


class DiscoveryStopped(RuntimeError):
    """`FloodWait` больше лимита: прогресс сохранён, разведка остановлена штатно."""


def normalize_handle(value: str | None) -> str:
    """`@Name` / `t.me/name` / `https://t.me/name` → `name` (или "" для инвайтов)."""
    raw = str(value or "").strip().strip("@")
    if not raw:
        return ""
    lowered = raw.lower()
    if "+" in lowered and "t.me" in lowered:
        return ""
    match = re.search(
        r"(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})", raw, re.IGNORECASE
    )
    if match:
        name = match.group(1)
    else:
        if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", raw):
            return ""
        name = raw
    name = name.lower()
    return "" if name in SKIP_HANDLES else name


_TME_LINK_RE = re.compile(
    r"(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})", re.IGNORECASE
)
_MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9_]{4,64})")


def dedupe(values: list[str]) -> list[str]:
    """Уникальные значения с сохранением порядка."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def extract_mentions(*texts: str | None) -> list[str]:
    """`@username` и `t.me/...` из текстов, без инвайтов и служебных ссылок."""
    found: list[str] = []
    for text in texts:
        body = str(text or "")
        if not body:
            continue
        for match in _TME_LINK_RE.finditer(body):
            handle = normalize_handle(match.group(1))
            if handle:
                found.append(handle)
        for match in _MENTION_RE.finditer(body):
            handle = normalize_handle(match.group(1))
            if handle:
                found.append(handle)
    return dedupe(found)


_CHAT_ID_RE = re.compile(r"^-\d{5,}$")


def load_chat_list(path: str | Path | None = None) -> list[str]:
    """Числовые id приватных чатов/форумов из `tg_chats.txt` (по одному на строку).

    Файл локальный и gitignored: реальные id в Git не попадают. Поддерживаются
    пустые строки и комментарии (`# …` / `// …`). Хэндлы (`@name`/`t.me/name`)
    тоже принимаются и нормализуются, но инвайт-ссылки отбрасываются.
    """
    target = Path(path) if path else DEFAULT_CHATS_PATH
    try:
        raw = target.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("Не удалось прочитать список чатов %s: %s", target, exc)
        return []
    result: list[str] = []
    for line in raw.splitlines():
        value = line.split("#", 1)[0].split("//", 1)[0].strip()
        if not value:
            continue
        if _CHAT_ID_RE.fullmatch(value):
            result.append(value)
            continue
        handle = normalize_handle(value)
        if handle:
            result.append(handle)
    return dedupe(result)


def load_channels_config(path: str | Path | None = None) -> dict[str, Any]:
    """YAML `seed/tg_channels.yaml`: seeds / approved / blocked / queries / keywords."""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    data: dict[str, Any] = {}
    try:
        import yaml

        data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        logger.info("Конфиг каналов не найден (%s) — работаю на значениях по умолчанию", target)
    except Exception as exc:  # noqa: BLE001 — битый YAML не должен ронять разведку
        logger.warning("Не удалось прочитать %s: %s", target, exc)
        data = {}
    if not isinstance(data, dict):
        data = {}

    def handles(key: str) -> list[str]:
        return dedupe(
            [handle for handle in (normalize_handle(item) for item in data.get(key) or []) if handle]
        )

    queries = [str(item) for item in data.get("queries") or [] if str(item).strip()]
    keywords = [str(item) for item in data.get("blocked_keywords") or [] if str(item).strip()]
    return {
        "source": str(target),
        "seeds": handles("seeds"),
        "approved": handles("approved"),
        "blocked": handles("blocked"),
        "queries": queries or list(SEARCH_QUERIES),
        "blocked_keywords": keywords or list(DEFAULT_BLOCKED_KEYWORDS),
    }


@dataclass(slots=True)
class PostSummary:
    """Одно сообщение канала в терминах оценки (без Telethon-зависимостей)."""

    text: str = ""
    document_name: str = ""
    document_id: int = 0
    has_photo: bool = False
    has_media: bool = False


def post_summary(raw: Any) -> PostSummary:
    """`TgMessage` из `TelegramGateway` или сырое сообщение Telethon → PostSummary."""
    text = ""
    for attr in ("text", "message"):
        value = getattr(raw, attr, None)
        if isinstance(value, str) and value.strip():
            text = value.strip()
            break

    document = getattr(raw, "document", None)
    name = ""
    document_id = 0
    if document is not None:
        document_id = int(getattr(document, "document_id", 0) or getattr(document, "id", 0) or 0)
        name = str(getattr(document, "name", "") or getattr(document, "file_name", "") or "")
        if not name:
            for attribute in getattr(document, "attributes", None) or []:
                candidate = getattr(attribute, "file_name", None)
                if candidate:
                    name = str(candidate)
                    break

    has_media = bool(getattr(raw, "skip_reason", "")) or any(
        getattr(raw, attr, None)
        for attr in ("voice", "video", "video_note", "sticker", "gif", "audio")
    )
    has_photo = bool(getattr(raw, "has_photo", False)) or bool(getattr(raw, "photo", None))
    return PostSummary(
        text=text,
        document_name=name,
        document_id=document_id,
        has_photo=has_photo,
        has_media=has_media,
    )


def score_posts(posts: list[PostSummary]) -> dict[str, Any]:
    """Метрики канала по последним постам: файлы, учебный текст, доля."""
    total = len(posts)
    files = sum(1 for post in posts if post.document_name and is_edu_document(post.document_name))
    edu_messages = sum(1 for post in posts if post.text and looks_like_edu_text(post.text))
    return {
        "messages_scanned": total,
        "files": files,
        "edu_messages": edu_messages,
        "edu_ratio": round(edu_messages / total, 3) if total else 0.0,
    }


def channel_row(title: str, username: str, about: str = "") -> dict[str, Any]:
    """Строка «канала» в формате, который понимает антишум `mai_evidence` (Фаза 8)."""
    handle = str(username or "").strip()
    name = str(title or handle or "").strip()
    return {
        "full_name": f"{handle}/{name}" if handle and name else (name or handle),
        "name": name or handle,
        "description": str(about or ""),
        "topics": [],
    }


def channel_evidence(title: str, username: str, about: str = "", *texts: str | None) -> str:
    """`strong` | `weak` | `none` — насколько канал похож на учебный канал МАИ."""
    return mai_evidence(channel_row(title, username, about), *[t for t in texts if t])


def is_noise_channel(
    title: str,
    username: str,
    about: str = "",
    *,
    blocked: set[str] | list[str] | None = None,
    keywords: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Новостной/мемный/рекламный канал: блок-лист + слова-маркеры."""
    handle = normalize_handle(username)
    if handle and handle in {normalize_handle(item) for item in blocked or ()}:
        return True
    haystack = f"{title} {username} {about}".lower()
    return any(str(word).lower() in haystack for word in keywords or ())


@dataclass(slots=True)
class ChannelCandidate:
    """Кандидат в источники: метрики, вердикт и источники находки."""

    handle: str
    title: str = ""
    subscribers: int = 0
    files: int = 0
    edu_ratio: float = 0.0
    mai: str = "none"
    messages_scanned: int = 0
    score: float = 0.0
    verdict: str = "review"
    reason: str = ""
    depth: int = 0
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "handle": self.handle,
            "title": self.title,
            "subscribers": int(self.subscribers),
            "files": int(self.files),
            "edu_ratio": float(self.edu_ratio),
            "mai": self.mai,
            "messages_scanned": int(self.messages_scanned),
            "score": float(self.score),
            "verdict": self.verdict,
            "reason": self.reason,
            "depth": int(self.depth),
            "sources": list(self.sources),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChannelCandidate":
        return cls(
            handle=normalize_handle(data.get("handle")) or str(data.get("handle") or ""),
            title=str(data.get("title") or ""),
            subscribers=int(data.get("subscribers") or 0),
            files=int(data.get("files") or 0),
            edu_ratio=float(data.get("edu_ratio") or 0.0),
            mai=str(data.get("mai") or "none"),
            messages_scanned=int(data.get("messages_scanned") or 0),
            score=float(data.get("score") or 0.0),
            verdict=str(data.get("verdict") or "review"),
            reason=str(data.get("reason") or ""),
            depth=int(data.get("depth") or 0),
            sources=[str(item) for item in data.get("sources") or []],
        )


def score_candidate(
    *,
    subscribers: int,
    files: int,
    edu_ratio: float,
    mai: str,
    messages_scanned: int,
) -> float:
    """Полезность канала: файлы + учебный текст + подписчики + подтверждение МАИ."""
    score = min(max(int(files), 0), 20) * 1.5
    score += min(max(int(subscribers), 0), 20_000) / 2_000.0
    score += max(0.0, min(float(edu_ratio), 1.0)) * 6.0
    if mai == "strong":
        score += 6.0
    elif mai == "weak":
        score += 2.0
    else:
        score -= 4.0
    if int(messages_scanned) <= 0:
        score -= 3.0
    return round(score, 2)


def verdict_for(
    *,
    mai: str,
    files: int,
    edu_ratio: float,
    subscribers: int,
    messages_scanned: int,
    noise: bool = False,
) -> tuple[str, str]:
    """`(verdict, reason)`: approve | review | reject | noise — решает человек."""
    if noise:
        return "noise", "новостной/мемный/рекламный канал"
    if mai == "none":
        return "reject", "нет подтверждения принадлежности к МАИ"
    if messages_scanned <= 0:
        return "review", "нет доступа к постам (проверить вручную)"
    if int(files) >= 3 and float(edu_ratio) >= 0.25:
        if mai == "strong" and int(subscribers) >= MIN_SUBSCRIBERS_FOR_APPROVE:
            return "approve", "много учебных файлов и текста, подтверждён МАИ"
        return "review", "учебный контент есть, но подтверждение слабое"
    if int(files) == 0 and float(edu_ratio) < 0.15:
        return "reject", "почти нет учебных файлов и текста"
    return "review", "мало данных: нужен взгляд человека"


def evaluate_channel(
    *,
    handle: str,
    title: str,
    subscribers: int,
    posts: list[PostSummary],
    title_about_evidence: str,
    noise: bool = False,
    depth: int = 0,
    source: str = "",
) -> ChannelCandidate:
    """Собирает кандидата: метрики постов + вердикт + скор (без сети)."""
    metrics = score_posts(posts)
    verdict, reason = verdict_for(
        mai=title_about_evidence,
        files=metrics["files"],
        edu_ratio=metrics["edu_ratio"],
        subscribers=subscribers,
        messages_scanned=metrics["messages_scanned"],
        noise=noise,
    )
    return ChannelCandidate(
        handle=handle,
        title=title,
        subscribers=int(subscribers),
        files=int(metrics["files"]),
        edu_ratio=float(metrics["edu_ratio"]),
        mai=title_about_evidence,
        messages_scanned=int(metrics["messages_scanned"]),
        score=score_candidate(
            subscribers=subscribers,
            files=metrics["files"],
            edu_ratio=metrics["edu_ratio"],
            mai=title_about_evidence,
            messages_scanned=metrics["messages_scanned"],
        ),
        verdict=verdict,
        reason=reason,
        depth=int(depth),
        sources=[source] if source else [],
    )


def empty_store() -> dict[str, Any]:
    """Пустое хранилище кандидатов (версия нужна для будущих миграций формата)."""
    return {"version": 1, "updated_at": 0, "candidates": {}}


def load_candidates(path: str | Path | None = None) -> dict[str, Any]:
    """Читает `tg_candidates.json`; битый/отсутствующий файл → пустое хранилище."""
    target = Path(path) if path else DEFAULT_CANDIDATES_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_store()
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), dict):
        return empty_store()
    store = empty_store()
    store["updated_at"] = float(data.get("updated_at") or 0)
    for handle, item in data["candidates"].items():
        if isinstance(item, dict):
            candidate = ChannelCandidate.from_dict({**item, "handle": handle})
            if candidate.handle:
                store["candidates"][candidate.handle] = candidate.as_dict()
    return store


def save_candidates(store: dict[str, Any], path: str | Path | None = None) -> Path:
    """Атомарная запись (`tmp` + `os.replace`): обрыв не портит файл прогресса."""
    target = Path(path) if path else DEFAULT_CANDIDATES_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": int(store.get("version") or 1),
        "updated_at": float(store.get("updated_at") or 0),
        "candidates": dict(store.get("candidates") or {}),
    }
    tmp_path = Path(f"{target}.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp_path, target)
    return target


def merge_candidate(store: dict[str, Any], candidate: ChannelCandidate) -> None:
    """Сливает наблюдение в хранилище: лучший скор/вердикт, объединение источников."""
    bucket = store.setdefault("candidates", {})
    previous = bucket.get(candidate.handle)
    if not isinstance(previous, dict):
        bucket[candidate.handle] = candidate.as_dict()
        return
    old = ChannelCandidate.from_dict(previous)
    best_verdict = max(
        (old.verdict, candidate.verdict), key=lambda item: VERDICT_PRIORITY.get(item, 0)
    )
    best = candidate if candidate.score >= old.score else old
    merged = ChannelCandidate(
        handle=candidate.handle,
        title=best.title or old.title or candidate.title,
        subscribers=max(old.subscribers, candidate.subscribers),
        files=max(old.files, candidate.files),
        edu_ratio=max(old.edu_ratio, candidate.edu_ratio),
        mai=candidate.mai if candidate.mai != "none" else old.mai,
        messages_scanned=max(old.messages_scanned, candidate.messages_scanned),
        score=max(old.score, candidate.score),
        verdict=best_verdict,
        reason=candidate.reason if candidate.score >= old.score else old.reason,
        depth=min(old.depth, candidate.depth),
        sources=dedupe([*old.sources, *candidate.sources]),
    )
    bucket[candidate.handle] = merged.as_dict()


def _clip(value: str, width: int) -> str:
    text = str(value or "")
    return text if len(text) <= width else text[: max(1, width - 1)] + "…"


def render_table(store: dict[str, Any], limit: int = 40) -> str:
    """Компактная таблица для ручного утверждения каналов (без секретов)."""
    rows = [
        ChannelCandidate.from_dict(item)
        for item in (store.get("candidates") or {}).values()
        if isinstance(item, dict)
    ]
    rows.sort(key=lambda row: (-row.score, row.handle))
    header = (
        f"{'название':<34} | {'@handle':<22} | {'подписчики':>10} | "
        f"{'файлов в 40 постах':>18} | {'оценка МАИ':<10} | вердикт"
    )
    lines = [header, "-" * len(header)]
    for row in rows[: max(1, int(limit))]:
        lines.append(
            f"{_clip(row.title, 34):<34} | {'@' + row.handle:<22} | {row.subscribers:>10} | "
            f"{row.files:>18} | {row.mai:<10} | {row.verdict}"
        )
    if not rows:
        lines.append("(кандидатов пока нет — запустите tg-discover)")
    return "\n".join(lines)


def summarize_store(store: dict[str, Any]) -> dict[str, Any]:
    """Счётчики по вердиктам — для отчёта CLI."""
    counts: dict[str, int] = {}
    for item in (store.get("candidates") or {}).values():
        if isinstance(item, dict):
            verdict = str(item.get("verdict") or "review")
            counts[verdict] = counts.get(verdict, 0) + 1
    return {"total": sum(counts.values()), "by_verdict": dict(sorted(counts.items()))}


async def floodwait_step(
    exc: BaseException,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    limit: int = FLOODWAIT_GRACEFUL_LIMIT,
) -> str:
    """Реакция на `FloodWaitError`: `waited` | `stop` | `none` (не FloodWait).

    Требование Фазы 9A: `seconds <= 120` → ждём `seconds + 3`; иначе прогресс
    сохраняется и разведка штатно останавливается (аккаунт не рискует баном).
    """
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
    """Один сетевой шаг разведки с политикой FloodWait Фазы 9A (см. `floodwait_step`)."""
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
    """Read-only разведка: поиск → рекомендации → упоминания → таблица кандидатов.

    `dry_run=True` — те же запросы, но БЕЗ записи `tg_candidates.json`
    (для короткой проверки живого подключения).
    """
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

            # 1) Глобальный поиск по запросам МАИ (без вступления в каналы).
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
                except Exception as exc:  # noqa: BLE001 — один канал не рвёт разведку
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

                # 2/3) Похожие каналы и упоминания — «снежный ком» (1–2 уровня).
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
    except Exception as exc:  # noqa: BLE001 — отчёт вместо трейсбека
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
