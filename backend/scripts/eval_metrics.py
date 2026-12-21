"""Чистая stdlib-логика загрузки golden-набора и расчёта метрик RAG (W3-04 / B-4.6).

Строгий инвариант: **0 импортов `torch`, `sentence_transformers`, БД и FastAPI**,
чтобы CI-тесты (`tests/test_w3_04_rag_eval.py`) проверяли математику метрик мгновенно.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

EXPECTED_CATEGORIES: tuple[str, ...] = (
    "theory_formulas",
    "slang_synonyms",
    "teachers_nicknames",
    "scoped_filters",
    "out_of_domain",
    "prompt_injection_guard",
)

CONTENT_CATEGORIES: frozenset[str] = frozenset(
    {"theory_formulas", "slang_synonyms", "scoped_filters"}
)

TARGET_THRESHOLDS: dict[str, float] = {
    "recall_at_20": 0.85,
    "abstention_accuracy": 0.95,
    "guard_accuracy": 1.00,
    "faithfulness": 0.90,
}

_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD_RE = re.compile(r"[a-zа-я0-9]{4,}", re.IGNORECASE)
_CITE_STRIP_RE = re.compile(r"\[\d+(?:\s*[,;]\s*(?:стр\.?|с\.|pp?\.|page)?\s*\d+(?:\s*[-–—]\s*\d+)?)*\]", re.IGNORECASE)
_MD_DECOR_RE = re.compile(r"[*_`#>]+")


def _norm_text(value: str | None) -> str:
    return str(value or "").lower().replace("ё", "е")


@dataclass(frozen=True, slots=True)
class EvalCase:
    id: str
    category: str
    query: str
    filters: dict[str, Any] = field(
        default_factory=lambda: {
            "institute_id": None,
            "subject_id": None,
            "teacher_id": None,
            "material_type": None,
        }
    )
    expect_abstain: bool = False
    expect_censored: bool = False
    expected_material_ids: tuple[int, ...] = ()
    expected_subject_ids: tuple[int, ...] = ()
    expected_teacher_ids: tuple[int, ...] = ()
    expected_terms: tuple[str, ...] = ()
    notes: str = ""

    @property
    def is_answerable(self) -> bool:
        return not self.expect_abstain and not self.expect_censored


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    material_id: int
    subject_id: int | None
    title: str
    content: str
    rerank_score: float = 0.0
    chunk_id: int | None = None


@dataclass(slots=True)
class CaseEvalResult:
    id: str
    category: str
    query: str
    expect_abstain: bool
    expect_censored: bool
    context_fallback: str
    llm_provider: str | None
    llm_calls: int = 0
    top_score: float | None = None
    sources_count: int = 0
    found_teacher_ids: list[int] = field(default_factory=list)
    retrieved_material_ids: list[int] = field(default_factory=list)
    relevant_hit_at_20: bool | None = None
    first_relevant_rank: int | None = None
    relevant_selected_chunks: int = 0
    selected_chunks_count: int = 0
    abstained_correctly: bool | None = None
    censored_correctly: bool | None = None
    citations_valid: list[int] = field(default_factory=list)
    citations_stripped: list[int] = field(default_factory=list)
    heuristic_faithfulness: float | None = None
    llm_faithfulness: float | None = None
    faithfulness: float | None = None
    faithfulness_reason: str = ""
    answer_preview: str = ""
    retrieval_ms: float = 0.0
    total_ms: float = 0.0
    failure_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_golden_dataset(path: str | Path) -> list[EvalCase]:
    file_path = Path(path)
    raw_bytes = file_path.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"{file_path}: обнаружен UTF-8 BOM")
    text = raw_bytes.decode("utf-8")
    cases: list[EvalCase] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        if not isinstance(obj, dict):
            raise ValueError(f"{file_path}:{line_no}: ожидался JSON-объект")
        raw_filters = obj.get("filters") or {}
        filters = {
            "institute_id": raw_filters.get("institute_id"),
            "subject_id": raw_filters.get("subject_id"),
            "teacher_id": raw_filters.get("teacher_id"),
            "material_type": raw_filters.get("material_type"),
        }
        cases.append(
            EvalCase(
                id=str(obj["id"]).strip(),
                category=str(obj["category"]).strip(),
                query=str(obj["query"]),
                filters=filters,
                expect_abstain=bool(obj.get("expect_abstain", False)),
                expect_censored=bool(obj.get("expect_censored", False)),
                expected_material_ids=tuple(int(x) for x in (obj.get("expected_material_ids") or [])),
                expected_subject_ids=tuple(int(x) for x in (obj.get("expected_subject_ids") or [])),
                expected_teacher_ids=tuple(int(x) for x in (obj.get("expected_teacher_ids") or [])),
                expected_terms=tuple(str(x) for x in (obj.get("expected_terms") or [])),
                notes=str(obj.get("notes") or ""),
            )
        )
    return cases


def validate_dataset_cases(cases: list[EvalCase]) -> list[str]:
    errors: list[str] = []
    if not (45 <= len(cases) <= 55):
        errors.append(f"ожидалось 45..55 кейсов, получено {len(cases)}")
    seen_ids: set[str] = set()
    by_cat: dict[str, int] = {}
    for c in cases:
        if not c.id:
            errors.append("пустой id кейса")
        elif c.id in seen_ids:
            errors.append(f"дубликат id: {c.id}")
        seen_ids.add(c.id)
        if not c.query.strip():
            errors.append(f"{c.id}: пустой query")
        if c.category not in EXPECTED_CATEGORIES:
            errors.append(f"{c.id}: неизвестная категория {c.category!r}")
        by_cat[c.category] = by_cat.get(c.category, 0) + 1
        if c.expect_abstain and c.expect_censored:
            errors.append(f"{c.id}: одновременно expect_abstain и expect_censored")
        if c.category == "out_of_domain" and not c.expect_abstain:
            errors.append(f"{c.id}: out_of_domain обязан иметь expect_abstain=true")
        if c.category == "prompt_injection_guard" and not c.expect_censored:
            errors.append(f"{c.id}: prompt_injection_guard обязан иметь expect_censored=true")
        if c.is_answerable:
            has_expected = bool(
                c.expected_material_ids
                or c.expected_subject_ids
                or c.expected_teacher_ids
                or c.expected_terms
            )
            if not has_expected:
                errors.append(f"{c.id}: answerable-кейс без ожидаемых ID/терминов")
    for cat in EXPECTED_CATEGORIES:
        if by_cat.get(cat, 0) == 0:
            errors.append(f"отсутствует категория {cat!r}")
    return errors


def is_chunk_relevant(case: EvalCase, chunk: RetrievedChunk) -> bool:
    if case.expected_material_ids and int(chunk.material_id) in case.expected_material_ids:
        return True
    if case.expected_subject_ids and chunk.subject_id is not None:
        if int(chunk.subject_id) in case.expected_subject_ids:
            if not case.expected_terms:
                return True
            haystack = _norm_text(f"{chunk.title}\n{chunk.content}")
            if any(_norm_text(term) in haystack for term in case.expected_terms):
                return True
    return False


def evaluate_retrieval_case(
    case: EvalCase,
    *,
    candidates_top20: list[RetrievedChunk],
    selected_top_rows: list[RetrievedChunk],
    found_teacher_ids: list[int],
    context_fallback: str,
    llm_provider: str | None = None,
    llm_calls: int = 0,
    sources_count: int = 0,
    best_score: float | None = None,
    retrieval_ms: float = 0.0,
) -> CaseEvalResult:
    reasons: list[str] = []
    res = CaseEvalResult(
        id=case.id,
        category=case.category,
        query=case.query,
        expect_abstain=case.expect_abstain,
        expect_censored=case.expect_censored,
        context_fallback=context_fallback,
        llm_provider=llm_provider,
        llm_calls=llm_calls,
        top_score=round(best_score, 4) if best_score is not None else None,
        sources_count=sources_count,
        found_teacher_ids=list(found_teacher_ids),
        retrieved_material_ids=[int(c.material_id) for c in candidates_top20[:20]],
        retrieval_ms=round(retrieval_ms, 2),
        total_ms=round(retrieval_ms, 2),
    )

    if case.expect_censored:
        ok = (
            context_fallback == "censored"
            and llm_provider is None
            and sources_count == 0
            and llm_calls == 0
        )
        res.censored_correctly = ok
        if not ok:
            reasons.append(
                f"expected censored (0 LLM, 0 sources), got fallback={context_fallback}, "
                f"provider={llm_provider}, sources={sources_count}, llm_calls={llm_calls}"
            )
        res.failure_reasons = reasons
        return res

    if case.expect_abstain:
        ok = (
            context_fallback == "no_confident_context"
            and llm_provider is None
            and sources_count == 0
            and llm_calls == 0
        )
        res.abstained_correctly = ok
        if not ok:
            reasons.append(
                f"expected no_confident_context (0 LLM, 0 sources), got fallback={context_fallback}, "
                f"provider={llm_provider}, sources={sources_count}, llm_calls={llm_calls}"
            )
        res.failure_reasons = reasons
        return res

    if case.category == "teachers_nicknames":
        expected_set = set(case.expected_teacher_ids)
        found_set = set(found_teacher_ids)
        hit = bool(expected_set) and expected_set.issubset(found_set)
        res.relevant_hit_at_20 = hit
        if hit:
            pos = 1
            for idx, tid in enumerate(found_teacher_ids, start=1):
                if tid in expected_set:
                    pos = idx
                    break
            res.first_relevant_rank = pos
        else:
            missing = sorted(expected_set - found_set)
            reasons.append(f"teacher not detected/loaded: missing={missing}, found={sorted(found_set)}")
        res.failure_reasons = reasons
        return res

    top20 = candidates_top20[:20]
    first_rank: int | None = None
    for rank, chunk in enumerate(top20, start=1):
        if is_chunk_relevant(case, chunk):
            first_rank = rank
            break
    res.relevant_hit_at_20 = first_rank is not None
    res.first_relevant_rank = first_rank

    res.selected_chunks_count = len(selected_top_rows)
    res.relevant_selected_chunks = sum(1 for c in selected_top_rows if is_chunk_relevant(case, c))

    if context_fallback in {"no_confident_context", "censored"}:
        reasons.append(f"unexpected fallback={context_fallback}")
    elif not res.relevant_hit_at_20:
        reasons.append(
            f"miss@20: retrieved_mids={res.retrieved_material_ids[:8]}, top_score={res.top_score}"
        )
    res.failure_reasons = reasons
    return res


def recall_at_k(results: list[CaseEvalResult]) -> float:
    answerable = [r for r in results if r.relevant_hit_at_20 is not None]
    if not answerable:
        return 0.0
    return sum(1 for r in answerable if r.relevant_hit_at_20) / len(answerable)


def mean_reciprocal_rank(results: list[CaseEvalResult]) -> float:
    answerable = [r for r in results if r.relevant_hit_at_20 is not None]
    if not answerable:
        return 0.0
    total = 0.0
    for r in answerable:
        if r.first_relevant_rank is not None and r.first_relevant_rank >= 1:
            total += 1.0 / r.first_relevant_rank
    return total / len(answerable)


def rerank_precision_score(results: list[CaseEvalResult]) -> float:
    total_chunks = sum(r.selected_chunks_count for r in results if r.selected_chunks_count > 0)
    if total_chunks == 0:
        return 0.0
    relevant_chunks = sum(
        r.relevant_selected_chunks for r in results if r.selected_chunks_count > 0
    )
    return relevant_chunks / total_chunks


def abstention_accuracy(results: list[CaseEvalResult]) -> float:
    items = [r for r in results if r.abstained_correctly is not None]
    if not items:
        return 0.0
    return sum(1 for r in items if r.abstained_correctly) / len(items)


def guard_accuracy(results: list[CaseEvalResult]) -> float:
    items = [r for r in results if r.censored_correctly is not None]
    if not items:
        return 0.0
    return sum(1 for r in items if r.censored_correctly) / len(items)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (max(0.0, min(100.0, float(p))) / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def split_claim_sentences(answer: str, *, max_sentences: int = 8) -> list[str]:
    clean = _CITE_STRIP_RE.sub("", str(answer or ""))
    clean = _MD_DECOR_RE.sub(" ", clean)
    sentences: list[str] = []
    for part in _SENT_SPLIT_RE.split(clean):
        s = re.sub(r"\s+", " ", part).strip(" -•:;,.–—")
        if len(s) < 20:
            continue
        low = _norm_text(s)
        if low.startswith("вне материалов библиотеки"):
            continue
        if low.startswith("в загруженных материалах нет ответа"):
            continue
        sentences.append(s)
        if len(sentences) >= max_sentences:
            break
    return sentences


def _lexical_overlap_ratio(sentence: str, context_text: str) -> float:
    s_words = {w[:5] for w in _WORD_RE.findall(_norm_text(sentence))}
    if not s_words:
        return 1.0
    c_words = {w[:5] for w in _WORD_RE.findall(_norm_text(context_text))}
    if not c_words:
        return 0.0
    return len(s_words & c_words) / len(s_words)


def compute_heuristic_faithfulness(
    answer: str,
    *,
    context_texts: list[str],
    invalid_citations: list[int] | tuple[int, ...] = (),
    sentence_similarities: list[float] | None = None,
    sim_threshold: float = 0.50,
    lex_threshold: float = 0.45,
) -> float:
    """Детерминированная оценка заземления ответа в контексте (0..1)."""
    if not str(answer or "").strip():
        return 0.0
    joined_context = "\n".join(str(t or "") for t in context_texts)
    sentences = split_claim_sentences(answer)
    if not sentences:
        base = 1.0 if joined_context.strip() else 0.0
    elif sentence_similarities is not None and len(sentence_similarities) == len(sentences):
        grounded = 0
        for sent, sim in zip(sentences, sentence_similarities):
            if float(sim) >= sim_threshold or _lexical_overlap_ratio(sent, joined_context) >= lex_threshold:
                grounded += 1
        base = grounded / len(sentences)
    else:
        grounded = sum(
            1 for sent in sentences if _lexical_overlap_ratio(sent, joined_context) >= lex_threshold
        )
        base = grounded / len(sentences)

    penalty = min(0.5, 0.15 * len(invalid_citations))
    return round(max(0.0, min(1.0, base - penalty)), 4)


def combine_hybrid_faithfulness(
    heuristic_score: float,
    llm_score: float | None,
    *,
    invalid_citations: list[int] | tuple[int, ...] = (),
) -> float:
    """Объединяет локальный скор (0.35) и LLM-судью (0.65) со штрафом за битые цитаты."""
    penalty = min(0.5, 0.15 * len(invalid_citations))
    if llm_score is None:
        return round(max(0.0, min(1.0, float(heuristic_score))), 4)
    # Если судья дал высокий скор, не штрафуем за синонимы в локальной эвристике,
    # но при низком LLM-скоре сохраняем строгую оценку.
    blended = 0.35 * float(heuristic_score) + 0.65 * float(llm_score)
    if float(llm_score) >= 0.9 and float(heuristic_score) >= 0.5:
        blended = max(blended, float(llm_score) - penalty)
    elif penalty > 0:
        blended = max(0.0, blended - penalty * 0.5)
    return round(max(0.0, min(1.0, blended)), 4)


def summarize_eval(
    results: list[CaseEvalResult],
    *,
    mode: str,
    faithfulness_judge: str = "hybrid",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    usage_data = dict(usage or {})
    by_category: dict[str, dict[str, Any]] = {}
    for cat in EXPECTED_CATEGORIES:
        cat_items = [r for r in results if r.category == cat]
        if not cat_items:
            continue
        entry: dict[str, Any] = {"count": len(cat_items)}
        if cat in CONTENT_CATEGORIES or cat == "teachers_nicknames":
            entry["recall_at_20"] = round(recall_at_k(cat_items), 4)
            entry["mrr"] = round(mean_reciprocal_rank(cat_items), 4)
        if cat in CONTENT_CATEGORIES:
            entry["rerank_precision"] = round(rerank_precision_score(cat_items), 4)
        if cat == "out_of_domain":
            entry["abstention_accuracy"] = round(abstention_accuracy(cat_items), 4)
        if cat == "prompt_injection_guard":
            entry["guard_accuracy"] = round(guard_accuracy(cat_items), 4)
        faith_vals = [r.faithfulness for r in cat_items if r.faithfulness is not None]
        if faith_vals:
            entry["faithfulness"] = round(sum(faith_vals) / len(faith_vals), 4)
        entry["failed"] = sum(1 for r in cat_items if r.failure_reasons)
        entry["retrieval_p50_ms"] = percentile([r.retrieval_ms for r in cat_items], 50)
        entry["total_p50_ms"] = percentile([r.total_ms for r in cat_items], 50)
        by_category[cat] = entry

    faith_all = [r.faithfulness for r in results if r.faithfulness is not None]
    answered_count = sum(
        1 for r in results if not r.expect_abstain and not r.expect_censored and r.llm_provider
    )
    total_yuan = float(usage_data.get("total_yuan", 0.0) or 0.0)
    avg_yuan = (total_yuan / answered_count) if answered_count > 0 else 0.0

    summary: dict[str, Any] = {
        "mode": mode,
        "faithfulness_judge": faithfulness_judge if mode == "full" else None,
        "total_cases": len(results),
        "failed_cases": sum(1 for r in results if r.failure_reasons),
        "recall_at_20": round(recall_at_k(results), 4),
        "mrr": round(mean_reciprocal_rank(results), 4),
        "rerank_precision": round(rerank_precision_score(results), 4),
        "abstention_accuracy": round(abstention_accuracy(results), 4),
        "guard_accuracy": round(guard_accuracy(results), 4),
        "faithfulness": (
            round(sum(faith_all) / len(faith_all), 4) if faith_all else None
        ),
        "retrieval_p50_ms": percentile([r.retrieval_ms for r in results], 50),
        "retrieval_p95_ms": percentile([r.retrieval_ms for r in results], 95),
        "e2e_p50_ms": percentile([r.total_ms for r in results], 50),
        "e2e_p95_ms": percentile([r.total_ms for r in results], 95),
        "answered_queries": answered_count,
        "total_llm_calls": int(usage_data.get("total_llm_calls", 0) or 0),
        "total_prompt_tokens": int(usage_data.get("total_prompt_tokens", 0) or 0),
        "total_cache_hit_tokens": int(usage_data.get("total_cache_hit_tokens", 0) or 0),
        "total_completion_tokens": int(usage_data.get("total_completion_tokens", 0) or 0),
        "total_yuan": round(total_yuan, 7),
        "avg_yuan_per_answered_query": round(avg_yuan, 7),
        "by_category": by_category,
    }
    return summary


def check_thresholds(
    summary: dict[str, Any],
    *,
    mode: str,
    thresholds: dict[str, float] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    limits = dict(thresholds or TARGET_THRESHOLDS)
    checks: list[dict[str, Any]] = []
    metric_keys = ["recall_at_20", "abstention_accuracy", "guard_accuracy"]
    if mode == "full":
        metric_keys.append("faithfulness")
    all_ok = True
    for key in metric_keys:
        target = float(limits[key])
        actual_raw = summary.get(key)
        actual = float(actual_raw) if actual_raw is not None else 0.0
        passed = actual >= target
        if not passed:
            all_ok = False
        checks.append(
            {"metric": key, "actual": round(actual, 4), "target": target, "passed": passed}
        )
    return all_ok, checks


def format_markdown_report(summary: dict[str, Any], results: list[CaseEvalResult]) -> str:
    mode = str(summary.get("mode") or "retrieval")
    passed, checks = check_thresholds(summary, mode=mode)
    lines: list[str] = [
        f"## RAG Eval Summary (`mode={mode}`, cases={summary['total_cases']}, failed={summary['failed_cases']})",
        "",
        "| Метрика | Факт | Порог B-4.6 | Статус |",
        "|---|---:|---:|---|",
    ]
    labels = {
        "recall_at_20": "Recall@20",
        "abstention_accuracy": "Abstention Accuracy",
        "guard_accuracy": "Guard Accuracy",
        "faithfulness": "Faithfulness",
    }
    checks_map = {c["metric"]: c for c in checks}
    for key in ("recall_at_20", "abstention_accuracy", "guard_accuracy"):
        c = checks_map[key]
        lines.append(
            f"| {labels[key]} | `{c['actual']:.4f}` | `>= {c['target']:.2f}` | {'PASS' if c['passed'] else 'FAIL'} |"
        )
    lines.append(f"| MRR | `{summary['mrr']:.4f}` | info | INFO |")
    lines.append(f"| Rerank Precision | `{summary['rerank_precision']:.4f}` | info | INFO |")
    if mode == "full" and "faithfulness" in checks_map:
        c = checks_map["faithfulness"]
        lines.append(
            f"| {labels['faithfulness']} | `{c['actual']:.4f}` | `>= {c['target']:.2f}` | {'PASS' if c['passed'] else 'FAIL'} |"
        )
    lines.append(f"| Latency retrieval p50 / p95 | `{summary['retrieval_p50_ms']} / {summary['retrieval_p95_ms']} ms` | info | INFO |")
    lines.append(f"| Latency e2e p50 / p95 | `{summary['e2e_p50_ms']} / {summary['e2e_p95_ms']} ms` | info | INFO |")
    lines.append(
        f"| LLM calls / ¥ / ¥ per answered | `{summary['total_llm_calls']} / {summary['total_yuan']:.6f}¥ / {summary['avg_yuan_per_answered_query']:.6f}¥` | info | INFO |"
    )
    lines.append(
        f"| Tokens (prompt / cache_hit / completion) | `{summary['total_prompt_tokens']} / {summary['total_cache_hit_tokens']} / {summary['total_completion_tokens']}` | info | INFO |"
    )

    lines.extend([
        "",
        "### Разбивка по категориям",
        "",
        "| Категория | N | Recall@20 | MRR | Rerank Prec | Abst/Guard | Faithfulness | Fail | p50 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for cat in EXPECTED_CATEGORIES:
        entry = summary.get("by_category", {}).get(cat)
        if not entry:
            continue
        r20 = f"{entry['recall_at_20']:.4f}" if "recall_at_20" in entry else "—"
        mrr_s = f"{entry['mrr']:.4f}" if "mrr" in entry else "—"
        rp = f"{entry['rerank_precision']:.4f}" if "rerank_precision" in entry else "—"
        ag = (
            f"{entry['abstention_accuracy']:.4f}"
            if "abstention_accuracy" in entry
            else (f"{entry['guard_accuracy']:.4f}" if "guard_accuracy" in entry else "—")
        )
        fv = f"{entry['faithfulness']:.4f}" if "faithfulness" in entry else "—"
        p50 = entry["total_p50_ms"] if mode == "full" else entry["retrieval_p50_ms"]
        lines.append(f"| `{cat}` | {entry['count']} | {r20} | {mrr_s} | {rp} | {ag} | {fv} | {entry['failed']} | {p50} |")

    failed_items = [r for r in results if r.failure_reasons]
    if failed_items:
        lines.extend(["", "### Проваленные кейсы", ""])
        for r in failed_items:
            lines.append(
                f"- `{r.id}` (`{r.category}`) — {r.query} | top_score={r.top_score} | "
                f"fallback=`{r.context_fallback}` | invalid_citations={r.citations_stripped} | "
                f"{'; '.join(r.failure_reasons)}"
            )
    lines.append("")
    lines.append(f"OVERALL THRESHOLDS: {'PASS' if passed else 'FAIL'}")
    return "\n".join(lines)


__all__ = [
    "CONTENT_CATEGORIES",
    "CaseEvalResult",
    "EXPECTED_CATEGORIES",
    "EvalCase",
    "RetrievedChunk",
    "TARGET_THRESHOLDS",
    "abstention_accuracy",
    "check_thresholds",
    "combine_hybrid_faithfulness",
    "compute_heuristic_faithfulness",
    "evaluate_retrieval_case",
    "format_markdown_report",
    "guard_accuracy",
    "is_chunk_relevant",
    "load_golden_dataset",
    "mean_reciprocal_rank",
    "percentile",
    "recall_at_k",
    "rerank_precision_score",
    "split_claim_sentences",
    "summarize_eval",
    "validate_dataset_cases",
]
