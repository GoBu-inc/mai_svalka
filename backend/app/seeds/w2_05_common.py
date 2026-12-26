"""Вспомогательные функции и этап `origin` для `backfill_w2_05_applicability` (<= 650 L)."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from app.config import settings
from app.services.subject_normalizer import normalize_alias_key

#: Шифр группы МАИ (вкл. И14 / М14О, исключая несуществующие 13 и 15..19).
_GROUP_CODE_RE = re.compile(
    r"(?<![a-zа-я0-9])([мm](1[0-24]|[1-9])\s*[оo0ввзз]\s*[-–]?\s*\d{3}[а-яa-z0-9\-]*)",
    re.IGNORECASE,
)
_GROUP_PREFIX_NORM_RE = re.compile(r"^([МM])(1[0-24]|[1-9])([ОO0ВЗ])(.*)$")
_CHECKPOINT_PATH = Path("/app/.state/w2_05_checkpoint.json")


def _sync_engine():
    return create_engine(
        settings.database_url.replace("+asyncpg", "+psycopg2"),
        pool_pre_ping=True,
        future=True,
    )


def _load_checkpoint() -> dict[str, Any]:
    if _CHECKPOINT_PATH.is_file():
        try:
            data = json.loads(_CHECKPOINT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"ep_done": {}}


def _save_checkpoint(cp: dict[str, Any]) -> None:
    _CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _CHECKPOINT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cp, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _CHECKPOINT_PATH)


def _backup_jsonl(path: Path, rec_type: str, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"type": rec_type, **data}, ensure_ascii=False, default=str) + "\n")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _normalize_group_code(raw: str) -> str:
    s = re.sub(r"\s+", "", raw.upper()).replace("–", "-")
    m = _GROUP_PREFIX_NORM_RE.match(s)
    if m:
        mid = "О" if m.group(3) in ("O", "0", "О") else m.group(3)
        s = f"М{m.group(2)}{mid}{m.group(4)}"
    else:
        s = s.replace("M", "М").replace("O", "О")
    return s[:40]


def run_origin_stage(engine, *, apply: bool, backup_path: Path) -> dict[str, Any]:
    with engine.connect() as conn:
        inst_rows = conn.execute(text("SELECT id, number FROM institutes")).all()
        inst_by_number = {int(num): int(iid) for iid, num in inst_rows}

        dept_rows = conn.execute(text("SELECT id, institute_id FROM departments")).all()
        inst_by_dept = {int(did): int(iid) for did, iid in dept_rows if iid is not None}

        teacher_rows = conn.execute(
            text("SELECT id, department_id, subjects_json FROM teachers")
        ).all()
        dept_by_teacher = {
            int(tid): int(did) if did is not None else None for tid, did, _ in teacher_rows
        }

        mat_rows = conn.execute(
            text(
                """
                SELECT m.id, m.moderation_status, m.institute_id, m.teacher_id, m.subject_id,
                       m.title, m.description, m.origin_institute_id, m.origin_department_id,
                       m.origin_teacher_id, m.origin_group_code,
                       (SELECT string_agg(COALESCE(q.url, '') || ' ' || COALESCE(q.file_url, '') || ' ' || COALESCE(q.title, ''), ' ')
                        FROM scraped_items_queue q WHERE q.material_id = m.id) AS queue_hint
                FROM materials m
                WHERE m.moderation_status IN ('approved', 'pending')
                ORDER BY m.id
                """
            )
        ).mappings().all()

        subj_alias_rows = conn.execute(
            text(
                "SELECT sa.alias_norm, sa.subject_id FROM subject_aliases sa "
                "UNION ALL "
                "SELECT lower(replace(btrim(s.canonical_name), 'ё', 'е')), s.id FROM subjects s"
            )
        ).all()
        subj_by_norm: dict[str, int] = {}
        for norm_k, sid in subj_alias_rows:
            k = normalize_alias_key(norm_k)
            if k and k not in subj_by_norm:
                subj_by_norm[k] = int(sid)

        gst_pairs = conn.execute(
            text(
                "SELECT DISTINCT subject_id, teacher_id FROM group_subject_teachers "
                "WHERE teacher_id IS NOT NULL"
            )
        ).all()
        mat_pairs = conn.execute(
            text(
                "SELECT DISTINCT subject_id, teacher_id FROM materials "
                "WHERE moderation_status = 'approved' AND subject_id IS NOT NULL AND teacher_id IS NOT NULL"
            )
        ).all()

    updates: list[dict[str, Any]] = []
    stats = Counter()
    origin_inst_approved = Counter()

    for r in mat_rows:
        mid = int(r["id"])
        origin_group: str | None = None
        origin_inst: int | None = None
        origin_dept: int | None = None
        origin_teacher: int | None = int(r["teacher_id"]) if r["teacher_id"] is not None else None

        haystack = " ".join(
            str(x or "") for x in (r["queue_hint"], r["title"], (r["description"] or "")[:500])
        )
        m_grp = _GROUP_CODE_RE.search(haystack)
        if m_grp:
            inst_num = int(m_grp.group(2))
            if inst_num in inst_by_number:
                origin_group = _normalize_group_code(m_grp.group(1))
                origin_inst = inst_by_number[inst_num]
                stats["by_group_code"] += 1

        if origin_teacher is not None:
            t_dept = dept_by_teacher.get(origin_teacher)
            if t_dept is not None:
                origin_dept = t_dept
                if origin_inst is None and t_dept in inst_by_dept:
                    origin_inst = inst_by_dept[t_dept]
                    stats["by_teacher_dept"] += 1

        if origin_inst is None and r["institute_id"] is not None:
            origin_inst = int(r["institute_id"])
            stats["by_direct_institute_id"] += 1

        if origin_inst is None:
            stats["honest_null_origin"] += 1

        if r["moderation_status"] == "approved" and origin_inst is not None:
            origin_inst_approved[origin_inst] += 1

        changed = (
            r["origin_institute_id"] != origin_inst
            or r["origin_department_id"] != origin_dept
            or r["origin_teacher_id"] != origin_teacher
            or r["origin_group_code"] != origin_group
        )
        if changed:
            updates.append(
                {
                    "id": mid,
                    "oi": origin_inst,
                    "od": origin_dept,
                    "ot": origin_teacher,
                    "og": origin_group,
                }
            )

    st_set: set[tuple[int, int]] = set()
    for sid, tid in gst_pairs:
        st_set.add((int(sid), int(tid)))
    for sid, tid in mat_pairs:
        st_set.add((int(sid), int(tid)))
    for tid, _did, subjs in teacher_rows:
        if not subjs or not isinstance(subjs, list):
            continue
        for raw_s in subjs:
            k = normalize_alias_key(raw_s)
            sid = subj_by_norm.get(k)
            if sid is not None:
                st_set.add((sid, int(tid)))

    direct_i8 = sum(
        1 for r in mat_rows if r["moderation_status"] == "approved" and r["institute_id"] == 8
    )
    origin_i8 = origin_inst_approved.get(8, 0)
    if origin_i8 > direct_i8:
        print(
            f"[origin] WARNING: origin_i8={origin_i8} > direct_i8={direct_i8}; "
            "перепроверяем сигналы по шифру группы!",
            flush=True,
        )

    if apply:
        if updates:
            _backup_jsonl(
                backup_path,
                "origin_updates_summary",
                {"count": len(updates), "direct_i8": direct_i8, "origin_i8": origin_i8},
            )
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            for i in range(0, len(updates), 200):
                batch = updates[i : i + 200]
                conn.execute(
                    text(
                        """
                        UPDATE materials
                        SET origin_institute_id = :oi,
                            origin_department_id = :od,
                            origin_teacher_id = :ot,
                            origin_group_code = :og
                        WHERE id = :id
                        """
                    ),
                    batch,
                )
            conn.execute(text("DELETE FROM subject_teachers"))
            st_list = [{"sid": s, "tid": t} for s, t in sorted(st_set)]
            for i in range(0, len(st_list), 500):
                conn.execute(
                    text(
                        "INSERT INTO subject_teachers (subject_id, teacher_id) "
                        "VALUES (:sid, :tid) ON CONFLICT DO NOTHING"
                    ),
                    st_list[i : i + 500],
                )

    return {
        "materials_scanned": len(mat_rows),
        "materials_to_update": len(updates),
        "materials_updated": len(updates) if apply else 0,
        "signals": dict(stats),
        "origin_i8_approved": origin_i8,
        "direct_i8_approved": direct_i8,
        "origin_by_inst_approved": dict(sorted(origin_inst_approved.items())),
        "subject_teachers_pairs": len(st_set),
    }
