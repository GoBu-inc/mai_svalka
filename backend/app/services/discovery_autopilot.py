"""Двухступенчатый автопилот источников (Пакет F1).

Контур 1 — `run_auto_decide`: после discovery (GitHub/TG/сайты/облака)
автоматически разбирает `discovered_sources(status='candidate')`:

* явный мусор / иностранные ложные срабатывания / низкий score / провал SSRF
  или HTTP-проверки → `rejected`, `decided_by='auto:filter'`;
* высокая уверенность (строгие маркеры МАИ + учебные слова/файлы + высокий
  score) → `approved`, `decided_by='auto:high_confidence'` и регистрация в
  рабочем списке сбора через `source_commands.approve_discovered_source`
  (SSRF-проверка сайтов/облаков там же);
* пограничная зона → детерминированная проверка содержимого превью
  (`auto:borderline_heuristic`), а при отсутствии признаков — короткий
  текстовый классификатор DeepSeek в рамках дневного бюджета
  (`auto:borderline_ai`). Бюджет исчерпан → кандидат остаётся до следующего
  прохода (не чёрный список).

Контур 2 — `post_check_auto_sources`: источники, одобренные автопилотом
(`decided_by LIKE 'auto:%'`), перепроверяются после реальных прогонов сбора:
если 2+ прогона (или 3+ разобранных элемента) дали 0 принятых учебных
материалов либо >80% элементов отсеяны как мусор/цензура — источник
автоматически отключается (`is_active=False`, `status='rejected'`,
`decided_by='auto:post_check_failed'`).

Модуль живёт в backend: ему нужны БД, `source_commands` (SSRF + запись в
`web_sources`/YAML) и дневной стоп-кран LLM (`llm_budget`).
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..http_clients import use_async_http_client
from ..models_knowledge import CrawlRun, DiscoveredSource, WebSource
from . import source_commands
from .censorship import ACTION_REJECT, check_text

logger = logging.getLogger(__name__)

#: Сколько AI-проверок пограничных кандидатов тратим за один проход.
AI_MAX_CALLS_PER_RUN = 5
#: Минимальный score кандидата, который ещё может быть одобрен.
HIGH_CONFIDENCE_SCORE = 55
#: Минимальный размер GitHub-репозитория (КБ), чтобы считаться содержательным.
MIN_REPO_SIZE_KB = 10
#: Таймаут HTTP-проверки сайта/облачной папки.
HTTP_TIMEOUT = 8.0
#: Порог доли отсева для «мусорного» источника (post-check).
REJECT_RATIO_LIMIT = 0.8

#: Явные маркеры МАИ (строгий фильтр, Пакет F1).
_MAI_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("московский авиационный", re.compile(r"московск\w*\s+авиационн", re.I)),
    ("маи", re.compile(r"(?<![a-zа-яё])маи(?![a-zа-яё])", re.I)),
    ("май", re.compile(r"(?<![a-zа-яё])май(?![a-zа-яё])", re.I)),
    ("группа", re.compile(r"(?<![a-z0-9])[мm](?:1[0-24]|[1-9])\s*[оo0](?![a-z0-9])", re.I)),
    ("moscow aviation institute", re.compile(r"moscow\s*aviation\s*institute", re.I)),
)
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_MAI_TOKEN_RE = re.compile(r"(?<![a-z])mai(?![a-z])", re.I)
_EDU_RE = re.compile(
    r"lab|labs|lectur|notes?|homework|coursework|course|semester|exam|study|"
    r"graduate|practice|operating\s+systems|operation\s+systems|\bos\b|"
    r"лекц|конспект|лаба|лабы|лаборатор|курсов|курс|практик|билет|экзамен|семестр|"
    r"учебн|методичк|шпор|материал",
    re.I,
)
#: Иностранные/не-МАИ ложные срабатывания (`balajivis/mai-*-labs`, тайские
#: олимпиады `Chiang Mai University` и т.п.).
_FOREIGN_NOISE_RE = re.compile(
    r"modern\s+ai|\bai\s+pro\b|strategy\s+architect|solutions?\s+architect|\bfde\b|"
    r"chiang\s+mai|olympiad|olympic|computer\s+camp|bootcamp|hackathon|skeleton|"
    r"calder\s*&\s*rowe|\bmcp\b|\bmovies\b|мирэа",
    re.I,
)
_SPAM_WORDS = (
    "казино", "ставки", "крипт", "заработок", "порно", "18+", "нарко",
    "взлом", "чит", "обход блокировок", "знакомств",
)
_EDU_FILE_EXT = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
)

_AI_SYSTEM = (
    "Ты — строгий классификатор источников учебных материалов МАИ "
    "(Московского авиационного института). Ответь строго JSON-объектом: "
    '{"educational": true|false, "reason": "кратко до 120 символов"}. '
    "educational=true только если это реально учебный/справочный источник "
    "МАИ (конспекты, лабы, методички, билеты, лекции). Реклама, курсы, "
    "чужие вузы, софт-проекты и пустые репозитории — false."
)


def is_autopilot_enabled() -> bool:
    """Включён ли автопилот источников (`AUTO_DISCOVERY_DECIDE=true` по умолчанию)."""
    return bool(getattr(settings, "auto_discovery_decide", True))


@dataclass(slots=True)
class _CandidateSnapshot:
    """Лёгкий снапшот кандидата для обработки вне транзакции БД."""

    id: int
    source_type: str
    identifier: str
    title: str
    url: str
    score: int
    preview_meta: dict[str, Any]


def _snapshot_candidate(row: DiscoveredSource) -> _CandidateSnapshot:
    preview = copy.deepcopy(row.preview_meta) if isinstance(row.preview_meta, dict) else {}
    return _CandidateSnapshot(
        id=int(row.id),
        source_type=str(row.source_type or ""),
        identifier=str(row.identifier or ""),
        title=str(row.title or ""),
        url=str(row.url or ""),
        score=int(row.score or 0),
        preview_meta=preview,
    )


def _preview_dict(item: DiscoveredSource | _CandidateSnapshot) -> dict[str, Any]:
    payload = item.preview_meta if isinstance(item.preview_meta, dict) else {}
    return dict(payload)


def candidate_text(item: DiscoveredSource) -> str:
    """Весь видимый текст кандидата для детерминированного анализа."""
    preview = _preview_dict(item)
    parts: list[str] = [
        str(item.title or ""),
        str(item.identifier or ""),
        str(item.url or ""),
        str(preview.get("description") or ""),
        str(preview.get("evidence") or ""),
    ]
    for key in ("sample_files", "samples", "folder_paths", "matched_markers"):
        values = preview.get(key) or []
        if isinstance(values, list):
            parts.extend(str(value) for value in values)
    return " ".join(part for part in parts if part)


def candidate_signals(item: DiscoveredSource) -> dict[str, Any]:
    """Детерминированные признаки кандидата (маркеры МАИ, учебность, мусор)."""
    preview = _preview_dict(item)
    body = candidate_text(item)
    markers = [label for label, pattern in _MAI_STRONG_PATTERNS if pattern.search(body)]
    cyrillic = bool(_CYRILLIC_RE.search(body))
    mai_token = bool(_MAI_TOKEN_RE.search(body))
    edu = bool(_EDU_RE.search(body))
    samples = preview.get("sample_files") or preview.get("samples") or []
    if not edu and isinstance(samples, list):
        edu = any(str(name).lower().strip().endswith(_EDU_FILE_EXT) for name in samples)
    foreign = bool(_FOREIGN_NOISE_RE.search(body))
    try:
        files = int(preview.get("files") or preview.get("file_count") or 0)
    except (TypeError, ValueError):
        files = 0
    try:
        size_kb = int(preview.get("size_kb") or 0)
    except (TypeError, ValueError):
        size_kb = 0
    spam = any(word in body.lower() for word in _SPAM_WORDS)
    censorship_error = False
    if not spam:
        try:
            spam = check_text(body[:2000]).action == ACTION_REJECT
        except Exception as exc:  # noqa: BLE001 — fail-closed при сбое цензуры
            logger.warning("discovery_autopilot: сбой check_text: %s", exc)
            spam = True
            censorship_error = True
    return {
        "markers": markers,
        "cyrillic": cyrillic,
        "mai_token": mai_token,
        "edu": edu,
        "foreign": foreign,
        "files": files,
        "size_kb": size_kb,
        "spam": spam,
        "censorship_error": censorship_error,
        "evidence": str(preview.get("evidence") or "").lower(),
    }


MAX_SITE_CHECK_BYTES = 65_536
MAX_YANDEX_API_BYTES = 262_144


def _url_is_valid(url: str) -> tuple[bool, str]:
    """SSRF-проверка URL сайта/облачной папки (`parse_add_site`)."""
    normalized, error = source_commands.parse_add_site(url)
    if error:
        return False, error
    return True, normalized


async def _url_is_valid_async(url: str) -> tuple[bool, str]:
    """Неблокирующая SSRF-проверка URL с IP-pinning в `ContextVar`."""
    normalized, error = await source_commands.parse_add_site_async(url)
    if error:
        return False, error
    try:
        checked = await source_commands.assert_public_url_async(normalized)
    except source_commands.SsrfError as exc:
        return False, f"ssrf: {exc}"
    return True, checked


async def _read_stream_limited(response: httpx.Response, max_bytes: int) -> bytes:
    """Потоково читает не более `max_bytes` байт, не загружая ответ целиком в RAM."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes(8192):
        remaining = max_bytes - total
        if remaining <= 0:
            break
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            total += remaining
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


async def _check_site_availability(url: str) -> dict[str, Any]:
    """GET сайта-кандидата: 200 OK + маркеры МАИ/учёбы в заголовке/тексте.

    W0-05 (P1-27): async DNS-проверка + IP-pinning (`install_ssrf_pinning`),
    ручные редиректы (`follow_redirects=False`) с валидацией каждого хопа ДО
    отправки запроса и потоковое чтение с лимитом `MAX_SITE_CHECK_BYTES` (64 КиБ).
    """
    from urllib.parse import urljoin

    from . import tls_ca

    ok, normalized_or_error = await _url_is_valid_async(url)
    if not ok:
        return {"ok": False, "reason": f"ssrf_or_invalid_url: {normalized_or_error}"}
    normalized = str(normalized_or_error)
    verify = tls_ca.verify_value(None)
    headers = {"User-Agent": "MaiSvalkaDiscovery/1.0"}
    host = (urlsplit(normalized).hostname or "").lower()
    try:
        async with use_async_http_client(
            f"discovery_autopilot:{verify}",
            client_cls=httpx.AsyncClient,
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
            verify=verify,
            setup=source_commands.install_ssrf_pinning,
        ) as (client, is_pooled):
            req_kwargs = {"timeout": HTTP_TIMEOUT} if is_pooled else {}
            if host in {"disk.yandex.ru", "disk.yandex.com", "yadi.sk"} and (
                "/d/" in normalized or "/i/" in normalized or "public_key=" in normalized
            ):
                api_url = "https://cloud-api.yandex.net/v1/disk/public/resources"
                await source_commands.assert_public_url_async(api_url)
                async with client.stream(
                    "GET",
                    api_url,
                    params={"public_key": normalized, "limit": 10},
                    headers=headers,
                    follow_redirects=False,
                    **req_kwargs,
                ) as response:
                    if response.status_code != 200:
                        return {"ok": False, "reason": f"yandex_api_{response.status_code}"}
                    raw_api = await _read_stream_limited(response, MAX_YANDEX_API_BYTES)
                try:
                    payload = json.loads(raw_api.decode("utf-8", errors="replace")) or {}
                except ValueError:
                    payload = {}
                items = (payload.get("_embedded") or {}).get("items") or []
                names = [str(payload.get("name") or "")]
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, dict):
                        names.append(str(item.get("name") or ""))
                        names.append(str(item.get("path") or ""))
                text = " ".join(name for name in names if name)
                signals = {
                    "markers": [
                        label for label, pattern in _MAI_STRONG_PATTERNS if pattern.search(text)
                    ],
                    "cyrillic": bool(_CYRILLIC_RE.search(text)),
                    "edu": bool(_EDU_RE.search(text)),
                }
                return {"ok": True, "status": 200, "signals": signals}

            current = normalized
            for hop in range(5):
                current_ok, checked = await _url_is_valid_async(current)
                if not current_ok:
                    return {"ok": False, "reason": f"ssrf_or_invalid_url: {checked}"}
                async with client.stream(
                    "GET",
                    str(checked),
                    headers=headers,
                    follow_redirects=False,
                    **req_kwargs,
                ) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            return {"ok": False, "reason": f"http_{response.status_code}"}
                        if hop >= 4:
                            return {"ok": False, "reason": "too_many_redirects"}
                        current = urljoin(str(checked), str(location))
                        continue
                    if response.status_code != 200:
                        return {"ok": False, "reason": f"http_{response.status_code}"}
                    final_path = (urlsplit(str(checked)).path or "").lower()
                    if any(
                        marker in final_path
                        for marker in ("/login", "/signin", "/sign-in", "/auth", "/register")
                    ):
                        return {"ok": False, "reason": "login_wall"}
                    raw_body = await _read_stream_limited(response, MAX_SITE_CHECK_BYTES)
                    encoding = response.encoding or "utf-8"
                    try:
                        body = raw_body.decode(encoding, errors="replace")[:20000]
                    except LookupError:
                        body = raw_body.decode("utf-8", errors="replace")[:20000]
                    signals = {
                        "markers": [
                            label
                            for label, pattern in _MAI_STRONG_PATTERNS
                            if pattern.search(body)
                        ],
                        "cyrillic": bool(_CYRILLIC_RE.search(body)),
                        "edu": bool(_EDU_RE.search(body)),
                    }
                    return {"ok": True, "status": 200, "signals": signals}
            return {"ok": False, "reason": "too_many_redirects"}
    except Exception as exc:  # noqa: BLE001 — недоступный сайт = отказ, не 500
        return {"ok": False, "reason": f"http_error: {type(exc).__name__}"}


def _ai_classify(item: DiscoveredSource, body: str) -> tuple[bool | None, str]:
    """Короткий текстовый классификатор DeepSeek (под дневным стоп-краном).

    Возвращает `(educational, reason)`; `None` — бюджет исчерпан или сбой.
    """
    try:
        from ..llm_client import LLMUnavailable, chat_sync
    except Exception:  # noqa: BLE001
        return None, "llm_unavailable"
    preview = _preview_dict(item)
    samples = preview.get("sample_files") or preview.get("samples") or []
    user_text = (
        f"Тип: {item.source_type}\n"
        f"Название: {str(item.title or '')[:200]}\n"
        f"Идентификатор: {str(item.identifier or '')[:200]}\n"
        f"Описание: {str(preview.get('description') or '')[:300]}\n"
        f"Файлы: {', '.join(str(name)[:80] for name in list(samples)[:5])}\n"
        f"Маркеры: {', '.join(map(str, preview.get('matched_markers') or []))}\n"
        f"Фрагмент текста: {body[:500]}"
    )
    try:
        raw = chat_sync(
            [
                {"role": "system", "content": _AI_SYSTEM},
                {"role": "user", "content": user_text},
            ],
            temperature=0.0,
            json_mode=True,
            providers=["deepseek"],
        )
    except LLMUnavailable as exc:
        return None, f"llm_budget_or_network: {str(exc)[:120]}"
    except Exception as exc:  # noqa: BLE001
        return None, f"llm_error: {type(exc).__name__}"
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
        match = re.search(r"\{.*\}", str(raw or ""), re.S)
        if match:
            try:
                payload = json.loads(match.group(0))
            except ValueError:
                payload = None
    if not isinstance(payload, dict) or "educational" not in payload:
        return None, "llm_bad_json"
    return bool(payload.get("educational")), str(payload.get("reason") or "")[:200]


def evaluate_candidate(item: DiscoveredSource, *, allow_ai: bool = True) -> dict[str, Any]:
    """Вердикт по кандидату.

    `decision`: `approve` | `reject` | `wait` (бюджет LLM исчерпан — попробуем
    на следующем проходе) | `check_http` (сайт/облако: нужна HTTP-проверка).
    """
    kind = str(item.source_type or "").lower()
    signals = candidate_signals(item)
    score = int(item.score or 0)
    markers = signals["markers"]
    strong_mai = bool(markers)
    mai_token = signals["mai_token"]
    edu = signals["edu"]
    cyrillic = signals["cyrillic"]

    def reject(reason: str, decided_by: str = "auto:filter") -> dict[str, Any]:
        return {"decision": "reject", "decided_by": decided_by, "reason": reason}

    def approve(decided_by: str, reason: str) -> dict[str, Any]:
        return {"decision": "approve", "decided_by": decided_by, "reason": reason}

    if signals.get("censorship_error"):
        return reject("censorship_error")
    if signals["spam"]:
        return reject("spam_or_abuse")
    if signals["foreign"]:
        return reject("foreign_false_positive")
    if kind == "github":
        if not (strong_mai or mai_token or (cyrillic and edu)):
            return reject("no_mai_markers")
        if signals["size_kb"] <= 0:
            return reject("empty_repo")
        if (
            (strong_mai or mai_token)
            and edu
            and score >= HIGH_CONFIDENCE_SCORE
            and signals["size_kb"] >= MIN_REPO_SIZE_KB
        ):
            return approve(
                "auto:high_confidence",
                f"markers={','.join(markers) or 'mai'}; edu; score={score}; size={signals['size_kb']}kb",
            )
        if edu or signals["files"] > 0:
            return approve(
                "auto:borderline_heuristic",
                f"borderline: markers={','.join(markers) or 'mai'}; edu={edu}; score={score}",
            )
    elif kind == "telegram":
        if not (strong_mai or edu or signals["evidence"] in {"strong", "weak"}):
            return reject("no_mai_markers")
        if signals["evidence"] == "strong" and (signals["files"] >= 1 or score >= 55):
            return approve(
                "auto:high_confidence",
                f"tg strong evidence; files={signals['files']}; score={score}",
            )
        if signals["files"] >= 1 or edu or score >= 50:
            return approve(
                "auto:borderline_heuristic",
                f"tg borderline: evidence={signals['evidence'] or 'n/a'}; files={signals['files']}",
            )
    elif kind in {"website", "cloud_folder"}:
        url = str(item.url or item.identifier or "").strip()
        valid, normalized_or_error = _url_is_valid(url)
        if not valid:
            return reject(f"ssrf_or_invalid_url: {normalized_or_error}")
        if not (strong_mai or (cyrillic and edu) or edu):
            return reject("no_learning_markers")
        if signals["files"] >= 2 and (strong_mai or edu) and score >= HIGH_CONFIDENCE_SCORE:
            return approve(
                "auto:high_confidence",
                f"site/cloud: files={signals['files']}; markers={','.join(markers) or 'edu'}",
            )
        return {
            "decision": "check_http",
            "decided_by": "auto:borderline_heuristic",
            "reason": "need_http_check",
        }
    else:
        return reject(f"unknown_source_type:{kind}")

    # Пограничная зона без достаточных признаков: короткий AI-классификатор.
    if not allow_ai:
        return {"decision": "wait", "decided_by": "", "reason": "borderline_waiting_budget"}
    educational, reason = _ai_classify(item, candidate_text(item))
    if educational is None:
        return {
            "decision": "wait",
            "decided_by": "",
            "reason": f"borderline_ai_unavailable: {reason}",
        }
    if educational:
        return approve("auto:borderline_ai", f"ai educational: {reason}")
    return reject(f"ai_not_educational: {reason}", decided_by="auto:borderline_ai")


async def apply_candidate_decision(
    db: AsyncSession, item: DiscoveredSource, verdict: dict[str, Any]
) -> dict[str, Any]:
    """Применяет вердикт к кандидату (без commit — его делает вызывающий)."""
    now = datetime.now(timezone.utc)
    decision = str(verdict.get("decision") or "")
    decided_by = str(verdict.get("decided_by") or "")
    reason = str(verdict.get("reason") or "")[:500]
    entry = {
        "id": int(item.id),
        "identifier": str(item.identifier or ""),
        "source_type": str(item.source_type or ""),
        "score": int(item.score or 0),
        "decision": decision,
        "decided_by": decided_by,
        "reason": reason,
    }
    if decision == "approve":
        result = await source_commands.approve_discovered_source(db, item)
        if not result.get("ok"):
            item.status = "rejected"
            item.decided_by = "auto:filter"
            item.decided_at = now
            entry.update(
                {
                    "decision": "reject",
                    "decided_by": "auto:filter",
                    "reason": f"register_failed: {str(result.get('error') or '')[:200]}",
                }
            )
            return entry
        item.status = "approved"
        item.decided_by = decided_by or "auto:high_confidence"
        item.decided_at = now
        entry["registered"] = bool(result.get("ok"))
        return entry
    if decision == "reject":
        item.status = "rejected"
        item.decided_by = decided_by or "auto:filter"
        item.decided_at = now
        return entry
    return entry


async def run_auto_decide(
    db: AsyncSession | None = None,
    *,
    dry_run: bool = False,
    limit: int = 200,
    allow_ai: bool = True,
    ai_calls_limit: int | None = None,
) -> dict[str, Any]:
    """Контур 1: автоматическое решение по кандидатам `discovered_sources`.

    Трёхфазный режим (W0-04, P0-02):
    1. Короткое чтение кандидатов в снапшоты (`_CandidateSnapshot`) и закрытие
       транзакции/сессии БД.
    2. Сеть (`_check_site_availability`) и синхронный `evaluate_candidate`
       (через `asyncio.to_thread`) без открытой транзакции БД.
    3. Короткая запись вердиктов с перечиткой `status='candidate'` и `FOR UPDATE
       SKIP LOCKED`.
    """
    from ..db import SessionLocal

    report: dict[str, Any] = {
        "skipped": False,
        "dry_run": bool(dry_run),
        "scanned": 0,
        "approved": 0,
        "rejected": 0,
        "waiting": 0,
        "ai_calls": 0,
        "items": [],
    }
    if not is_autopilot_enabled():
        report["skipped"] = True
        report["reason"] = "autopilot_disabled"
        return report

    stmt = (
        select(DiscoveredSource)
        .where(DiscoveredSource.status == "candidate")
        .order_by(DiscoveredSource.score.desc(), DiscoveredSource.id.asc())
        .limit(max(1, int(limit)))
    )

    # Фаза 1: короткое чтение БД → простые снапшоты вне ORM.
    if db is None:
        async with SessionLocal() as read_db:
            rows = (await read_db.execute(stmt)).scalars().all()
            snapshots = [_snapshot_candidate(row) for row in rows]
    else:
        rows = (await db.execute(stmt)).scalars().all()
        snapshots = [_snapshot_candidate(row) for row in rows]
        if db.in_transaction() and not (db.new or db.dirty or db.deleted):
            await db.rollback()

    max_ai = (
        int(ai_calls_limit)
        if ai_calls_limit is not None
        else int(
            getattr(settings, "auto_discovery_max_ai_calls", AI_MAX_CALLS_PER_RUN)
            or AI_MAX_CALLS_PER_RUN
        )
    )

    # Фаза 2: сеть и LLM без открытой транзакции БД.
    evaluated: list[tuple[_CandidateSnapshot, dict[str, Any]]] = []
    for snap in snapshots:
        report["scanned"] += 1
        verdict = await asyncio.to_thread(
            evaluate_candidate,
            snap,  # type: ignore[arg-type]
            allow_ai=allow_ai and report["ai_calls"] < max_ai,
        )
        if str(verdict.get("decided_by") or "") == "auto:borderline_ai":
            report["ai_calls"] += 1
        if verdict.get("decision") == "check_http":
            url = str(snap.url or snap.identifier or "").strip()
            http_result = await _check_site_availability(url)
            if not http_result.get("ok"):
                verdict = {
                    "decision": "reject",
                    "decided_by": "auto:filter",
                    "reason": str(http_result.get("reason") or "http_unreachable"),
                }
            else:
                signals = http_result.get("signals") or {}
                # Пакет H: approve только при строгих маркерах МАИ (или кириллица
                # + учебные слова) — просто «русская страница» уже не повод.
                if signals.get("markers") or (signals.get("cyrillic") and signals.get("edu")):
                    verdict = {
                        "decision": "approve",
                        "decided_by": "auto:high_confidence"
                        if snap.score >= HIGH_CONFIDENCE_SCORE
                        else "auto:borderline_heuristic",
                        "reason": "http_200 + learning markers",
                    }
                else:
                    verdict = {
                        "decision": "reject",
                        "decided_by": "auto:filter",
                        "reason": "http_200_no_learning_markers",
                    }
        evaluated.append((snap, verdict))

    def _entry_from_snapshot(snap: _CandidateSnapshot, verdict: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": snap.id,
            "identifier": snap.identifier,
            "source_type": snap.source_type,
            "score": snap.score,
            "decision": verdict.get("decision"),
            "decided_by": verdict.get("decided_by"),
            "reason": verdict.get("reason"),
        }

    # Фаза 3: короткая запись БД (если не dry_run и есть решения approve/reject).
    entries: list[dict[str, Any]] = []
    if dry_run:
        entries = [_entry_from_snapshot(snap, verdict) for snap, verdict in evaluated]
    else:
        write_ids = [
            snap.id for snap, verdict in evaluated if verdict.get("decision") in {"approve", "reject"}
        ]
        if not write_ids:
            entries = [_entry_from_snapshot(snap, verdict) for snap, verdict in evaluated]
        else:
            write_stmt = (
                select(DiscoveredSource)
                .where(
                    DiscoveredSource.id.in_(write_ids),
                    DiscoveredSource.status == "candidate",
                )
                .with_for_update(skip_locked=True)
            )
            if db is None:
                async with SessionLocal() as write_db:
                    live_rows = (await write_db.execute(write_stmt)).scalars().all()
                    live_by_id = {int(row.id): row for row in live_rows}
                    for snap, verdict in evaluated:
                        if verdict.get("decision") not in {"approve", "reject"}:
                            entries.append(_entry_from_snapshot(snap, verdict))
                            continue
                        live_row = live_by_id.get(snap.id)
                        if live_row is None:
                            entries.append(
                                {
                                    "id": snap.id,
                                    "identifier": snap.identifier,
                                    "source_type": snap.source_type,
                                    "score": snap.score,
                                    "decision": "wait",
                                    "decided_by": "",
                                    "reason": "already_decided_concurrently",
                                }
                            )
                            continue
                        entries.append(await apply_candidate_decision(write_db, live_row, verdict))
                    await write_db.commit()
            else:
                live_rows = (await db.execute(write_stmt)).scalars().all()
                live_by_id = {int(row.id): row for row in live_rows}
                for snap, verdict in evaluated:
                    if verdict.get("decision") not in {"approve", "reject"}:
                        entries.append(_entry_from_snapshot(snap, verdict))
                        continue
                    live_row = live_by_id.get(snap.id)
                    if live_row is None:
                        entries.append(
                            {
                                "id": snap.id,
                                "identifier": snap.identifier,
                                "source_type": snap.source_type,
                                "score": snap.score,
                                "decision": "wait",
                                "decided_by": "",
                                "reason": "already_decided_concurrently",
                            }
                        )
                        continue
                    entries.append(await apply_candidate_decision(db, live_row, verdict))
                await db.commit()

    for entry in entries:
        decision = str(entry.get("decision") or "")
        if decision == "approve":
            report["approved"] += 1
        elif decision == "reject":
            report["rejected"] += 1
        else:
            report["waiting"] += 1
        report["items"].append(entry)
    return report


# --- Контур 2: перепроверка после реального сбора ----------------------------


def _normalize_source_url(value: Any) -> str:
    return str(value or "").strip().rstrip("/").lower()


@dataclass(slots=True)
class _WebSourceIndex:
    """Предзагруженный индекс `web_sources` для устранения N+1 в `post_check_auto_sources`."""

    github_source: WebSource | None
    telegram_rows: list[WebSource]
    web_rows: list[WebSource]


def _build_web_source_index(sources: Sequence[WebSource]) -> _WebSourceIndex:
    github_source: WebSource | None = None
    telegram_rows: list[WebSource] = []
    web_rows: list[WebSource] = []
    for row in sources:
        if github_source is None and str(row.adapter_name or "") == "github_mai":
            github_source = row
        if str(row.source_type or "") == "telegram":
            telegram_rows.append(row)
        else:
            web_rows.append(row)
    return _WebSourceIndex(
        github_source=github_source,
        telegram_rows=telegram_rows,
        web_rows=web_rows,
    )


def _match_web_source(index: _WebSourceIndex, item: DiscoveredSource) -> WebSource | None:
    """Точное сопоставление кандидата с предзагруженными `web_sources`."""
    kind = str(item.source_type or "").lower()
    identifier = str(item.identifier or "").strip()
    if kind == "github":
        return index.github_source
    if kind == "telegram":
        handle = identifier.lstrip("@").lower()
        for row in index.telegram_rows:
            ref = str(row.chat_ref or "").strip().lstrip("@").lower()
            if ref and handle and ref == handle:
                return row
            if identifier and identifier.lower() in str(row.name or "").lower():
                return row
        return None
    url = str(item.url or identifier or "").strip()
    target = _normalize_source_url(url)
    target_ident = _normalize_source_url(identifier)
    if not target and not target_ident:
        return None
    for row in index.web_rows:
        base = _normalize_source_url(row.base_url)
        if base and (base == target or (target_ident and base == target_ident)):
            return row
    host = (urlsplit(target or target_ident).hostname or "").lower()
    if host:
        candidate_name = f"Сайт: {host}"[:200]
        for row in index.web_rows:
            if str(row.name or "") == candidate_name:
                return row
    for row in index.web_rows:
        config = row.config_json if isinstance(row.config_json, dict) else {}
        seeds = {_normalize_source_url(seed) for seed in (config.get("seed_urls") or [])}
        if target and target in seeds:
            return row
    return None


async def _find_web_source(
    db: AsyncSession,
    item: DiscoveredSource,
    *,
    preloaded: _WebSourceIndex | None = None,
) -> WebSource | None:
    """Рабочий источник `web_sources`, соответствующий кандидату (Пакет H).

    При переданном `preloaded` работает полностью в памяти без SQL.
    """
    if preloaded is not None:
        return _match_web_source(preloaded, item)
    kind = str(item.source_type or "").lower()
    identifier = str(item.identifier or "").strip()
    if kind == "github":
        return (
            await db.execute(
                select(WebSource).where(WebSource.adapter_name == "github_mai").limit(1)
            )
        ).scalars().first()
    if kind == "telegram":
        rows = (
            await db.execute(select(WebSource).where(WebSource.source_type == "telegram"))
        ).scalars().all()
        return _match_web_source(_build_web_source_index(rows), item)
    url = str(item.url or identifier or "").strip()
    target = _normalize_source_url(url)
    target_ident = _normalize_source_url(identifier)
    if not target and not target_ident:
        return None
    rows = (
        await db.execute(select(WebSource).where(WebSource.source_type != "telegram"))
    ).scalars().all()
    return _match_web_source(_build_web_source_index(rows), item)


_OUTCOME_SQL = (
    "SELECT count(*) AS items, "
    "count(*) FILTER (WHERE q.moderation_status = 'rejected') AS rejected, "
    "count(*) FILTER (WHERE m.id IS NOT NULL AND m.moderation_status = 'approved') "
    "  AS approved_materials, "
    "count(*) FILTER (WHERE m.id IS NOT NULL AND m.moderation_status = 'rejected') "
    "  AS rejected_materials "
    "FROM scraped_items_queue q "
    "LEFT JOIN materials m ON m.id = q.material_id "
    "WHERE {where}"
)

_BATCH_SOURCE_OUTCOME_SQL = (
    "SELECT q.source_id AS source_id, "
    "count(*) AS items, "
    "count(*) FILTER (WHERE q.moderation_status = 'rejected') AS rejected, "
    "count(*) FILTER (WHERE m.id IS NOT NULL AND m.moderation_status = 'approved') "
    "  AS approved_materials, "
    "count(*) FILTER (WHERE m.id IS NOT NULL AND m.moderation_status = 'rejected') "
    "  AS rejected_materials "
    "FROM scraped_items_queue q "
    "LEFT JOIN materials m ON m.id = q.material_id "
    "WHERE q.source_id = ANY(:sids) "
    "GROUP BY q.source_id"
)

_BATCH_GITHUB_ITEMS_SQL = (
    "SELECT lower(coalesce(q.file_url, '')) AS file_url, "
    "lower(coalesce(q.url, '')) AS url, "
    "q.moderation_status AS q_status, "
    "m.id AS m_id, "
    "m.moderation_status AS m_status "
    "FROM scraped_items_queue q "
    "LEFT JOIN materials m ON m.id = q.material_id "
    "WHERE lower(coalesce(q.file_url, '')) LIKE ANY(:patterns) "
    "   OR lower(coalesce(q.url, '')) LIKE ANY(:patterns)"
)


async def _source_outcome_stats(
    db: AsyncSession, item: DiscoveredSource, source: WebSource | None
) -> dict[str, int]:
    """Сколько элементов источника принято/отсеяно и сколько было прогонов."""
    stats = {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0}
    kind = str(item.source_type or "").lower()
    if source is not None and kind in {"website", "cloud_folder", "telegram"}:
        runs = (
            await db.execute(
                select(func.count()).select_from(CrawlRun).where(CrawlRun.source_id == source.id)
            )
        ).scalar_one()
        stats["runs"] = int(runs or 0)
    if kind == "github":
        repo = str(item.identifier or "").strip().lower()
        if not repo:
            return stats
        row = (
            await db.execute(
                text(
                    _OUTCOME_SQL.format(
                        where=(
                            "lower(coalesce(q.file_url, '')) LIKE :pat "
                            "OR lower(coalesce(q.url, '')) LIKE :pat"
                        )
                    )
                ),
                {"pat": f"%{repo}%"},
            )
        ).mappings().one()
    else:
        if source is None:
            return stats
        row = (
            await db.execute(
                text(_OUTCOME_SQL.format(where="q.source_id = :sid")),
                {"sid": int(source.id)},
            )
        ).mappings().one()
    stats["items"] = int(row["items"] or 0)
    stats["approved_materials"] = int(row["approved_materials"] or 0)
    stats["rejected"] = int(row["rejected"] or 0) + int(row["rejected_materials"] or 0)
    return stats


def post_check_verdict(stats: dict[str, int]) -> tuple[str, str]:
    """`ok` | `wait` | `fail` по статистике реальных прогонов источника."""
    runs = int(stats.get("runs") or 0)
    items = int(stats.get("items") or 0)
    approved = int(stats.get("approved_materials") or 0)
    rejected = int(stats.get("rejected") or 0)
    decided = max(items, approved + rejected)
    if runs < 2 and items < 3:
        return "wait", "too_early"
    if approved == 0:
        return "fail", f"no_approved_materials (runs={runs}, items={items}, rejected={rejected})"
    if decided >= 5 and (rejected / max(1, decided)) > REJECT_RATIO_LIMIT:
        return "fail", f"rejected_ratio={rejected}/{decided} (runs={runs}, approved={approved})"
    return "ok", f"approved={approved}, rejected={rejected}, runs={runs}"


async def _disable_auto_source(
    db: AsyncSession, item: DiscoveredSource, source: WebSource | None
) -> dict[str, Any]:
    """Отключает мусорный источник: `auto:post_check_failed`."""
    now = datetime.now(timezone.utc)
    detail: dict[str, Any] = {"identifier": str(item.identifier or "")}
    kind = str(item.source_type or "").lower()
    if kind == "github" and source is not None:
        config = dict(source.config_json or {})
        repos = [str(repo) for repo in (config.get("seed_repos") or [])]
        remaining = [repo for repo in repos if repo.lower() != str(item.identifier).lower()]
        if len(remaining) != len(repos):
            config["seed_repos"] = remaining
            source.config_json = config
            detail["removed_repo"] = str(item.identifier)
    elif kind == "telegram":
        identifier = str(item.identifier or "").strip()
        if identifier.startswith("@"):
            detail["removed_from_yaml"] = bool(
                source_commands.remove_handle_from_channels_yaml(
                    source_commands.tg_channels_path(), identifier
                )
            )
        else:
            detail["removed_from_chats"] = bool(
                source_commands.remove_chat_id_from_file(
                    source_commands.tg_chats_path(), identifier
                )
            )
        if source is not None:
            source.is_active = False
    elif source is not None:
        source.is_active = False
        detail["deactivated_source_id"] = int(source.id)
    item.status = "rejected"
    item.decided_by = "auto:post_check_failed"
    item.decided_at = now
    return detail


async def _batch_outcome_stats(
    db: AsyncSession,
    pairs: Sequence[tuple[DiscoveredSource, WebSource | None]],
) -> dict[int, dict[str, int]]:
    """Батчевый расчёт статистики прогонов и очереди (W1-02 / P2-05, без N+1)."""
    result: dict[int, dict[str, int]] = {
        int(item.id): {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0}
        for item, _ in pairs
    }
    non_gh_sids = sorted(
        {
            int(source.id)
            for item, source in pairs
            if source is not None and str(item.source_type or "").lower() != "github"
        }
    )
    github_repos = sorted(
        {
            str(item.identifier or "").strip().lower()
            for item, _ in pairs
            if str(item.source_type or "").lower() == "github"
            and str(item.identifier or "").strip()
        }
    )

    runs_by_sid: dict[int, int] = {}
    items_by_sid: dict[int, dict[str, int]] = {}
    if non_gh_sids:
        run_rows = (
            await db.execute(
                select(CrawlRun.source_id, func.count())
                .where(CrawlRun.source_id.in_(non_gh_sids))
                .group_by(CrawlRun.source_id)
            )
        ).all()
        runs_by_sid = {int(sid): int(cnt or 0) for sid, cnt in run_rows}

        q_rows = (
            await db.execute(text(_BATCH_SOURCE_OUTCOME_SQL), {"sids": non_gh_sids})
        ).mappings().all()
        for row in q_rows:
            sid = int(row["source_id"])
            items_by_sid[sid] = {
                "items": int(row["items"] or 0),
                "approved_materials": int(row["approved_materials"] or 0),
                "rejected": int(row["rejected"] or 0) + int(row["rejected_materials"] or 0),
            }

    gh_stats: dict[str, dict[str, int]] = {
        repo: {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0}
        for repo in github_repos
    }
    if github_repos:
        patterns = [f"%{repo}%" for repo in github_repos]
        gh_rows = (
            await db.execute(text(_BATCH_GITHUB_ITEMS_SQL), {"patterns": patterns})
        ).mappings().all()
        for row in gh_rows:
            file_url = str(row["file_url"] or "")
            url = str(row["url"] or "")
            q_rejected = str(row["q_status"] or "") == "rejected"
            has_material = row["m_id"] is not None
            m_status = str(row["m_status"] or "")
            m_approved = has_material and m_status == "approved"
            m_rejected = has_material and m_status == "rejected"
            for repo in github_repos:
                if repo in file_url or repo in url:
                    bucket = gh_stats[repo]
                    bucket["items"] += 1
                    if m_approved:
                        bucket["approved_materials"] += 1
                    if q_rejected:
                        bucket["rejected"] += 1
                    if m_rejected:
                        bucket["rejected"] += 1

    for item, source in pairs:
        kind = str(item.source_type or "").lower()
        target = result[int(item.id)]
        if kind == "github":
            repo = str(item.identifier or "").strip().lower()
            if repo in gh_stats:
                target.update(gh_stats[repo])
        elif source is not None:
            sid = int(source.id)
            target["runs"] = runs_by_sid.get(sid, 0)
            if sid in items_by_sid:
                target.update(items_by_sid[sid])
    return result


async def post_check_auto_sources(
    db: AsyncSession, *, dry_run: bool = False, limit: int = 100
) -> dict[str, Any]:
    """Контур 2: отключает автодобавленные источники, давшие только мусор."""
    report: dict[str, Any] = {
        "skipped": False,
        "dry_run": bool(dry_run),
        "checked": 0,
        "disabled": 0,
        "items": [],
    }
    if not is_autopilot_enabled():
        report["skipped"] = True
        report["reason"] = "autopilot_disabled"
        return report
    rows = (
        await db.execute(
            select(DiscoveredSource)
            .where(
                DiscoveredSource.status == "approved",
                DiscoveredSource.decided_by.like("auto:%"),
            )
            .order_by(DiscoveredSource.id.asc())
            .limit(max(1, int(limit)))
        )
    ).scalars().all()
    if not rows:
        return report

    # Предзагружаем все `web_sources` один раз и считаем статистику батчами (без N+1).
    all_sources = (await db.execute(select(WebSource))).scalars().all()
    source_index = _build_web_source_index(all_sources)
    pairs = [(item, _match_web_source(source_index, item)) for item in rows]
    stats_by_id = await _batch_outcome_stats(db, pairs)

    for item, source in pairs:
        report["checked"] += 1
        stats = stats_by_id.get(
            int(item.id),
            {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0},
        )
        verdict, reason = post_check_verdict(stats)
        entry: dict[str, Any] = {
            "id": int(item.id),
            "identifier": str(item.identifier or ""),
            "source_type": str(item.source_type or ""),
            "verdict": verdict,
            "reason": reason,
            **{key: int(value) for key, value in stats.items()},
        }
        if verdict == "fail":
            report["disabled"] += 1
            entry["decision"] = "disable"
            if not dry_run:
                entry["detail"] = await _disable_auto_source(db, item, source)
        report["items"].append(entry)
    if not dry_run:
        await db.commit()
    return report


async def run_cycle(*, dry_run: bool = False) -> dict[str, Any]:
    """Полный цикл автопилота: решения по кандидатам + post-check."""
    from ..db import SessionLocal

    decide_report = await run_auto_decide(None, dry_run=dry_run)
    async with SessionLocal() as db:
        post_check_report = await post_check_auto_sources(db, dry_run=dry_run)
    return {"auto_decide": decide_report, "post_check": post_check_report}


__all__ = [
    "AI_MAX_CALLS_PER_RUN",
    "HIGH_CONFIDENCE_SCORE",
    "apply_candidate_decision",
    "candidate_signals",
    "candidate_text",
    "evaluate_candidate",
    "is_autopilot_enabled",
    "post_check_auto_sources",
    "post_check_verdict",
    "run_auto_decide",
    "run_cycle",
]
