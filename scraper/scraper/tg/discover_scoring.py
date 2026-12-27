"""Нормализация, скоринг, вердикты и хранилище кандидатов разведки Telegram (F.3)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..adapters.github_mai import mai_evidence
from ..logging_setup import get_logger
from .signals import is_edu_document, looks_like_edu_text

logger = get_logger("tg.discover")

SCRAPER_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = SCRAPER_ROOT / "seed" / "tg_channels.yaml"
DEFAULT_CANDIDATES_PATH = SCRAPER_ROOT / ".state" / "tg_candidates.json"
DEFAULT_CHATS_PATH = SCRAPER_ROOT / ".state" / "tg_chats.txt"

SEARCH_QUERIES: tuple[str, ...] = (
    "МАИ", "М8О", "М3О", "М1О", "М4О", "М6О",
    "И8 МАИ", "билеты МАИ", "конспекты МАИ", "методички МАИ", "учёба МАИ", "сессия МАИ",
)

MAX_POSTS_PER_CHANNEL = 40
DEFAULT_DEPTH = 1
FLOODWAIT_GRACEFUL_LIMIT = 120
MIN_SUBSCRIBERS_FOR_APPROVE = 30
DEFAULT_BLOCKED_KEYWORDS: tuple[str, ...] = (
    "новости", "мем", "флуд", "барахолк", "подслушано", "реклам",
    "казино", "ставки", "крипт", "знакомств", "18+",
)
SKIP_HANDLES = frozenset(
    {"joinchat", "share", "addstickers", "proxy", "socks", "iv", "setlanguage", "s"}
)
VERDICT_PRIORITY = {"approve": 3, "review": 2, "reject": 1, "noise": 0}

_TME_LINK_RE = re.compile(r"(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})", re.IGNORECASE)
_MENTION_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9_]{4,64})")
_CHAT_ID_RE = re.compile(r"^-\d{5,}$")


def normalize_handle(value: str | None) -> str:
    """`@Name` / `t.me/name` / `https://t.me/name` → `name` (или "" для инвайтов)."""
    raw = str(value or "").strip().strip("@")
    if not raw or ("+" in raw.lower() and "t.me" in raw.lower()):
        return ""
    match = re.search(r"(?:https?://)?(?:t(?:elegram)?\.me)/([A-Za-z0-9_]{3,64})", raw, re.IGNORECASE)
    if match:
        name = match.group(1)
    elif re.fullmatch(r"[A-Za-z0-9_]{3,64}", raw):
        name = raw
    else:
        return ""
    name = name.lower()
    return "" if name in SKIP_HANDLES else name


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
            if handle := normalize_handle(match.group(1)):
                found.append(handle)
        for match in _MENTION_RE.finditer(body):
            if handle := normalize_handle(match.group(1)):
                found.append(handle)
    return dedupe(found)


def load_chat_list(path: str | Path | None = None) -> list[str]:
    """Числовые id приватных чатов/форумов из `tg_chats.txt` (по одному на строку)."""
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
        elif handle := normalize_handle(value):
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
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось прочитать %s: %s", target, exc)
        data = {}
    if not isinstance(data, dict):
        data = {}

    def handles(key: str) -> list[str]:
        return dedupe([h for h in (normalize_handle(item) for item in data.get(key) or []) if h])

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
    name, document_id = "", 0
    if document is not None:
        document_id = int(getattr(document, "document_id", 0) or getattr(document, "id", 0) or 0)
        name = str(getattr(document, "name", "") or getattr(document, "file_name", "") or "")
        if not name:
            for attribute in getattr(document, "attributes", None) or []:
                if candidate := getattr(attribute, "file_name", None):
                    name = str(candidate)
                    break

    has_media = bool(getattr(raw, "skip_reason", "")) or any(
        getattr(raw, attr, None) for attr in ("voice", "video", "video_note", "sticker", "gif", "audio")
    )
    has_photo = bool(getattr(raw, "has_photo", False)) or bool(getattr(raw, "photo", None))
    return PostSummary(text=text, document_name=name, document_id=document_id, has_photo=has_photo, has_media=has_media)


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
    *, subscribers: int, files: int, edu_ratio: float, mai: str, messages_scanned: int
) -> float:
    """Полезность канала: файлы + учебный текст + подписчики + подтверждение МАИ."""
    score = min(max(int(files), 0), 20) * 1.5
    score += min(max(int(subscribers), 0), 20_000) / 2_000.0
    score += max(0.0, min(float(edu_ratio), 1.0)) * 6.0
    score += 6.0 if mai == "strong" else (2.0 if mai == "weak" else -4.0)
    if int(messages_scanned) <= 0:
        score -= 3.0
    return round(score, 2)


def verdict_for(
    *, mai: str, files: int, edu_ratio: float, subscribers: int, messages_scanned: int, noise: bool = False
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
        handle=handle, title=title, subscribers=int(subscribers),
        files=int(metrics["files"]), edu_ratio=float(metrics["edu_ratio"]),
        mai=title_about_evidence, messages_scanned=int(metrics["messages_scanned"]),
        score=score_candidate(
            subscribers=subscribers, files=metrics["files"], edu_ratio=metrics["edu_ratio"],
            mai=title_about_evidence, messages_scanned=metrics["messages_scanned"],
        ),
        verdict=verdict, reason=reason, depth=int(depth), sources=[source] if source else [],
    )


def empty_store() -> dict[str, Any]:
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
    best_verdict = max((old.verdict, candidate.verdict), key=lambda item: VERDICT_PRIORITY.get(item, 0))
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
