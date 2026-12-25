"""CLI-скрипт W2-04: дедупликация `subjects`, заполнение `subject_aliases`,
бэкфилл `material_phashes`, дедуп `teacher_reviews` и точных текстовых дублей.

Бюджет DeepSeek: **0** (только чистый stdlib, PostgreSQL, MinIO, PyMuPDF/Pillow).
По умолчанию работает в режиме `--dry-run`.

Использование:
    python -m app.seeds.dedup_w2_04_subjects_and_media --dry-run --stage all
    python -m app.seeds.dedup_w2_04_subjects_and_media --apply --stage all
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from app.config import settings
from app.services.ai_cache import bump_ai_cache_epoch_sync
from app.services.outbox import stage_delete_minio_object_sync
from app.services.subject_normalizer import (
    MAI_SLANG_SEED,
    normalize_alias_key,
)
from app.services.ugc_dedup import dhash_bands, dhash_from_bytes, dhash_from_pdf_bytes, phash_hex
from app.storage import client as get_minio_client
from mai_common.text_dedup import (
    normalized_text_sha256,
    simhash_hamming,
    strip_material_service_text,
    text_simhash64,
)

#: Хардкод-ID из существующих смоук/E2E-тестов: никогда не отклонять автоматически.
_PROTECTED_MATERIAL_IDS: frozenset[int] = frozenset({659, 661, 1078, 1567, 2669})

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
        (2, 28),  # Линейная алгебра и геометрия <-> Линейная алгебра и аналитическая геометрия
    }
)

_NUMBER_RE = re.compile(r"\b\d+\b")
_WORD_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")
_PHASH_CHECKPOINT_PATH = Path("/app/.state/w2_04_phash_checkpoint.json")
_MANUAL_REVIEW_PATH = Path("/tmp/w2_04_subjects_manual_review.json")
_TEXT_DUPES_REPORT_PATH = Path("/tmp/w2_04_text_dupes_report.json")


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
    # Разные числа (части/семестры) — НИКОГДА не сливаем автоматически.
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

    # Переносим department_id и legacy aliases на winner, если у winner их нет.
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

    # Перенос subject_aliases.
    conn.execute(
        text(
            "UPDATE subject_aliases SET subject_id = :w "
            "WHERE subject_id = :l "
            "  AND alias_norm NOT IN (SELECT alias_norm FROM subject_aliases WHERE subject_id = :w)"
        ),
        {"w": winner_id, "l": loser_id},
    )
    conn.execute(text("DELETE FROM subject_aliases WHERE subject_id = :l"), {"l": loser_id})

    # Зеркалирование canonical_name и legacy aliases loser в subject_aliases.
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

    # Цепочка subject_redirects.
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

    # Перенос всех FK-таблиц.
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
                    source_kind, source_url, source_sha256, is_core_general
                )
                SELECT program_id, :w, annotation_excerpt, annotation_embedding,
                       source_kind, source_url, source_sha256, is_core_general
                FROM study_program_subjects
                WHERE subject_id = :l
                ON CONFLICT (program_id, subject_id) DO NOTHING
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

    # Бес-FK таблица anon_favorites.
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

    # Жёсткая проверка: 0 оставшихся FK на loser_id.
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

        # 1. Alnum-дубли.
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

        # 2. Явная пара Линала (2 <-> 28).
        for id1, id2 in _EXPLICIT_AUTO_SAFE_PAIRS:
            if id1 in subjects and id2 in subjects:
                pk = (min(id1, id2), max(id1, id2))
                if pk not in seen_pairs:
                    seen_pairs.add(pk)
                    w, l = _pick_winner(subjects[id1], subjects[id2])
                    auto_pairs.append((w, l, "explicit_linal_gst_sync"))

        # 3. Near-дубли pg_trgm >= 0.85.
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
        # Отслеживаем уже удалённые ID на случай транзитивных пар (напр. A->B, B->C).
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

    summary = {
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
    return summary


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

    # 1. Зеркало canonical_name (priority=1000).
    for s in subjects:
        sid = int(s["id"])
        name = str(s["canonical_name"] or "").strip()
        norm = normalize_alias_key(name)
        if norm:
            by_norm_id[norm] = sid
        _plan(sid, name, "official_variant", 1000, "seed")

    # 2. Legacy subjects.aliases (priority=850).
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

    # 3. Стартовый словарь MAI_SLANG_SEED.
    slang_matched = 0
    slang_missing: list[str] = []
    for target_norm, entries in MAI_SLANG_SEED:
        sid = by_norm_id.get(target_norm)
        if sid is None:
            # Фолбэк через existing alias_norm.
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


def _load_phash_checkpoint() -> dict[str, str]:
    if _PHASH_CHECKPOINT_PATH.is_file():
        try:
            data = json.loads(_PHASH_CHECKPOINT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_phash_checkpoint(data: dict[str, str]) -> None:
    _PHASH_CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PHASH_CHECKPOINT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _PHASH_CHECKPOINT_PATH)


def run_phashes_stage(engine, *, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id AS material_id,
                       mf.id AS file_id,
                       mf.storage_key,
                       mf.mime_type
                FROM materials m
                JOIN LATERAL (
                    SELECT f.id, f.storage_key, f.mime_type
                    FROM material_files f
                    WHERE f.material_id = m.id
                    ORDER BY CASE WHEN f.mime_type LIKE 'image/%' THEN 0
                                  WHEN f.mime_type = 'application/pdf' THEN 1
                                  ELSE 2 END,
                             f.id ASC
                    LIMIT 1
                ) mf ON true
                WHERE m.moderation_status IN ('approved', 'pending')
                  AND (
                      m.source_kind IN ('photo','scan','handwritten')
                      OR m.tags && ARRAY['photo-material','scan-material']::varchar[]
                      OR EXISTS (
                          SELECT 1 FROM material_files mf2
                          WHERE mf2.material_id = m.id AND mf2.mime_type LIKE 'image/%'
                      )
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM material_phashes mp WHERE mp.material_id = m.id
                  )
                ORDER BY m.id
                """
            )
        ).mappings().all()

    total = len(rows)
    if not apply:
        by_mime: dict[str, int] = defaultdict(int)
        for r in rows:
            by_mime[str(r["mime_type"] or "unknown")] += 1
        return {"missing_media_total": total, "by_mime": dict(by_mime), "computed": 0}

    checkpoint = _load_phash_checkpoint()
    client = get_minio_client()
    bucket = settings.minio_bucket

    computed = 0
    skipped_non_visual = 0
    failed = 0
    pending_inserts: list[dict[str, Any]] = []
    started = time.monotonic()

    def _flush_batch() -> None:
        nonlocal computed
        if not pending_inserts:
            return
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60000'"))
            res = conn.execute(
                text(
                    "INSERT INTO material_phashes (material_id, phash, b0, b1, b2, b3, b4, b5, b6) "
                    "VALUES (:mid, :ph, :b0, :b1, :b2, :b3, :b4, :b5, :b6) "
                    "ON CONFLICT (material_id) DO NOTHING"
                ),
                pending_inserts,
            )
            computed += int(res.rowcount or 0)
        pending_inserts.clear()
        _save_phash_checkpoint(checkpoint)

    for idx, r in enumerate(rows, 1):
        mid = int(r["material_id"])
        mid_key = str(mid)
        if checkpoint.get(mid_key) in ("skipped_non_visual", "failed_corrupt"):
            if checkpoint[mid_key] == "skipped_non_visual":
                skipped_non_visual += 1
            else:
                failed += 1
            continue

        mime = str(r["mime_type"] or "").lower()
        key = str(r["storage_key"] or "")
        if not key or (not mime.startswith("image/") and mime != "application/pdf"):
            skipped_non_visual += 1
            checkpoint[mid_key] = "skipped_non_visual"
            continue

        raw_bytes = b""
        resp = None
        try:
            resp = client.get_object(bucket, key)
            raw_bytes = resp.read()
        except Exception as exc:
            print(f"[phashes] MinIO read error mid={mid} key={key}: {exc}", flush=True)
            failed += 1
            continue
        finally:
            if resp is not None:
                try:
                    resp.close()
                    resp.release_conn()
                except Exception:
                    pass

        try:
            if mime.startswith("image/"):
                val = dhash_from_bytes(raw_bytes)
            else:
                val = dhash_from_pdf_bytes(raw_bytes)
        finally:
            del raw_bytes

        if val is None:
            failed += 1
            checkpoint[mid_key] = "failed_corrupt"
            continue

        b0, b1, b2, b3, b4, b5, b6 = dhash_bands(val)
        pending_inserts.append(
            {
                "mid": mid,
                "ph": phash_hex(val),
                "b0": b0,
                "b1": b1,
                "b2": b2,
                "b3": b3,
                "b4": b4,
                "b5": b5,
                "b6": b6,
            }
        )
        checkpoint[mid_key] = "ok"

        if len(pending_inserts) >= 50:
            _flush_batch()
            gc.collect()
            elapsed = max(0.1, time.monotonic() - started)
            print(
                f"[phashes] {idx}/{total} computed={computed} skipped={skipped_non_visual} "
                f"failed={failed} rate={idx/elapsed:.1f}/s",
                flush=True,
            )

    _flush_batch()
    gc.collect()
    return {
        "missing_media_total": total,
        "computed": computed,
        "skipped_non_visual": skipped_non_visual,
        "failed": failed,
    }


def run_reviews_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, teacher_id, source_url, raw_text, rating, review_date,
                       review_hash, moderation_status, created_at
                FROM teacher_reviews
                ORDER BY teacher_id, id
                """
            )
        ).mappings().all()

    groups: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        norm = _SPACE_RE.sub(" ", str(r["raw_text"] or "").strip().lower().replace("ё", "е"))
        groups[(int(r["teacher_id"]), norm)].append(dict(r))

    to_delete: list[dict[str, Any]] = []
    touched_teachers: set[int] = set()
    dupe_groups = 0

    for (tid, _), grp in groups.items():
        if len(grp) < 2:
            continue
        dupe_groups += 1
        grp.sort(
            key=lambda x: (
                1 if (x["moderation_status"] or "approved") == "approved" else 0,
                1 if x["rating"] is not None else 0,
                1 if x["review_date"] is not None else 0,
                -int(x["id"]),
            ),
            reverse=True,
        )
        winner = grp[0]
        for loser in grp[1:]:
            loser_copy = dict(loser)
            loser_copy["winner_id"] = int(winner["id"])
            to_delete.append(loser_copy)
            touched_teachers.add(tid)

    deleted_count = 0
    if apply and to_delete:
        for item in to_delete:
            _backup_jsonl(backup_path, "teacher_review_delete", item)
        del_ids = [int(x["id"]) for x in to_delete]
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            res = conn.execute(
                text("DELETE FROM teacher_reviews WHERE id = ANY(:ids)"),
                {"ids": del_ids},
            )
            deleted_count = int(res.rowcount or 0)
            for tid in sorted(touched_teachers):
                conn.execute(
                    text(
                        """
                        UPDATE teachers t
                        SET reviews_count = COALESCE(r.cnt, 0),
                            reviews_hash = r.calc,
                            updated_at = now()
                        FROM (
                            SELECT count(*) AS cnt,
                                   md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc
                            FROM teacher_reviews
                            WHERE teacher_id = :tid
                              AND moderation_status = 'approved'
                        ) r
                        WHERE t.id = :tid
                        """
                    ),
                    {"tid": tid},
                )

    return {
        "dupe_groups": dupe_groups,
        "excess_rows": len(to_delete),
        "deleted_rows": deleted_count,
        "touched_teachers": len(touched_teachers),
    }


def run_text_dupes_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT m.id, m.title, m.subject_id, m.institute_id, m.origin_institute_id,
                       m.downloads, m.vision_summary, m.content_text,
                       EXISTS (
                           SELECT 1 FROM material_files mf
                           WHERE mf.material_id = m.id
                             AND mf.sanitization_status = 'clean'
                             AND mf.mime_type NOT IN ('text/markdown', 'text/plain')
                       ) AS has_clean_binary,
                       (
                           SELECT array_agg(mf.storage_key) FROM material_files mf
                           WHERE mf.material_id = m.id
                       ) AS file_keys
                FROM materials m
                WHERE m.moderation_status = 'approved'
                  AND length(coalesce(m.content_text, '')) >= 300
                ORDER BY m.id
                """
            )
        ).mappings().all()

    by_sha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    simhashes: list[tuple[int, str, int, str]] = []  # (id, sha, simhash, title)

    for r in rows:
        body = strip_material_service_text(r["content_text"])
        if len(body) < 200:
            continue
        sha = normalized_text_sha256(r["content_text"])
        sh = text_simhash64(body)
        rec = dict(r)
        rec["body_len"] = len(body)
        rec["sha256"] = sha
        rec["simhash64"] = sh
        by_sha[sha].append(rec)
        simhashes.append((int(r["id"]), sha, sh, str(r["title"] or "")))

    exact_groups = [g for g in by_sha.values() if len(g) > 1]

    # Поиск near-дублей (Hamming 1..3, но разный sha256) через 4x16-битных бакета.
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (_mid, _sha, sh, _title) in enumerate(simhashes):
        for band in range(4):
            key = (band, (sh >> (band * 16)) & 0xFFFF)
            buckets[key].append(idx)

    near_pairs_seen: set[tuple[int, int]] = set()
    near_dupes: list[dict[str, Any]] = []
    for idx, (mid, sha, sh, title) in enumerate(simhashes):
        candidates: set[int] = set()
        for band in range(4):
            key = (band, (sh >> (band * 16)) & 0xFFFF)
            for other_idx in buckets[key]:
                if other_idx > idx:
                    candidates.add(other_idx)
        for other_idx in candidates:
            omid, osha, osh, otitle = simhashes[other_idx]
            if sha == osha:
                continue
            dist = simhash_hamming(sh, osh)
            if 1 <= dist <= 3:
                pk = (min(mid, omid), max(mid, omid))
                if pk not in near_pairs_seen:
                    near_pairs_seen.add(pk)
                    near_dupes.append(
                        {
                            "id1": pk[0],
                            "title1": title if mid == pk[0] else otitle,
                            "id2": pk[1],
                            "title2": otitle if omid == pk[1] else title,
                            "hamming_distance": dist,
                        }
                    )

    _TEXT_DUPES_REPORT_PATH.write_text(
        json.dumps(
            {
                "exact_groups": [
                    [{"id": x["id"], "title": x["title"], "body_len": x["body_len"]} for x in g]
                    for g in exact_groups
                ],
                "near_dupes_hamming_1_3": near_dupes,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    rejected: list[dict[str, Any]] = []
    skipped_protected: list[int] = []

    def _winner_key(x: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        return (
            1 if x["has_clean_binary"] else 0,
            1 if x["id"] in _PROTECTED_MATERIAL_IDS else 0,
            1 if (x["vision_summary"] or "").strip() else 0,
            1 if x["subject_id"] not in (None, 24) else 0,
            1 if x["institute_id"] is not None else 0,
            int(x["downloads"] or 0),
        )

    for grp in exact_groups:
        grp_sorted = sorted(grp, key=lambda x: (_winner_key(x), -int(x["id"])), reverse=True)
        winner = grp_sorted[0]
        for loser in grp_sorted[1:]:
            lid = int(loser["id"])
            wid = int(winner["id"])
            if lid in _PROTECTED_MATERIAL_IDS:
                skipped_protected.append(lid)
                continue
            if apply:
                _backup_jsonl(
                    backup_path,
                    "text_dupe_reject",
                    {
                        "winner_id": wid,
                        "loser_id": lid,
                        "loser_title": loser["title"],
                        "sha256": loser["sha256"],
                        "file_keys": list(loser.get("file_keys") or []),
                    },
                )
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '60000'"))
                    keys = [k for k in (loser.get("file_keys") or []) if k]
                    # Проверяем, что ключ не разделяется с другим материалом.
                    unique_keys: list[str] = []
                    for key in keys:
                        shared = conn.execute(
                            text(
                                "SELECT count(*) FROM material_files "
                                "WHERE storage_key = :k AND material_id <> :lid"
                            ),
                            {"k": key, "lid": lid},
                        ).scalar_one()
                        if int(shared or 0) == 0:
                            unique_keys.append(key)

                    conn.execute(text("DELETE FROM document_chunks WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(text("DELETE FROM material_files WHERE material_id = :lid"), {"lid": lid})
                    conn.execute(
                        text(
                            """
                            UPDATE materials
                            SET moderation_status = 'rejected',
                                moderation_note = :note,
                                chunk_count = 0,
                                updated_at = now()
                            WHERE id = :lid
                            """
                        ),
                        {"lid": lid, "note": f"W2-04: точный текстовый дубль материала #{wid}"},
                    )
                    for key in unique_keys:
                        stage_delete_minio_object_sync(
                            conn,
                            storage_key=key,
                            material_id=lid,
                            reason="w2_04_text_dupe",
                        )
            rejected.append({"winner_id": wid, "loser_id": lid, "loser_title": loser["title"]})

    return {
        "scanned_materials": len(simhashes),
        "exact_dupe_groups": len(exact_groups),
        "exact_dupes_found": len(rejected),
        "exact_dupes_rejected": len(rejected) if apply else 0,
        "skipped_protected": skipped_protected,
        "near_dupes_hamming_1_3": len(near_dupes),
        "report_path": str(_TEXT_DUPES_REPORT_PATH),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="W2-04: синонимы и дедупликация")
    parser.add_argument("--dry-run", action="store_true", help="Только анализ (по умолчанию)")
    parser.add_argument("--apply", action="store_true", help="Применить изменения в БД")
    parser.add_argument(
        "--stage",
        choices=("all", "subjects", "aliases", "phashes", "reviews", "text-dupes"),
        default="all",
    )
    args = parser.parse_args()
    apply = bool(args.apply)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/w2_04_backup_{ts}.jsonl")

    engine = _sync_engine()
    result: dict[str, Any] = {"mode": "apply" if apply else "dry-run", "stage": args.stage}
    if apply:
        result["backup_path"] = str(backup_path)

    if args.stage in ("all", "subjects"):
        result["subjects"] = run_subjects_stage(engine, apply=apply, backup_path=backup_path)
    if args.stage in ("all", "aliases"):
        result["aliases"] = run_aliases_stage(engine, apply=apply)
    if args.stage in ("all", "phashes"):
        result["phashes"] = run_phashes_stage(engine, apply=apply)
    if args.stage in ("all", "reviews"):
        result["reviews"] = run_reviews_stage(engine, apply=apply, backup_path=backup_path)
    if args.stage in ("all", "text-dupes"):
        result["text_dupes"] = run_text_dupes_stage(engine, apply=apply, backup_path=backup_path)

    if apply:
        bump_ai_cache_epoch_sync()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
