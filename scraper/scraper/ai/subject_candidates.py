"""2-ступенчатый ранжировщик кандидатов предметов (SCR-002, чистый Python stdlib).

Используется в `classifier.py` и `profiler.py` для отбора top-K релевантных
предметов из полного справочника (1 654+ записей) без раздувания system-промпта.
Строго без `numpy`, `torch`, `transformers`, `fitz`, `pymupdf` и импортов `app.*`.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from typing import Any, Sequence

from ..subject_normalizer import SHORT_ACADEMIC_TERMS, normalize_alias_key

#: Компактный статический базовый список общеуниверситетских дисциплин МАИ (<= 25)
#: для кэшируемого system-промпта при большом справочнике (> 25 предметов).
CORE_DISCIPLINES: tuple[str, ...] = (
    "Математический анализ",
    "Линейная алгебра и аналитическая геометрия",
    "Дискретная математика",
    "Теория вероятностей и математическая статистика",
    "Дифференциальные уравнения",
    "Численные методы",
    "Физика",
    "Информатика",
    "Программирование",
    "Алгоритмы и обработка данных",
    "Объектно-ориентированное программирование",
    "Базы данных",
    "Операционные системы",
    "Организация ЭВМ",
    "Начертательная геометрия",
    "Инженерная графика",
    "Сопротивление материалов",
    "Теоретическая механика",
    "Электротехника",
    "Теория машин и механизмов",
    "Экономика",
    "Правоведение",
    "История",
    "Иностранный язык",
)

_GENERIC_EXCLUDED_KEYS: frozenset[str] = frozenset(
    {"другое", "прочее", "общее", "новый предмет", "new subject", "new_subject"}
)
_STEM_MIN_LEN = 7
_STEM_TRIM = 2
_EMBED_CACHE_LOCK = threading.Lock()
_EMBED_CACHE: dict[str, tuple[list[int], list[list[float]]]] = {}


def _stem_word(word: str) -> str:
    return word[:-_STEM_TRIM] if len(word) >= _STEM_MIN_LEN else word


def _tokens(text: str | None) -> set[str]:
    norm = normalize_alias_key(text)
    if not norm:
        return set()
    out: set[str] = set()
    for tok in norm.split():
        if len(tok) >= 3 or tok in SHORT_ACADEMIC_TERMS:
            out.add(tok)
            stemmed = _stem_word(tok)
            if len(stemmed) >= 3:
                out.add(stemmed)
    return out


def _trigrams(text: str | None) -> set[str]:
    norm = normalize_alias_key(text)
    if not norm:
        return set()
    padded = f" {norm} "
    if len(padded) < 3:
        return {padded}
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def _cosine_similarity(u: Sequence[float], v: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(u, v))
    na = math.sqrt(sum(a * a for a in u))
    nb = math.sqrt(sum(b * b for b in v))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


def _ml_service_url() -> str:
    return str(os.getenv("ML_SERVICE_URL") or "").strip().rstrip("/")


def _fetch_embeddings(texts: list[str], base_url: str, *, timeout: float = 2.5) -> list[list[float]] | None:
    if not base_url or not texts:
        return None
    try:
        import httpx

        result: list[list[float]] = []
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            for offset in range(0, len(texts), 64):
                batch = texts[offset : offset + 64]
                resp = client.post(
                    f"{base_url}/embed",
                    json={"texts": batch, "batch_size": 32, "normalize_embeddings": True},
                )
                if resp.status_code != 200:
                    return None
                vecs = resp.json().get("embeddings")
                if not isinstance(vecs, list) or len(vecs) != len(batch):
                    return None
                result.extend([[float(x) for x in vec] for vec in vecs])
        return result
    except Exception:  # noqa: BLE001 — при сбое ml-service тихо откатываемся на лексику
        return None


class SubjectCandidateRanker:
    """Ранжирует все предметы справочника в чистом Python (+ опционально `/embed`)."""

    def __init__(self, subjects: Sequence[dict[str, Any]] | None) -> None:
        self._items: list[dict[str, Any]] = []
        self._by_name_norm: dict[str, int] = {}
        self._token_df: dict[str, int] = {}

        for raw in subjects or ():
            name = str(raw.get("canonical_name") or "").strip()
            name_norm = normalize_alias_key(name)
            if not name or name_norm in _GENERIC_EXCLUDED_KEYS:
                continue
            aliases = [str(a).strip() for a in (raw.get("aliases") or ()) if str(a).strip()]
            all_forms = [name, *aliases]
            toks: set[str] = set()
            trigs: set[str] = set()
            form_norms: list[str] = []
            for form in all_forms:
                fn = normalize_alias_key(form)
                if fn:
                    form_norms.append(fn)
                    toks |= _tokens(fn)
                    trigs |= _trigrams(fn)
            idx = len(self._items)
            self._by_name_norm.setdefault(name_norm, idx)
            for tok in toks:
                self._token_df[tok] = self._token_df.get(tok, 0) + 1
            self._items.append(
                {
                    "subject": dict(raw),
                    "canonical_name": name,
                    "name_norm": name_norm,
                    "form_norms": form_norms,
                    "tokens": toks,
                    "trigrams": trigs,
                    "embed_text": name if not aliases else f"{name}: {', '.join(aliases[:5])}",
                }
            )
        self._cache_key = hashlib.sha256(
            "\n".join(item["embed_text"] for item in self._items).encode("utf-8")
        ).hexdigest()

    def _subject_embeddings(self) -> list[list[float]] | None:
        base_url = _ml_service_url()
        if not base_url or not self._items:
            return None
        with _EMBED_CACHE_LOCK:
            cached = _EMBED_CACHE.get(self._cache_key)
        if cached is not None:
            return cached[1]
        texts = [item["embed_text"] for item in self._items]
        vecs = _fetch_embeddings(texts, base_url)
        if vecs is None or len(vecs) != len(self._items):
            return None
        with _EMBED_CACHE_LOCK:
            if len(_EMBED_CACHE) >= 4:
                _EMBED_CACHE.clear()
            _EMBED_CACHE[self._cache_key] = (list(range(len(vecs))), vecs)
        return vecs

    def _lexical_scores(self, context_norm: str, q_tokens: set[str], q_trigs: set[str]) -> list[float]:
        n_docs = max(1, len(self._items))
        scores: list[float] = []
        haystack = f" {context_norm} " if context_norm else ""
        for item in self._items:
            score = 0.0
            if haystack:
                for fn in item["form_norms"]:
                    if len(fn) >= 4 and f" {fn} " in haystack:
                        score += 2.5 + min(1.5, len(fn) / 20.0)
                        break
            overlap = q_tokens & item["tokens"]
            if overlap:
                idf_sum = sum(math.log1p(n_docs / max(1, self._token_df.get(t, 1))) for t in overlap)
                denom = max(1.0, math.sqrt(len(item["tokens"]) * max(1, len(q_tokens))))
                score += (idf_sum / denom) * 1.4
            i_trigs = item["trigrams"]
            if q_trigs and i_trigs:
                inter = len(q_trigs & i_trigs)
                if inter:
                    union = len(q_trigs | i_trigs)
                    score += (inter / union) * 2.0
            scores.append(score)
        return scores

    def rank(
        self,
        context_text: str,
        *,
        top_k: int = 24,
        must_include: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        """Возвращает до `top_k` наиболее релевантных записей предметов."""
        if not self._items:
            return []
        limit = max(1, int(top_k))
        clean_ctx = re.sub(r"\s+", " ", str(context_text or "")).strip()[:2000]
        ctx_norm = normalize_alias_key(clean_ctx)
        q_tokens = _tokens(ctx_norm)
        q_trigs = _trigrams(ctx_norm)

        scores = self._lexical_scores(ctx_norm, q_tokens, q_trigs)

        base_url = _ml_service_url()
        if base_url and clean_ctx:
            try:
                subj_vecs = self._subject_embeddings()
                if subj_vecs is not None:
                    q_vecs = _fetch_embeddings([clean_ctx], base_url)
                    if q_vecs and len(q_vecs) == 1:
                        q_vec = q_vecs[0]
                        for idx, s_vec in enumerate(subj_vecs):
                            sim = _cosine_similarity(q_vec, s_vec)
                            if sim > 0.0:
                                scores[idx] += sim * 2.5
            except Exception:  # noqa: BLE001 — fallback на лексическое ранжирование
                pass

        must_indices: list[int] = []
        seen_idx: set[int] = set()
        for name in must_include or ():
            idx = self._by_name_norm.get(normalize_alias_key(name))
            if idx is not None and idx not in seen_idx:
                seen_idx.add(idx)
                must_indices.append(idx)

        ranked_indices = sorted(
            range(len(self._items)),
            key=lambda i: (-scores[i], len(self._items[i]["canonical_name"]), i),
        )
        selected: list[dict[str, Any]] = []
        for idx in must_indices:
            selected.append(dict(self._items[idx]["subject"]))
            if len(selected) >= limit:
                return selected
        for idx in ranked_indices:
            if idx in seen_idx:
                continue
            seen_idx.add(idx)
            selected.append(dict(self._items[idx]["subject"]))
            if len(selected) >= limit:
                break
        return selected

    def rank_names(
        self,
        context_text: str,
        *,
        top_k: int = 24,
        must_include: Sequence[str] = (),
    ) -> list[str]:
        """Возвращает канонические названия top-K кандидатов."""
        return [
            str(item.get("canonical_name") or "").strip()
            for item in self.rank(context_text, top_k=top_k, must_include=must_include)
            if str(item.get("canonical_name") or "").strip()
        ]


__all__ = ["CORE_DISCIPLINES", "SubjectCandidateRanker"]
