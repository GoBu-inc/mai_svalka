"""Этапы `subjects` и `aliases` для `dedup_w2_04_subjects_and_media` (<= 650 L)."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from app.config import settings
from app.services.subject_normalizer import (
    MAI_SLANG_SEED,
    normalize_alias_key,
)

#: Общие стоп-слова, которые не должны становиться алиасами предметов.
_GENERIC_ALIAS_BLOCKLIST: frozenset[str] = frozenset(
    {
        "материалы",
        "материал",
        "учебные материалы",
        "учебный материал",
        "пособия",
        "пособие",
        "литература",
        "документы",
        "файлы",
        "прочее",
        "разное",
        "задачи",
        "ответы",
        "шпаргалки",
        "билеты",
        "экзамен",
        "конспект",
        "конспекты",
        "лекции",
        "лабы",
        "лабораторные",
        "курсовые",
        "тесты",
    }
)

#: Бесспорные ручные пары (помимо автоматических alnum/перестановок/ед.-мн. числа).
_EXPLICIT_AUTO_SAFE_PAIRS: frozenset[tuple[int, int]] = frozenset(
    {
        (2, 28),
    }
)

_NUMBER_RE = re.compile(r"\b\d+\b")
_WORD_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")
_MANUAL_REVIEW_PATH = Path("/tmp/w2_04_subjects_manual_review.json")


def _sync_engine():
    url = settings.database_url.replace("+asyncpg", "+psycopg2")
    return create_engine(url, pool_pre_ping=True, future=True)


def _backup_jsonl(path: Path, record_type: str, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"type": record_type, **data}, ensure_ascii=False, default=str) + "\n")


def _clean_spelling_score(name: str) -> int:
    score = 0
    if "  " not in name:
        score += 10
    if not re.search(r"-\d+$", name.strip()):
        score += 10
    if "," in name and "." not in name:
        score += 2
    if "ё" in name.lower():
        score += 1
    if not name.isupper() and not name.islower():
        score += 2
    return score


def _is_singular_plural_pair(a_norm: str, b_norm: str) -> bool:
    ta = a_norm.split()
    tb = b_norm.split()
    if len(ta) != len(tb) or len(ta) < 2:
        return False
    diffs = 0
    for wa, wb in zip(ta, tb):
        if wa == wb:
            continue
        diffs += 1
        if diffs > 1:
            return False
        if abs(len(wa) - len(wb)) > 1:
            return False
        if len(wa) >= 5 and len(wb) >= 5 and wa[:-1] == wb[:-1]:
            pair = {wa[-1], wb[-1]}
            if pair in ({"я", "и"}, {"а", "ы"}, {"й", "и"}, {"ь", "и"}):
                continue
        return False
    return diffs == 1


def _is_pure_word_permutation(a_norm: str, b_norm: str) -> bool:
    ta = a_norm.split()
    tb = b_norm.split()
    if len(ta) < 2 or len(ta) != len(tb):
        return False
    return sorted(ta) == sorted(tb) and ta != tb


def _classify_subject_pair(
    a: dict[str, Any], b: dict[str, Any], sim: float
) -> tuple[bool, str]:
    id_pair = tuple(sorted((int(a["id"]), int(b["id"]))))
    if id_pair in _EXPLICIT_AUTO_SAFE_PAIRS:
        return True, "explicit_linal_gst_sync"
    na = normalize_alias_key(a["canonical_name"])
    nb = normalize_alias_key(b["canonical_name"])
    if na == nb and na:
        return True, "exact_alnum_dupe"
    if _NUMBER_RE.findall(na) != _NUMBER_RE.findall(nb):
        return False, "different_numbers_or_parts"
    if _is_pure_word_permutation(na, nb):
        return True, "pure_word_permutation"
    if _is_singular_plural_pair(na, nb):
        return True, "singular_plural_variant"
    return False, f"near_dupe_manual_review (sim={sim:.3f})"


def _pick_winner(a: dict[str, Any], b: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    def _rank(row: dict[str, Any]) -> tuple[int, int, int, int, int]:
        return (
            int(row["gst_cnt"]),
            int(row["mat_app"]),
            1 if row["department_id"] is not None else 0,
            _clean_spelling_score(str(row["canonical_name"])),
            -int(row["id"]),
        )

    if _rank(a) >= _rank(b):
        return a, b
    return b, a


def _load_subjects_with_stats(conn: Connection) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        text(
            """
            SELECT s.id, s.canonical_name, s.department_id, s.aliases,
                   (SELECT count(*) FROM group_subject_teachers g WHERE g.subject_id = s.id) AS gst_cnt,
                   (SELECT count(*) FROM materials m WHERE m.subject_id = s.id AND m.moderation_status = 'approved') AS mat_app,
                   (SELECT count(*) FROM materials m WHERE m.subject_id = s.id) AS mat_all
            FROM subjects s
            ORDER BY s.id
            """
        )
    ).mappings().all()
    return {int(r["id"]): dict(r) for r in rows}


def _merge_subject_pair(
    conn: Connection,
    winner_id: int,
    loser_id: int,
    reason: str,
    backup_path: Path,
) -> dict[str, Any]:
    conn.execute(text("SET LOCAL statement_timeout = '120000'"))
    locked = conn.execute(
        text(
            "SELECT id, canonical_name, department_id, aliases "
            "FROM subjects WHERE id IN (:w, :l) ORDER BY id FOR UPDATE"
        ),
        {"w": winner_id, "l": loser_id},
    ).mappings().all()
    if len(locked) != 2:
        return {"skipped": True, "reason": "already_merged_or_missing"}
    by_id = {int(r["id"]): dict(r) for r in locked}
    winner = by_id[winner_id]
    loser = by_id[loser_id]

    _backup_jsonl(
        backup_path,
        "subject_merge",
        {"winner": winner, "loser": loser, "reason": reason},
    )

    merged_aliases: list[str] = []
    seen_norm: set[str] = set()
    for raw_alias in (
        *(winner.get("aliases") or []),
        str(loser["canonical_name"]),
        *(loser.get("aliases") or []),
    ):
        a_str = str(raw_alias or "").strip()
        a_norm = normalize_alias_key(a_str)
        if not a_str or not a_norm or a_norm in seen_norm or a_norm in _GENERIC_ALIAS_BLOCKLIST:
            continue
        if a_norm == normalize_alias_key(winner["canonical_name"]):
            continue
        seen_norm.add(a_norm)
        merged_aliases.append(a_str)

    if winner["department_id"] is None and loser["department_id"] is not None:
        conn.execute(
            text("UPDATE subjects SET department_id = :dept WHERE id = :w"),
            {"dept": int(loser["department_id"]), "w": winner_id},
        )
    if winner_id != 24:
        conn.execute(
            text("UPDATE subjects SET aliases = CAST(:al AS jsonb) WHERE id = :w"),
            {"al": json.dumps(merged_aliases, ensure_ascii=False), "w": winner_id},
        )

    conn.execute(
        text(
            "UPDATE subject_aliases SET subject_id = :w "
            "WHERE subject_id = :l "
            "  AND alias_norm NOT IN (SELECT alias_norm FROM subject_aliases WHERE subject_id = :w)"
        ),
        {"w": winner_id, "l": loser_id},
    )
    conn.execute(text("DELETE FROM subject_aliases WHERE subject_id = :l"), {"l": loser_id})

    if winner_id != 24:
        for raw_alias in [str(loser["canonical_name"]), *(loser.get("aliases") or [])]:
            a_str = str(raw_alias or "").strip()
            a_norm = normalize_alias_key(a_str)
            if not a_str or not a_norm or a_norm in _GENERIC_ALIAS_BLOCKLIST:
                continue
            conn.execute(
                text(
                    "INSERT INTO subject_aliases (subject_id, alias, alias_norm, alias_type, priority, created_by) "
                    "VALUES (:w, :alias, :alias_norm, 'official_variant', 900, 'dedup_migration') "
                    "ON CONFLICT (alias_norm) DO NOTHING"
                ),
                {"w": winner_id, "alias": a_str[:255], "alias_norm": a_norm[:255]},
            )

    conn.execute(
        text("UPDATE subject_redirects SET canonical_subject_id = :w WHERE canonical_subject_id = :l"),
        {"w": winner_id, "l": loser_id},
    )
    conn.execute(
        text(
            "INSERT INTO subject_redirects (old_subject_id, canonical_subject_id, old_name) "
            "VALUES (:l, :w, :old_name) "
            "ON CONFLICT (old_subject_id) DO UPDATE "
            "SET canonical_subject_id = EXCLUDED.canonical_subject_id, "
            "    old_name = EXCLUDED.old_name, "
            "    merged_at = now()"
        ),
        {"l": loser_id, "w": winner_id, "old_name": str(loser["canonical_name"])[:255]},
    )

    mat_upd = conn.execute(
        text("UPDATE materials SET subject_id = :w WHERE subject_id = :l"),
        {"w": winner_id, "l": loser_id},
    ).rowcount
    pref_upd = conn.execute(
        text("UPDATE upload_prefs SET subject_id = :w WHERE subject_id = :l"),
        {"w": winner_id, "l": loser_id},
    ).rowcount
    ws_upd = conn.execute(
        text("UPDATE web_sources SET default_subject_id = :w WHERE default_subject_id = :l"),
        {"w": winner_id, "l": loser_id},
    ).rowcount

    gst_cnt = conn.execute(
        text("SELECT count(*) FROM group_subject_teachers WHERE subject_id = :l"),
        {"l": loser_id},
    ).scalar_one()
    if gst_cnt:
        conn.execute(
            text(
                """
                INSERT INTO group_subject_teachers (group_id, subject_id, teacher_id, lesson_types)
                SELECT group_id, :w, teacher_id, COALESCE(lesson_types, '{}'::text[])
                FROM group_subject_teachers
                WHERE subject_id = :l
                ON CONFLICT (group_id, subject_id, COALESCE(teacher_id, 0)) DO UPDATE
                SET lesson_types = ARRAY(
                    SELECT DISTINCT lt
                    FROM unnest(
                        COALESCE(group_subject_teachers.lesson_types, '{}'::text[])
                        || COALESCE(EXCLUDED.lesson_types, '{}'::text[])
                    ) AS lt
                ),
                updated_at = now()
                """
            ),
            {"w": winner_id, "l": loser_id},
        )
        conn.execute(text("DELETE FROM group_subject_teachers WHERE subject_id = :l"), {"l": loser_id})

    sps_cnt = conn.execute(
        text("SELECT count(*) FROM study_program_subjects WHERE subject_id = :l"),
        {"l": loser_id},
    ).scalar_one()
    if sps_cnt:
        conn.execute(
            text(
                """
                INSERT INTO study_program_subjects (
                    program_id, subject_id, annotation_excerpt, annotation_embedding,
                    source_kind, source_url, source_sha256, is_core_general, semesters
                )
                SELECT program_id, :w, annotation_excerpt, annotation_embedding,
                       source_kind, source_url, source_sha256, is_core_general,
                       COALESCE(semesters, '{}'::smallint[])
                FROM study_program_subjects
                WHERE subject_id = :l
                ON CONFLICT (program_id, subject_id) DO UPDATE
                SET semesters = ARRAY(
                    SELECT DISTINCT x
                    FROM unnest(
                        COALESCE(study_program_subjects.semesters, '{}'::smallint[])
                        || COALESCE(EXCLUDED.semesters, '{}'::smallint[])
                    ) AS x
                    ORDER BY x
                ),
                is_core_general = study_program_subjects.is_core_general OR EXCLUDED.is_core_general,
                updated_at = now()
                """
            ),
            {"w": winner_id, "l": loser_id},
        )
        conn.execute(text("DELETE FROM study_program_subjects WHERE subject_id = :l"), {"l": loser_id})

    st_cnt = conn.execute(
        text("SELECT count(*) FROM subject_teachers WHERE subject_id = :l"),
        {"l": loser_id},
    ).scalar_one()
    if st_cnt:
        conn.execute(
            text(
                """
                INSERT INTO subject_teachers (subject_id, teacher_id)
                SELECT :w, teacher_id FROM subject_teachers WHERE subject_id = :l
                ON CONFLICT DO NOTHING
                """
            ),
            {"w": winner_id, "l": loser_id},
        )
        conn.execute(text("DELETE FROM subject_teachers WHERE subject_id = :l"), {"l": loser_id})

    fav_cnt = conn.execute(
        text(
            "SELECT count(*) FROM anon_favorites "
            "WHERE entity_type = 'subject' AND entity_id = :l"
        ),
        {"l": loser_id},
    ).scalar_one()
    if fav_cnt:
        conn.execute(
            text(
                """
                INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id)
                SELECT user_token_hash, 'subject', :w
                FROM anon_favorites
                WHERE entity_type = 'subject' AND entity_id = :l
                ON CONFLICT (user_token_hash, entity_type, entity_id) DO NOTHING
                """
            ),
            {"w": winner_id, "l": loser_id},
        )
        conn.execute(
            text("DELETE FROM anon_favorites WHERE entity_type = 'subject' AND entity_id = :l"),
            {"l": loser_id},
        )

    leftover = 0
    for tbl, col in (
        ("materials", "subject_id"),
        ("upload_prefs", "subject_id"),
        ("web_sources", "default_subject_id"),
        ("group_subject_teachers", "subject_id"),
        ("study_program_subjects", "subject_id"),
        ("subject_aliases", "subject_id"),
        ("subject_redirects", "canonical_subject_id"),
        ("subject_teachers", "subject_id"),
    ):
        leftover += int(
            conn.execute(
                text(f"SELECT count(*) FROM {tbl} WHERE {col} = :l"),
                {"l": loser_id},
            ).scalar_one()
        )
    if leftover != 0:
        raise RuntimeError(f"У loser_id={loser_id} осталось {leftover} FK-ссылок!")

    conn.execute(text("DELETE FROM subjects WHERE id = :l"), {"l": loser_id})
    return {
        "winner_id": winner_id,
        "loser_id": loser_id,
        "winner_name": winner["canonical_name"],
        "loser_name": loser["canonical_name"],
        "reason": reason,
        "moved": {
            "materials": int(mat_upd or 0),
            "upload_prefs": int(pref_upd or 0),
            "web_sources": int(ws_upd or 0),
            "gst": int(gst_cnt or 0),
            "sps": int(sps_cnt or 0),
            "subject_teachers": int(st_cnt or 0),
            "anon_favorites": int(fav_cnt or 0),
        },
    }


def run_subjects_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    auto_pairs: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    manual_review: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()

    with engine.connect() as conn:
        subjects = _load_subjects_with_stats(conn)

        by_norm: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in subjects.values():
            k = normalize_alias_key(s["canonical_name"])
            if k:
                by_norm[k].append(s)
        for k, group in by_norm.items():
            if len(group) < 2:
                continue
            group_sorted = sorted(group, key=lambda r: r["id"])
            for i in range(len(group_sorted) - 1):
                for j in range(i + 1, len(group_sorted)):
                    a, b = group_sorted[i], group_sorted[j]
                    pk = (int(a["id"]), int(b["id"]))
                    if pk not in seen_pairs:
                        seen_pairs.add(pk)
                        w, l = _pick_winner(a, b)
                        auto_pairs.append((w, l, "exact_alnum_dupe"))

        for id1, id2 in _EXPLICIT_AUTO_SAFE_PAIRS:
            if id1 in subjects and id2 in subjects:
                pk = (min(id1, id2), max(id1, id2))
                if pk not in seen_pairs:
                    seen_pairs.add(pk)
                    w, l = _pick_winner(subjects[id1], subjects[id2])
                    auto_pairs.append((w, l, "explicit_linal_gst_sync"))

        trgm_rows = conn.execute(
            text(
                """
                SELECT a.id AS id1, b.id AS id2,
                       round(similarity(lower(a.canonical_name), lower(b.canonical_name))::numeric, 3) AS sim
                FROM subjects a
                JOIN subjects b ON a.id < b.id
                WHERE similarity(lower(a.canonical_name), lower(b.canonical_name)) >= 0.85
                ORDER BY sim DESC, a.id, b.id
                """
            )
        ).mappings().all()

        for r in trgm_rows:
            id1, id2, sim = int(r["id1"]), int(r["id2"]), float(r["sim"])
            pk = (id1, id2)
            if pk in seen_pairs or id1 not in subjects or id2 not in subjects:
                continue
            seen_pairs.add(pk)
            a, b = subjects[id1], subjects[id2]
            is_safe, reason = _classify_subject_pair(a, b, sim)
            if is_safe:
                w, l = _pick_winner(a, b)
                auto_pairs.append((w, l, reason))
            else:
                manual_review.append(
                    {
                        "id1": id1,
                        "name1": a["canonical_name"],
                        "gst1": int(a["gst_cnt"]),
                        "mat1": int(a["mat_app"]),
                        "id2": id2,
                        "name2": b["canonical_name"],
                        "gst2": int(b["gst_cnt"]),
                        "mat2": int(b["mat_app"]),
                        "similarity": sim,
                        "reason": reason,
                    }
                )

    _MANUAL_REVIEW_PATH.write_text(
        json.dumps(manual_review, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    merged_results: list[dict[str, Any]] = []
    if apply and auto_pairs:
        redirect_local: dict[int, int] = {}

        def _resolve_local(sid: int) -> int:
            while sid in redirect_local and redirect_local[sid] != sid:
                sid = redirect_local[sid]
            return sid

        for w, l, reason in auto_pairs:
            wid = _resolve_local(int(w["id"]))
            lid = _resolve_local(int(l["id"]))
            if wid == lid:
                continue
            with engine.begin() as conn:
                res = _merge_subject_pair(conn, wid, lid, reason, backup_path)
            if not res.get("skipped"):
                redirect_local[lid] = wid
                merged_results.append(res)

    return {
        "auto_safe_candidates": len(auto_pairs),
        "merged_applied": len(merged_results),
        "manual_review_saved": len(manual_review),
        "manual_review_path": str(_MANUAL_REVIEW_PATH),
        "pairs": [
            {
                "winner_id": int(w["id"]),
                "winner_name": w["canonical_name"],
                "loser_id": int(l["id"]),
                "loser_name": l["canonical_name"],
                "reason": reason,
            }
            for w, l, reason in auto_pairs
        ],
    }


def run_aliases_stage(engine, *, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        subjects = conn.execute(
            text("SELECT id, canonical_name, aliases FROM subjects ORDER BY id")
        ).mappings().all()
        redirects = {
            int(r["old_subject_id"]): int(r["canonical_subject_id"])
            for r in conn.execute(
                text("SELECT old_subject_id, canonical_subject_id FROM subject_redirects")
            ).mappings().all()
        }
        existing_norms = set(
            conn.execute(text("SELECT alias_norm FROM subject_aliases")).scalars().all()
        )

    def _resolve(sid: int) -> int:
        seen: set[int] = set()
        while sid in redirects and sid not in seen:
            seen.add(sid)
            sid = redirects[sid]
        return sid

    by_norm_id: dict[str, int] = {}
    planned: dict[str, dict[str, Any]] = {}

    def _plan(sid: int, alias: str, alias_type: str, priority: int, created_by: str) -> None:
        sid = _resolve(sid)
        a_str = str(alias or "").strip()[:255]
        a_norm = normalize_alias_key(a_str)[:255]
        if not a_str or not a_norm:
            return
        if alias_type in ("slang", "abbr", "typo") and sid == 24:
            return
        if alias_type != "official_variant" and a_norm in _GENERIC_ALIAS_BLOCKLIST:
            return
        if a_norm in existing_norms:
            return
        prev = planned.get(a_norm)
        if prev is None or priority > prev["priority"]:
            planned[a_norm] = {
                "subject_id": sid,
                "alias": a_str,
                "alias_norm": a_norm,
                "alias_type": alias_type,
                "priority": priority,
                "created_by": created_by,
            }

    for s in subjects:
        sid = int(s["id"])
        name = str(s["canonical_name"] or "").strip()
        norm = normalize_alias_key(name)
        if norm:
            by_norm_id[norm] = sid
        _plan(sid, name, "official_variant", 1000, "seed")

    for s in subjects:
        sid = int(s["id"])
        if sid == 24:
            continue
        for raw_a in s["aliases"] or []:
            a_str = str(raw_a or "").strip()
            a_norm = normalize_alias_key(a_str)
            if len(a_norm) < 2 or a_norm in _GENERIC_ALIAS_BLOCKLIST:
                continue
            _plan(sid, a_str, "official_variant", 850, "seed")

    slang_matched = 0
    slang_missing: list[str] = []
    for target_norm, entries in MAI_SLANG_SEED:
        sid = by_norm_id.get(target_norm)
        if sid is None:
            with engine.connect() as conn:
                row = conn.execute(
                    text("SELECT subject_id FROM subject_aliases WHERE alias_norm = :n LIMIT 1"),
                    {"n": target_norm},
                ).scalar_one_or_none()
            if row is not None:
                sid = _resolve(int(row))
        if sid is None:
            slang_missing.append(target_norm)
            continue
        slang_matched += 1
        for alias, alias_type, priority in entries:
            _plan(sid, alias, alias_type, priority, "seed")

    inserted = 0
    if apply and planned:
        batch = list(planned.values())
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            for i in range(0, len(batch), 250):
                chunk = batch[i : i + 250]
                res = conn.execute(
                    text(
                        """
                        INSERT INTO subject_aliases (subject_id, alias, alias_norm, alias_type, priority, created_by)
                        VALUES (:subject_id, :alias, :alias_norm, :alias_type, :priority, :created_by)
                        ON CONFLICT (alias_norm) DO NOTHING
                        """
                    ),
                    chunk,
                )
                inserted += int(res.rowcount or 0)

    return {
        "existing_aliases": len(existing_norms),
        "planned_new_aliases": len(planned),
        "inserted_new_aliases": inserted,
        "slang_groups_matched": slang_matched,
        "slang_groups_missing": slang_missing,
    }
