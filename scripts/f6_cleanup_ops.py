"""Чистые алгоритмы планирования и маскирования для `cleanup_teachers_and_reviews.py` (F6-2)."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

ROOT_DIR = SCRIPT_DIR.parent
SHARED_DIR = ROOT_DIR / "shared"
if str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

from f6_cleanup_norm import (  # noqa: E402, F401
    build_canonical_teacher_registry,
    canonical_fio_tokens,
    canonical_review_hash,
    fio_tokens,
    glue_html_fragments,
    norm_yo,
    normalize_dative_genitive_fio,
    repair_teacher_display_name,
    strip_diacritics_and_homoglyphs,
)
from mai_common.privacy_core import mask_public_contacts  # noqa: E402
from mai_common.privacy_core.patterns import (  # noqa: E402
    _EMAIL_RE,
    _PHONE_RE,
    _PUBLIC_NICK_RE,
    _PUBLIC_SOCIAL_RE,
    _TELEGRAM_RE,
)

CONFIRMED_MERGE_PAIRS: tuple[tuple[int, int], ...] = (
    (1389, 2176),
    (1390, 1712),
    (1458, 1816),
    (1435, 1728),
    (1408, 2177),
    (206, 2093),
)

DEFAULT_ACTIVATE_TG_IDS: tuple[int, ...] = (
    323, 324, 325, 326, 327, 362, 415, 420, 482,
)
FORBIDDEN_SOURCE_IDS: frozenset[int] = frozenset({91, 92, 509})
FORBIDDEN_TG_CHAT_IDS: frozenset[int] = frozenset({1234567890})
FORBIDDEN_SOURCE_MARKERS: tuple[str, ...] = ("mai_test", "selftest")

JUNK_STOP_WORDS: frozenset[str] = frozenset({
    "республика", "область", "край", "доска", "нет", "неизвестно",
    "кафедра", "институт", "университет", "отсутствует", "админ",
    "студент", "тест", "неизвестный", "неизвестная", "фамилия",
})

_GENITIVE_CASE_RE = re.compile(
    r"^[а-яё]{2,}(?:овой|евой|иной|ыной|ого|его|ей|ой|ия|ея|ои|ы|и|а|я)\s+"
    r"[а-яё]{3,}(?:овича|евича|ича|овны|евны|ичны|иничны)$",
    re.IGNORECASE,
)
_PATRONYMIC_RE = re.compile(r"(?:ович|евич|ич|овна|евна|ична|инична)$", re.IGNORECASE)
_SELFTEST_URL_RE = re.compile(r"127\.0\.0\.1:8123", re.IGNORECASE)
_F1TEST_CONTENT_RE = re.compile(r"f1test_|f1\s+concurrent\s+review", re.IGNORECASE)


def load_env_db_defaults(compose_dir: str | Path | None = None) -> dict[str, str]:
    """Безопасно читает только несекретные имена user/db из `.env` (INF-010)."""
    base = Path(compose_dir) if compose_dir else ROOT_DIR
    env_path = base / ".env"
    parsed: dict[str, str] = {}
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key in {"POSTGRES_USER", "POSTGRES_DB", "DATABASE_URL", "DATABASE_DIRECT_URL"}:
                parsed[key] = val

    user = parsed.get("POSTGRES_USER") or os.environ.get("POSTGRES_USER") or ""
    db_name = parsed.get("POSTGRES_DB") or os.environ.get("POSTGRES_DB") or ""
    if not (user and db_name):
        dsn = parsed.get("DATABASE_DIRECT_URL") or parsed.get("DATABASE_URL") or ""
        m = re.match(r"^postgres(?:ql)?(?:\+\w+)?://([^:/@]+)(?::[^@]*)?@[^/]+/([^?]+)", dsn)
        if m:
            user = user or m.group(1)
            db_name = db_name or m.group(2)
    return {
        "db_user": user or "forum",
        "db_name": db_name or "forum",
    }


def _fio_order_score(full_name: str, canonical_registry: dict[tuple[str, str], list[str]] | None = None) -> int:
    raw_toks = fio_tokens(full_name)
    glued_toks = fio_tokens(glue_html_fragments(full_name, canonical_registry=canonical_registry))
    if len(raw_toks) == 3 and len(glued_toks) == 3:
        if _PATRONYMIC_RE.search(raw_toks[2]) and not _PATRONYMIC_RE.search(raw_toks[0]):
            return 100
        if _PATRONYMIC_RE.search(raw_toks[1]):
            return 60
        return 10  # падежная форма (`Аркадию Максимовичу Медведеву`)
    if len(raw_toks) == 2:
        return 20
    return 0


def choose_preferred_target(
    a: dict[str, Any],
    b: dict[str, Any],
    canonical_registry: dict[tuple[str, str], list[str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Возвращает `(source_row, target_row)` для симметричной пары дублей."""
    def _rank(row: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        raw_name = str(row.get("full_name") or "")
        is_clean = 1 if glue_html_fragments(raw_name, canonical_registry=canonical_registry) == raw_name.strip() else 0
        return (
            1 if row.get("schedule_guid") else 0,
            _fio_order_score(raw_name, canonical_registry=canonical_registry),
            is_clean,
            1 if row.get("official_url") else 0,
            int(row.get("reviews_count") or 0),
            -int(row["id"]),
        )

    if _rank(b) >= _rank(a):
        return a, b
    return b, a


def build_teacher_merge_plan(
    teachers: list[dict[str, Any]],
    *,
    extra_merge_map: dict[int, int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Строит `(high_confidence_merges, manual_review_candidates)` для `teachers`."""
    by_id = {int(t["id"]): t for t in teachers}
    registry = build_canonical_teacher_registry(teachers)
    canon_tokens_by_id = {
        int(t["id"]): canonical_fio_tokens(t.get("full_name"), canonical_registry=registry)
        for t in teachers
    }
    merges: list[dict[str, Any]] = []
    manual: list[dict[str, Any]] = []
    planned_srcs: set[int] = set()
    seen_pairs: set[tuple[int, int]] = set()

    def _add_merge(src_id: int, dst_id: int, reason: str) -> None:
        if src_id == dst_id or src_id not in by_id or dst_id not in by_id:
            return
        if src_id in planned_srcs:
            return
        if (src_id, dst_id) in seen_pairs or (dst_id, src_id) in seen_pairs:
            return
        planned_srcs.add(src_id)
        seen_pairs.add((src_id, dst_id))
        merges.append({
            "source_id": src_id,
            "target_id": dst_id,
            "source_name": by_id[src_id]["full_name"],
            "target_name": by_id[dst_id]["full_name"],
            "confidence": "HIGH",
            "reason": reason,
        })

    for src_id, dst_id in CONFIRMED_MERGE_PAIRS:
        _add_merge(src_id, dst_id, "confirmed_pair")

    for src_id, dst_id in sorted((extra_merge_map or {}).items()):
        _add_merge(int(src_id), int(dst_id), "manual_merge_map")

    # 1. Exact sorted-word-bag match (>= 2 токена, с учётом диакритики/гомоглифов/HTML-осколков/падежей)
    bag_groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for t in teachers:
        toks = canon_tokens_by_id[int(t["id"])]
        if len(toks) >= 2:
            bag_groups.setdefault(tuple(sorted(toks)), []).append(t)

    for _bag, grp in sorted(bag_groups.items()):
        if len(grp) < 2:
            continue
        grp_sorted = sorted(grp, key=lambda r: int(r["id"]))
        for i in range(len(grp_sorted)):
            for j in range(i + 1, len(grp_sorted)):
                a, b = grp_sorted[i], grp_sorted[j]
                aid, bid = int(a["id"]), int(b["id"])
                if aid in planned_srcs or bid in planned_srcs:
                    continue
                if (aid, bid) in seen_pairs or (bid, aid) in seen_pairs:
                    continue
                src, dst = choose_preferred_target(a, b, canonical_registry=registry)
                da, db = src.get("department_id"), dst.get("department_id")
                is_three_word_guid_merge = (
                    len(canon_tokens_by_id[int(dst["id"])]) == 3
                    and bool(dst.get("schedule_guid"))
                    and not bool(src.get("schedule_guid"))
                )
                if da is None or db is None or da == db or is_three_word_guid_merge:
                    _add_merge(int(src["id"]), int(dst["id"]), "sorted_word_bag")
                else:
                    seen_pairs.add((int(src["id"]), int(dst["id"])))
                    manual.append({
                        "kind": "merge_candidate",
                        "confidence": "MEDIUM",
                        "reason": "sorted_word_bag_diff_dept",
                        "source_id": int(src["id"]),
                        "target_id": int(dst["id"]),
                        "source_name": src["full_name"],
                        "target_name": dst["full_name"],
                        "source_dept": da,
                        "target_dept": db,
                    })

    # 2. 2-словный subset -> однозначный 3-словный кандидат (исключая planned_srcs)
    three_word = [
        t for t in teachers
        if int(t["id"]) not in planned_srcs and len(canon_tokens_by_id[int(t["id"])]) == 3
    ]
    three_sets = [(t, frozenset(canon_tokens_by_id[int(t["id"])])) for t in three_word]

    for t in sorted(teachers, key=lambda r: int(r["id"])):
        tid = int(t["id"])
        if tid in planned_srcs:
            continue
        toks = canon_tokens_by_id[tid]
        if len(toks) != 2:
            continue
        sub = frozenset(toks)
        if len(sub) != 2:
            continue
        dept = t.get("department_id")
        all_matches = [cand for cand, cset in three_sets if int(cand["id"]) != tid and sub < cset]
        if not all_matches:
            continue
        if dept is not None:
            dept_matches = [c for c in all_matches if c.get("department_id") == dept]
            if len(dept_matches) == 1:
                _add_merge(tid, int(dept_matches[0]["id"]), "two_word_dept_subset")
                continue
            if len(dept_matches) == 0 and len(all_matches) == 1:
                _add_merge(tid, int(all_matches[0]["id"]), "two_word_global_subset")
                continue
        elif len(all_matches) == 1:
            _add_merge(tid, int(all_matches[0]["id"]), "two_word_global_subset")
            continue
        manual.append({
            "kind": "merge_candidate",
            "confidence": "MEDIUM",
            "reason": "ambiguous_two_word_subset",
            "source_id": tid,
            "source_name": t["full_name"],
            "source_dept": dept,
            "reviews_count": int(t.get("reviews_count") or 0),
            "candidate_ids": [int(c["id"]) for c in all_matches[:10]],
        })

    # 3. Совпадение normalized_name в разных кафедрах (MEDIUM)
    norm_groups: dict[str, list[dict[str, Any]]] = {}
    for t in teachers:
        nk = norm_yo(t.get("normalized_name"))
        if nk:
            norm_groups.setdefault(nk, []).append(t)
    for nk, grp in sorted(norm_groups.items()):
        if len(grp) < 2:
            continue
        active_grp = [g for g in grp if int(g["id"]) not in planned_srcs]
        if len(active_grp) < 2:
            continue
        for i in range(len(active_grp)):
            for j in range(i + 1, len(active_grp)):
                a, b = active_grp[i], active_grp[j]
                pair = (int(a["id"]), int(b["id"]))
                if pair in seen_pairs or (pair[1], pair[0]) in seen_pairs:
                    continue
                seen_pairs.add(pair)
                src, dst = choose_preferred_target(a, b)
                manual.append({
                    "kind": "merge_candidate",
                    "confidence": "MEDIUM",
                    "reason": "same_normalized_name_diff_dept",
                    "source_id": int(src["id"]),
                    "target_id": int(dst["id"]),
                    "source_name": src["full_name"],
                    "target_name": dst["full_name"],
                    "source_dept": src.get("department_id"),
                    "target_dept": dst.get("department_id"),
                })

    # Разрешаем цепочки src->dst->dst2
    redirect = {m["source_id"]: m["target_id"] for m in merges}
    for m in merges:
        cur = m["target_id"]
        visited = {m["source_id"]}
        while cur in redirect and cur not in visited:
            visited.add(cur)
            cur = redirect[cur]
        m["target_id"] = cur
        m["target_name"] = by_id[cur]["full_name"]

    return merges, manual


def detect_junk_reason(teacher: dict[str, Any]) -> str | None:
    """Возвращает причину мусорности записи `teachers` или None."""
    full_name = str(teacher.get("full_name") or "").strip()
    norm = norm_yo(full_name)
    if not norm:
        return "empty_name"
    if any(ch.isdigit() for ch in full_name):
        return "digits_in_name"
    if "не указан" in norm:
        return "stop_phrase"
    toks = fio_tokens(full_name)
    if any(tok in JUNK_STOP_WORDS for tok in toks):
        return "stop_word"
    if len(toks) <= 1 and teacher.get("department_id") is None:
        return "single_word_no_dept"
    if _GENITIVE_CASE_RE.match(norm):
        return "genitive_case_fragment"
    return None


def detect_selftest_teacher_ids(
    teachers: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
) -> set[int]:
    """Определяет `teachers.id`, все отзывы которых — SELFTEST (`127.0.0.1:8123` / `source_id IN {91,92}`)."""
    by_teacher: dict[int, list[dict[str, Any]]] = {}
    for r in reviews:
        by_teacher.setdefault(int(r["teacher_id"]), []).append(r)
    selftest_ids: set[int] = set()
    for t in teachers:
        tid = int(t["id"])
        revs = by_teacher.get(tid) or []
        if not revs:
            continue
        if all(
            bool(_SELFTEST_URL_RE.search(str(r.get("source_url") or "")))
            or (r.get("source_id") is not None and int(r["source_id"]) in {91, 92})
            for r in revs
        ):
            selftest_ids.add(tid)
    return selftest_ids


def is_test_review(review: dict[str, Any]) -> str | None:
    """Возвращает причину удаления тестового артефакта отзыва или None."""
    url = str(review.get("source_url") or "")
    if _SELFTEST_URL_RE.search(url) or (
        review.get("source_id") is not None and int(review["source_id"]) in {91, 92}
    ):
        return "selftest_review"
    txt = str(review.get("raw_text") or "")
    if _F1TEST_CONTENT_RE.search(txt):
        return "f1test_artifact"
    return None


def plan_teacher_repairs(
    teachers: list[dict[str, Any]],
    *,
    merged_source_ids: set[int],
    deleted_ids: set[int],
) -> list[dict[str, Any]]:
    """Планирует исправление битых/гомоглифных одиночных карточек `teachers` без слияния."""
    registry = build_canonical_teacher_registry(teachers)
    repairs: list[dict[str, Any]] = []
    for t in sorted(teachers, key=lambda r: int(r["id"])):
        tid = int(t["id"])
        if tid in merged_source_ids or tid in deleted_ids:
            continue
        rep = repair_teacher_display_name(t, canonical_registry=registry)
        if rep is not None:
            rep["department_id"] = t.get("department_id")
            repairs.append(rep)
    return repairs


def plan_teacher_deletions(
    teachers: list[dict[str, Any]],
    *,
    merged_source_ids: set[int],
    explicit_delete_ids: set[int] | None = None,
    reviews: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Разделяет мусорные и SELFTEST записи на автоудаление и `manual_review_candidates`."""
    auto_delete: list[dict[str, Any]] = []
    protected_candidates: list[dict[str, Any]] = []
    explicit = set(explicit_delete_ids or set())
    selftest_tids = detect_selftest_teacher_ids(teachers, reviews or [])

    for t in sorted(teachers, key=lambda r: int(r["id"])):
        tid = int(t["id"])
        if tid in merged_source_ids:
            continue
        reason = detect_junk_reason(t)
        rev_cnt = int(t.get("reviews_count") or 0)
        dept_id = t.get("department_id")
        if tid in explicit:
            auto_delete.append({
                "id": tid,
                "full_name": t["full_name"],
                "reviews_count": rev_cnt,
                "department_id": dept_id,
                "reason": reason or "explicit_delete_ids",
            })
            continue
        if tid in selftest_tids:
            auto_delete.append({
                "id": tid,
                "full_name": t["full_name"],
                "reviews_count": rev_cnt,
                "department_id": dept_id,
                "reason": "selftest_source_artifact",
            })
            continue
        if reason is None:
            continue
        if rev_cnt == 0 and dept_id is None:
            auto_delete.append({
                "id": tid,
                "full_name": t["full_name"],
                "reviews_count": 0,
                "department_id": None,
                "reason": reason,
            })
        else:
            protected_candidates.append({
                "kind": "junk_protected_with_reviews_or_dept",
                "id": tid,
                "full_name": t["full_name"],
                "reviews_count": rev_cnt,
                "department_id": dept_id,
                "reason": reason,
            })
    return auto_delete, protected_candidates


def detect_contact_categories(text: str) -> list[str]:
    """Определяет типы найденных ПДн-контактов без возврата самих значений."""
    cats: list[str] = []
    if _PHONE_RE.search(text):
        cats.append("phone")
    if _EMAIL_RE.search(text):
        cats.append("email")
    if _TELEGRAM_RE.search(text) or _PUBLIC_SOCIAL_RE.search(text):
        cats.append("url")
    if _PUBLIC_NICK_RE.search(text):
        cats.append("handle")
    return cats


def plan_review_masking(
    reviews: list[dict[str, Any]],
    *,
    teacher_redirect: dict[int, int] | None = None,
    deleted_teacher_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Готовит план маскирования контактов, удаления тестовых отзывов и разрешения коллизий `review_hash`."""
    redir = teacher_redirect or {}
    del_tids = deleted_teacher_ids or set()
    items: list[dict[str, Any]] = []
    test_delete_ids: set[int] = set()
    test_delete_events: list[dict[str, Any]] = []

    for r in sorted(reviews, key=lambda x: int(x["id"])):
        rid = int(r["id"])
        raw_tid = int(r["teacher_id"])
        test_reason = is_test_review(r)
        if test_reason or raw_tid in del_tids:
            test_delete_ids.add(rid)
            test_delete_events.append({
                "review_id": rid,
                "teacher_id": raw_tid,
                "reason": test_reason or "deleted_teacher",
            })
            continue
        eff_tid = redir.get(raw_tid, raw_tid)
        old_text = str(r.get("raw_text") or "")
        masked_text = mask_public_contacts(old_text, strict=True)
        cats = detect_contact_categories(old_text) if masked_text != old_text else []
        new_hash = canonical_review_hash(eff_tid, masked_text)
        items.append({
            "id": rid,
            "teacher_id": raw_tid,
            "effective_teacher_id": eff_tid,
            "moderation_status": str(r.get("moderation_status") or "approved"),
            "has_rating": r.get("rating") is not None,
            "has_date": r.get("review_date") is not None,
            "old_hash": str(r.get("review_hash") or ""),
            "new_hash": new_hash,
            "norm_text": norm_yo(masked_text),
            "masked_text": masked_text,
            "text_changed": masked_text != old_text,
            "categories": cats,
        })

    # Глобальная дедупликация по review_hash и по (effective_teacher_id, norm_text)
    seen_hashes: dict[str, dict[str, Any]] = {}
    seen_teacher_texts: dict[tuple[int, str], dict[str, Any]] = {}

    def _winner_key(item: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            1 if item["moderation_status"] == "approved" else 0,
            1 if item["has_rating"] else 0,
            1 if item["has_date"] else 0,
            -item["id"],
        )

    ordered = sorted(items, key=_winner_key, reverse=True)
    collision_delete_ids: set[int] = set()
    updates: list[dict[str, Any]] = []
    collision_events: list[dict[str, Any]] = []
    masked_events: list[dict[str, Any]] = []

    for item in ordered:
        h = item["new_hash"]
        tk = (item["effective_teacher_id"], item["norm_text"])
        if h in seen_hashes or tk in seen_teacher_texts:
            winner = seen_hashes.get(h) or seen_teacher_texts[tk]
            collision_delete_ids.add(item["id"])
            collision_events.append({
                "deleted_review_id": item["id"],
                "winner_review_id": winner["id"],
                "teacher_id": item["effective_teacher_id"],
            })
            continue
        seen_hashes[h] = item
        seen_teacher_texts[tk] = item
        if item["text_changed"] or item["old_hash"] != h:
            updates.append(item)
        if item["text_changed"]:
            masked_events.append({
                "review_id": item["id"],
                "teacher_id": item["effective_teacher_id"],
                "categories": item["categories"],
            })

    updates.sort(key=lambda x: x["id"])
    all_delete_ids = sorted(test_delete_ids | collision_delete_ids)
    return {
        "total_reviews": len(reviews),
        "masked_count": len(masked_events),
        "hash_updates_count": len(updates),
        "collision_deletes_count": len(collision_delete_ids),
        "test_deletes_count": len(test_delete_ids),
        "updates": updates,
        "delete_ids": all_delete_ids,
        "masked_events": masked_events,
        "collision_events": collision_events,
        "test_delete_events": test_delete_events,
    }


def is_forbidden_source(row: dict[str, Any]) -> bool:
    """Жёсткий запрет активации тестовых/мусорных источников (91, 92, 509, mai_test, SELFTEST)."""
    sid = row.get("id")
    if sid is not None and int(sid) in FORBIDDEN_SOURCE_IDS:
        return True
    chat_id = row.get("tg_chat_id")
    if chat_id is not None and int(chat_id) in FORBIDDEN_TG_CHAT_IDS:
        return True
    haystack = " ".join(
        str(row.get(k) or "") for k in ("name", "tg_username", "chat_ref", "base_url")
    ).lower()
    return any(marker in haystack for marker in FORBIDDEN_SOURCE_MARKERS)


def plan_web_sources(
    sources: list[dict[str, Any]],
    tg_candidates: list[dict[str, Any]],
    *,
    activate_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Определяет источники для активации и сброса курсоров без активации заглушек."""
    by_id = {int(s["id"]): s for s in sources}
    candidate_ids = {
        int(c["source_id"])
        for c in tg_candidates
        if c.get("is_enabled") and c.get("source_id") is not None
    }
    requested_ids = set(DEFAULT_ACTIVATE_TG_IDS) | candidate_ids | set(activate_ids or set())

    to_activate: list[int] = []
    blocked_forbidden: list[int] = []
    already_active: list[int] = []

    for sid in sorted(requested_ids):
        row = by_id.get(sid)
        if row is None:
            continue
        if is_forbidden_source(row):
            blocked_forbidden.append(sid)
            continue
        if row.get("is_active"):
            already_active.append(sid)
        else:
            to_activate.append(sid)

    reset_cursor_ids = sorted(
        int(s["id"])
        for s in sources
        if not is_forbidden_source(s) and (bool(s.get("is_active")) or int(s["id"]) in to_activate)
    )
    return {
        "to_activate_ids": to_activate,
        "already_active_ids": already_active,
        "blocked_forbidden_ids": blocked_forbidden,
        "reset_cursor_ids": reset_cursor_ids,
    }
