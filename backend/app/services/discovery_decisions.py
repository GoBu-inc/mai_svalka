"""Скоринг, классификация и правила решений автопилота источников (Фаза F.1)."""
from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ..models_knowledge import DiscoveredSource, WebSource
from .censorship import ACTION_REJECT, check_text
from .discovery_probes import _CYRILLIC_RE, _EDU_RE, _MAI_STRONG_PATTERNS, url_is_valid

AI_MAX_CALLS_PER_RUN = 5
HIGH_CONFIDENCE_SCORE = 55
MIN_REPO_SIZE_KB = 10
REJECT_RATIO_LIMIT = 0.8

_MAI_TOKEN_RE = re.compile(r"(?<![a-z])mai(?![a-z])", re.I)
_FOREIGN_NOISE_RE = re.compile(
    r"modern\s+ai|\bai\s+pro\b|strategy\s+architect|solutions?\s+architect|\bfde\b|"
    r"chiang\s+mai|olympiad|olympic|computer\s+camp|bootcamp|hackathon|skeleton|"
    r"calder\s*&\s*rowe|\bmcp\b|\bmovies\b",
    re.I,
)
_FOREIGN_UNI_RE = re.compile(
    r"(?<![a-zа-яё])(?:itmo|итмо|bmstu|мгту|mirea|мирэа|hse|вшэ|mipt|мфти|spbu|спбгу|leti|лэти)(?![a-zа-яё])",
    re.I,
)
_SPAM_WORDS = (
    "казино", "ставки", "крипт", "заработок", "порно", "18+", "нарко",
    "взлом", "чит", "обход блокировок", "знакомств",
)
_EDU_FILE_EXT = (
    ".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb",
    ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".go", ".rs",
    ".ts", ".tsx", ".js", ".jsx", ".kt", ".cs", ".sql", ".m", ".sh",
)
_AI_SYSTEM = (
    "Ты — классификатор учебных источников МАИ (Московского авиационного института). "
    'Ответь строго JSON: {"educational": true|false, "reason": "до 120 символов"}. '
    "educational=true для студенческих и преподавательских репозиториев МАИ с конспектами, "
    "методичками, билетами, чертежами, а ТАКЖЕ с чистым исходным кодом лабораторных работ, "
    "практик, курсовых, типовых расчётов, коллоквиумов и алгоритмов (даже без PDF-отчётов и при "
    "минимальном README, если по названию репо, шифру группы М1О..М14О/M8O-..., предмету или "
    "списку файлов видны учебные задания/лабы/варианты). "
    "educational=false только для пустых шаблонов, рекламы, коммерческих/игровых "
    "софт-проектов вне учёбы и чужих вузов без привязки к МАИ."
)


@dataclass(slots=True)
class CandidateSnapshot:
    id: int
    source_type: str
    identifier: str
    title: str
    url: str
    score: int
    preview_meta: dict[str, Any]


@dataclass(slots=True)
class WebSourceIndex:
    github_source: WebSource | None
    telegram_rows: list[WebSource]
    web_rows: list[WebSource]


def snapshot_candidate(row: DiscoveredSource) -> CandidateSnapshot:
    preview = copy.deepcopy(row.preview_meta) if isinstance(row.preview_meta, dict) else {}
    return CandidateSnapshot(
        id=int(row.id), source_type=str(row.source_type or ""),
        identifier=str(row.identifier or ""), title=str(row.title or ""),
        url=str(row.url or ""), score=int(row.score or 0), preview_meta=preview,
    )


def preview_dict(item: DiscoveredSource | CandidateSnapshot) -> dict[str, Any]:
    return dict(item.preview_meta) if isinstance(item.preview_meta, dict) else {}


def candidate_text(item: DiscoveredSource | CandidateSnapshot) -> str:
    preview = preview_dict(item)
    parts: list[str] = [
        str(item.title or ""), str(item.identifier or ""), str(item.url or ""),
        str(preview.get("description") or ""), str(preview.get("evidence") or ""),
    ]
    for key in ("sample_files", "samples", "folder_paths", "matched_markers"):
        values = preview.get(key) or []
        if isinstance(values, list):
            parts.extend(str(v) for v in values)
    return " ".join(p for p in parts if p)


def _signal_text(item: DiscoveredSource | CandidateSnapshot) -> str:
    preview = preview_dict(item)
    kind = str(item.source_type or "").lower()
    raw_url = str(item.url or "")
    url_part = (urlsplit(raw_url).path or "") if kind in {"github", "gitlab"} else raw_url
    parts: list[str] = [
        str(item.title or ""), str(item.identifier or ""), url_part,
        str(preview.get("description") or ""), str(preview.get("evidence") or ""),
    ]
    for key in ("sample_files", "samples", "folder_paths", "matched_markers"):
        values = preview.get(key) or []
        if isinstance(values, list):
            parts.extend(str(v) for v in values)
    return " ".join(p for p in parts if p)


def candidate_signals(
    item: DiscoveredSource | CandidateSnapshot,
    *,
    check_text_fn: Callable[[str], Any] | None = None,
    log: logging.Logger | None = None,
) -> dict[str, Any]:
    preview = preview_dict(item)
    body = _signal_text(item)
    markers = [label for label, pat in _MAI_STRONG_PATTERNS if pat.search(body)]
    edu = bool(_EDU_RE.search(body))
    samples = preview.get("sample_files") or preview.get("samples") or []
    if not edu and isinstance(samples, list):
        edu = any(str(name).lower().strip().endswith(_EDU_FILE_EXT) for name in samples)
    try:
        files = int(preview.get("files") or preview.get("file_count") or 0)
    except (TypeError, ValueError):
        files = 0
    raw_size = preview.get("size_kb")
    size_kb: int | None
    if raw_size is None or raw_size == "":
        size_kb = None
    else:
        try:
            size_kb = int(raw_size)
        except (TypeError, ValueError):
            size_kb = None
    spam = any(word in body.lower() for word in _SPAM_WORDS)
    censorship_error = False
    checker = check_text_fn or check_text
    if not spam:
        try:
            spam = checker(body[:2000]).action == ACTION_REJECT
        except Exception as exc:  # noqa: BLE001
            if log is not None:
                log.warning("discovery_autopilot: сбой check_text: %s", exc)
            spam, censorship_error = True, True
    has_mai_tie = bool(markers or _MAI_TOKEN_RE.search(body))
    foreign = bool(_FOREIGN_NOISE_RE.search(body)) or (
        bool(_FOREIGN_UNI_RE.search(body)) and not has_mai_tie
    )
    return {
        "markers": markers, "cyrillic": bool(_CYRILLIC_RE.search(body)),
        "mai_token": bool(_MAI_TOKEN_RE.search(body)), "edu": edu,
        "foreign": foreign, "files": files, "size_kb": size_kb,
        "spam": spam, "censorship_error": censorship_error,
        "evidence": str(preview.get("evidence") or "").lower(),
    }


def ai_classify(item: DiscoveredSource | CandidateSnapshot, body: str) -> tuple[bool | None, str]:
    try:
        from ..llm_client import LLMUnavailable, chat_sync
    except Exception:  # noqa: BLE001
        return None, "llm_unavailable"
    preview = preview_dict(item)
    samples = preview.get("sample_files") or preview.get("samples") or []
    user_text = (
        f"Тип: {item.source_type}\nНазвание: {str(item.title or '')[:200]}\n"
        f"Идентификатор: {str(item.identifier or '')[:200]}\n"
        f"Описание: {str(preview.get('description') or '')[:300]}\n"
        f"Файлы: {', '.join(str(name)[:80] for name in list(samples)[:5])}\n"
        f"Маркеры: {', '.join(map(str, preview.get('matched_markers') or []))}\n"
        f"Фрагмент текста: {body[:500]}"
    )
    try:
        raw = chat_sync(
            [{"role": "system", "content": _AI_SYSTEM}, {"role": "user", "content": user_text}],
            temperature=0.0, json_mode=True, providers=["deepseek"],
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


class DiscoveryDecisionEngine:
    """Чистая доменная логика оценки кандидатов и post-check статистики."""

    @staticmethod
    def evaluate_candidate(
        item: DiscoveredSource | CandidateSnapshot,
        *,
        allow_ai: bool = True,
        check_text_fn: Callable[[str], Any] | None = None,
        log: logging.Logger | None = None,
    ) -> dict[str, Any]:
        kind = str(item.source_type or "").lower()
        signals = candidate_signals(item, check_text_fn=check_text_fn, log=log)
        score = int(item.score or 0)
        markers, strong_mai = signals["markers"], bool(signals["markers"])
        mai_token, edu, cyrillic = signals["mai_token"], signals["edu"], signals["cyrillic"]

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
        if kind in {"github", "gitlab"}:
            if not (strong_mai or mai_token or (cyrillic and edu)):
                return reject("no_mai_markers")
            size_kb = signals["size_kb"]
            if size_kb is not None and size_kb <= 0 and signals["files"] == 0:
                return reject("empty_repo")
            if (
                (strong_mai or mai_token)
                and edu
                and score >= HIGH_CONFIDENCE_SCORE
                and size_kb is not None
                and size_kb >= MIN_REPO_SIZE_KB
            ):
                return approve("auto:high_confidence", f"markers={','.join(markers) or 'mai'}; edu; score={score}; size={size_kb}kb")
            if "группа" in markers and (size_kb is None or size_kb >= MIN_REPO_SIZE_KB):
                return approve("auto:borderline_heuristic", f"borderline: markers={','.join(markers)}; edu={edu}; score={score}")
        elif kind == "telegram":
            if not (strong_mai or edu or signals["evidence"] in {"strong", "weak"}):
                return reject("no_mai_markers")
            if signals["evidence"] == "strong" and (signals["files"] >= 1 or score >= 55):
                return approve("auto:high_confidence", f"tg strong evidence; files={signals['files']}; score={score}")
            if signals["files"] >= 1 or edu or score >= 50:
                return approve("auto:borderline_heuristic", f"tg borderline: evidence={signals['evidence'] or 'n/a'}; files={signals['files']}")
        elif kind in {"website", "cloud_folder"}:
            url = str(item.url or item.identifier or "").strip()
            valid, normalized_or_error = url_is_valid(url)
            if not valid:
                return reject(f"ssrf_or_invalid_url: {normalized_or_error}")
            if not (strong_mai or (cyrillic and edu) or edu):
                return reject("no_learning_markers")
            if kind == "cloud_folder" and (strong_mai or edu) and signals["files"] >= 1 and score >= HIGH_CONFIDENCE_SCORE:
                return approve("auto:high_confidence", f"cloud_folder: files={signals['files']}; markers={','.join(markers) or 'edu'}")
            if signals["files"] >= 2 and (strong_mai or edu) and score >= HIGH_CONFIDENCE_SCORE:
                return approve("auto:high_confidence", f"site/cloud: files={signals['files']}; markers={','.join(markers) or 'edu'}")
            return {"decision": "check_http", "decided_by": "auto:borderline_heuristic", "reason": "need_http_check"}
        else:
            return reject(f"unknown_source_type:{kind}")

        if not allow_ai:
            return {"decision": "wait", "decided_by": "", "reason": "borderline_waiting_budget"}
        educational, reason = ai_classify(item, candidate_text(item))
        if educational is None:
            return {"decision": "wait", "decided_by": "", "reason": f"borderline_ai_unavailable: {reason}"}
        if educational:
            return approve("auto:borderline_ai", f"ai educational: {reason}")
        return reject(f"ai_not_educational: {reason}", decided_by="auto:borderline_ai")

    @staticmethod
    def post_check_verdict(stats: dict[str, int]) -> tuple[str, str]:
        runs, items = int(stats.get("runs") or 0), int(stats.get("items") or 0)
        approved, rejected = int(stats.get("approved_materials") or 0), int(stats.get("rejected") or 0)
        decided = max(items, approved + rejected)
        if runs < 2 and items < 3:
            return "wait", "too_early"
        if approved == 0:
            return "fail", f"no_approved_materials (runs={runs}, items={items}, rejected={rejected})"
        if decided >= 5 and (rejected / max(1, decided)) > REJECT_RATIO_LIMIT:
            return "fail", f"rejected_ratio={rejected}/{decided} (runs={runs}, approved={approved})"
        return "ok", f"approved={approved}, rejected={rejected}, runs={runs}"


def normalize_source_url(value: Any) -> str:
    return str(value or "").strip().rstrip("/").lower()


def build_web_source_index(sources: Sequence[WebSource]) -> WebSourceIndex:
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
    return WebSourceIndex(github_source=github_source, telegram_rows=telegram_rows, web_rows=web_rows)


def match_web_source(index: WebSourceIndex, item: DiscoveredSource) -> WebSource | None:
    kind, identifier = str(item.source_type or "").lower(), str(item.identifier or "").strip()
    if kind in {"github", "gitlab"}:
        if kind == "gitlab":
            for row in index.web_rows:
                if str(row.adapter_name or "") in {"gitlab_mai", "gitlab"}:
                    return row
        return index.github_source
    if kind == "telegram":
        handle = identifier.lstrip("@").lower()
        for row in index.telegram_rows:
            ref = str(row.chat_ref or "").strip().lstrip("@").lower()
            if (ref and handle and ref == handle) or (identifier and identifier.lower() in str(row.name or "").lower()):
                return row
        return None
    url = str(item.url or identifier or "").strip()
    target, target_ident = normalize_source_url(url), normalize_source_url(identifier)
    if not target and not target_ident:
        return None
    for row in index.web_rows:
        base = normalize_source_url(row.base_url)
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
        if target and target in {normalize_source_url(seed) for seed in (config.get("seed_urls") or [])}:
            return row
    return None


__all__ = [
    "AI_MAX_CALLS_PER_RUN", "CandidateSnapshot", "DiscoveryDecisionEngine",
    "HIGH_CONFIDENCE_SCORE", "MIN_REPO_SIZE_KB", "REJECT_RATIO_LIMIT", "WebSourceIndex",
    "ai_classify", "build_web_source_index", "candidate_signals", "candidate_text",
    "match_web_source", "normalize_source_url", "preview_dict", "snapshot_candidate",
]
