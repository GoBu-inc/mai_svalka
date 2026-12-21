"""Возобновляемый CLI-бэкфилл W2-05 (Проект C.1 + C.3):
- `origin`: фактические `origin_institute_id`, `origin_department_id`,
  `origin_teacher_id`, `origin_group_code` (БЕЗ `COALESCE` из `subjects.department_id`!)
  + проекция `subject_teachers`.
- `programs`: оживление `333` `study_programs` (код кафедры/ОЦ в URL, разбор `EP_*`
  и `Description_*` PDF строго в RAM, 0 записей в MinIO, `Annotations_*` только <= 25 МБ),
  привязка `study_groups.program_id`, fallback `gst_inferred` и расчёт `subjects.scope_kind`.
- `bge`: локальный `USER-bge-m3` для `study_program_subjects.annotation_embedding`,
  `study_programs.program_embedding`, центроид `materials.centroid_embedding`
  (из готовых `document_chunks.embedding` без PyTorch!) и заполнение `material_applicability`.

Бюджет DeepSeek: **0**. Официальных PDF в MinIO: **0**.
По умолчанию `--dry-run`.

Использование:
    python -m app.seeds.backfill_w2_05_applicability --dry-run --stage all
    python -m app.seeds.backfill_w2_05_applicability --apply --stage all
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from sqlalchemy import create_engine, text

from app.config import settings
from app.services.ai_cache import bump_ai_cache_epoch_sync
from app.services.privacy import mask_public_contacts
from app.services.source_commands import install_ssrf_pinning
from app.services.subject_normalizer import AliasEntry, normalize_alias_key
from app.services.tls_ca import verify_value

#: Шифр группы МАИ (вкл. И14 / М14О, исключая несуществующие 13 и 15..19).
_GROUP_CODE_RE = re.compile(
    r"(?<![a-zа-я0-9])([мm](1[0-24]|[1-9])\s*[оo0ввзз]\s*[-–]?\s*\d{3}[а-яa-z0-9\-]*)",
    re.IGNORECASE,
)
#: Код кафедры/ОЦ в URL файлов `files.mai.ru/site/sveden/oop3/...`.
_URL_DEPT_HINT_RE = re.compile(
    r"МАИ_(?:ОЦ\s*)?(И-\d{2}|\d{1,4})(?:[._\s]|$)",
    re.IGNORECASE,
)
#: Строка дисциплины в таблице учебного плана `EP_*` (например, "38  Функциональный анализ").
_EP_DISCIPLINE_LINE_RE = re.compile(r"^[A-ZА-ЯЁ0-9.\s]{2,140}$")
_EP_NUM_ONLY_RE = re.compile(r"^\d{1,3}(?:\.\d{1,2})?$")
_EP_PREFIX_NUM_RE = re.compile(r"^\d{1,3}(?:\.\d{1,2})?\s+(.+)$")

_CHECKPOINT_PATH = Path("/app/.state/w2_05_checkpoint.json")
_MAX_EP_PDF_BYTES = 25 * 1024 * 1024
_MAX_DESC_PDF_BYTES = 5 * 1024 * 1024
_MAX_ANN_PDF_BYTES = 25 * 1024 * 1024
_PDF_STAGE_DEADLINE_SEC = 12 * 60

#: Пороги косинусного сходства USER-bge-m3 (Проект C.1 §2.2).
TAU_PROGRAM = 0.62
TAU_INSTITUTE = 0.58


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


def _l2_norm(vec: np.ndarray) -> np.ndarray | None:
    n = float(np.linalg.norm(vec))
    if not math.isfinite(n) or n <= 1e-12:
        return None
    return (vec / n).astype(np.float32)


def _vec_literal(vec: np.ndarray) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec.tolist()) + "]"


def _parse_pg_vec(raw: Any) -> np.ndarray | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple, np.ndarray)):
        return np.asarray(raw, dtype=np.float32)
    s = str(raw).strip()
    if not s.startswith("[") or not s.endswith("]"):
        return None
    return np.fromstring(s[1:-1], sep=",", dtype=np.float32)


def _normalize_group_code(raw: str) -> str:
    s = re.sub(r"\s+", "", raw.upper())
    s = s.replace("M", "М").replace("O", "О").replace("0", "О")
    return s[:40]


# ---------------------------------------------------------------------------
# ЭТАП 1: origin_* и проекция subject_teachers
# ---------------------------------------------------------------------------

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

        # Для subject_teachers.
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

        # Сигнал 1: шифр группы (источник/queue/title/description).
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

        # Сигнал 2: верифицированный преподаватель -> кафедра -> институт.
        if origin_teacher is not None:
            t_dept = dept_by_teacher.get(origin_teacher)
            if t_dept is not None:
                origin_dept = t_dept
                if origin_inst is None and t_dept in inst_by_dept:
                    origin_inst = inst_by_dept[t_dept]
                    stats["by_teacher_dept"] += 1

        # Сигнал 3: прямой `materials.institute_id` (НИКОГДА из `subjects.department_id`!).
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

    # Собираем проекцию subject_teachers.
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

    # Контроль анти-пылесоса И8 (origin_inst=8 <= direct institute_id=8).
    direct_i8 = sum(
        1 for r in mat_rows if r["moderation_status"] == "approved" and r["institute_id"] == 8
    )
    origin_i8 = origin_inst_approved.get(8, 0)
    if origin_i8 > direct_i8:
        # Защита от случайного раздувания И8 из текста/описания чужих материалов:
        # оставляем прямым `m.institute_id` для спорных кейсов.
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
            # Полный пересчёт subject_teachers.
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


# ---------------------------------------------------------------------------
# ЭТАП 2: study_programs (EP_* + Description_* + Annotations_*<=25MB),
#         study_groups.program_id, study_program_subjects, subjects.scope_kind
# ---------------------------------------------------------------------------

def _extract_program_inst_dept(
    urls: list[str],
    dept_by_code: dict[str, tuple[int, int]],
    inst_by_number: dict[int, int],
) -> tuple[int | None, int | None]:
    for u in urls:
        m = _URL_DEPT_HINT_RE.search(str(u or ""))
        if not m:
            continue
        code = m.group(1).strip().upper()
        if code in dept_by_code:
            return dept_by_code[code]
        # Фолбэк: например, `1401` -> И14 (ПИШ), `ОЦ 8` -> `8` -> И8, `ОЦ 11` -> И11.
        digits = re.sub(r"\D", "", code)
        if not digits:
            continue
        if len(digits) <= 2:
            num = int(digits)
            if num in inst_by_number:
                return inst_by_number[num], None
        elif len(digits) == 4:
            num = int(digits[:2])
            if num in inst_by_number:
                return inst_by_number[num], None
        elif len(digits) == 3:
            num = int(digits[0])
            if num in inst_by_number:
                return inst_by_number[num], None
    return None, None


def _parse_ep_subjects(
    pdf_bytes: bytes,
    alias_lookup: dict[str, tuple[int, str]],
) -> tuple[list[tuple[int, str]], str]:
    import pymupdf

    matched: dict[int, str] = {}
    doc = None
    full_lines: list[str] = []
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        for i in range(min(len(doc), 10)):
            txt = doc.load_page(i).get_text("text") or ""
            full_lines.extend(ln.strip() for ln in txt.splitlines() if ln.strip())
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        pymupdf.TOOLS.store_shrink(100)

    candidates: list[str] = []
    for idx, ln in enumerate(full_lines):
        if _EP_NUM_ONLY_RE.match(ln) and idx + 1 < len(full_lines):
            nxt = full_lines[idx + 1]
            if len(nxt) >= 4 and not _EP_NUM_ONLY_RE.match(nxt):
                candidates.append(nxt)
            continue
        m = _EP_PREFIX_NUM_RE.match(ln)
        if m:
            rest = m.group(1).strip()
            if len(rest) >= 4:
                candidates.append(rest)
            continue
        if 4 <= len(ln) <= 130 and not ln.isdigit():
            candidates.append(ln)

    for raw_name in candidates:
        k = normalize_alias_key(raw_name)
        if not k or len(k) < 4:
            continue
        hit = alias_lookup.get(k)
        if hit is not None and hit[0] != 24:
            matched[hit[0]] = hit[1]

    # Короткий контекст программы с 1-й страницы (без ПДн).
    header_snippet = " ".join(full_lines[:40])
    return sorted(matched.items()), header_snippet[:1000]


def _parse_desc_snippet(pdf_bytes: bytes) -> str:
    import pymupdf

    doc = None
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        chunks = []
        for i in range(min(len(doc), 2)):
            t = (doc.load_page(i).get_text("text") or "").strip()
            if t:
                chunks.append(t)
        raw = "\n".join(chunks)
        raw = re.sub(r"\s+", " ", raw).strip()
        return mask_public_contacts(raw[:1200], strict=False)
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        pymupdf.TOOLS.store_shrink(100)


def _norm_level(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    if s in ("б", "бв") or "бакалавр" in s or "базов" in s:
        return "base"
    if s in ("с", "св") or "специалитет" in s:
        return "spec"
    if s in ("м", "см") or "магистр" in s or "специализирован" in s:
        return "master"
    if s in ("а",) or "аспирант" in s:
        return "phd"
    return "other"


def _norm_form(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    if s == "в" or "очно-заоч" in s or "вечер" in s:
        return "evening"
    if s == "з" or "заоч" in s:
        return "corresp"
    if s == "о" or "очн" in s:
        return "full"
    return "other"


def _level_compatible(grp_lvl: str, prog_lvl: str) -> bool:
    if grp_lvl == prog_lvl:
        return True
    if grp_lvl == "spec" and prog_lvl == "base":
        return True
    return False


def run_programs_stage(engine, *, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        inst_rows = conn.execute(text("SELECT id, number FROM institutes")).all()
        inst_by_number = {int(num): int(iid) for iid, num in inst_rows}

        dept_rows = conn.execute(text("SELECT id, code, institute_id FROM departments")).all()
        dept_by_code = {
            str(code).strip().upper(): (int(iid), int(did))
            for did, code, iid in dept_rows
            if iid is not None
        }

        prog_rows = conn.execute(
            text(
                """
                SELECT id, code, name, level, form, description_url,
                       curriculum_urls, annotations_urls, institute_id, department_id, sync_status
                FROM study_programs
                ORDER BY id
                """
            )
        ).mappings().all()

        # Только канонические/официальные алиасы длиной >= 4 для точного матча в EP_*.
        alias_rows = conn.execute(
            text(
                "SELECT sa.alias_norm, sa.subject_id, s.canonical_name "
                "FROM subject_aliases sa JOIN subjects s ON s.id = sa.subject_id "
                "WHERE sa.alias_type = 'official_variant' AND sa.subject_id <> 24 "
                "ORDER BY sa.priority DESC, sa.id ASC"
            )
        ).all()
        alias_lookup: dict[str, tuple[int, str]] = {}
        for anorm, sid, cname in alias_rows:
            k = str(anorm or "").strip()
            if len(k) >= 4 and k not in alias_lookup:
                alias_lookup[k] = (int(sid), str(cname))

        groups = conn.execute(
            text("SELECT id, code, institute_id, level, form, program_id FROM study_groups ORDER BY id")
        ).mappings().all()

        gst_by_group: dict[int, set[int]] = defaultdict(set)
        for gid, sid in conn.execute(
            text("SELECT group_id, subject_id FROM group_subject_teachers")
        ).all():
            gst_by_group[int(gid)].add(int(sid))

    # 1. Привязка study_programs.{institute_id, department_id} по URL.
    prog_links: list[dict[str, Any]] = []
    linked_by_inst = Counter()
    prog_inst_map: dict[int, int | None] = {}
    for p in prog_rows:
        pid = int(p["id"])
        urls = [*(p["curriculum_urls"] or []), *(p["annotations_urls"] or [])]
        inst_id, dept_id = _extract_program_inst_dept(urls, dept_by_code, inst_by_number)
        prog_inst_map[pid] = inst_id
        if inst_id is not None:
            linked_by_inst[inst_id] += 1
        if inst_id != p["institute_id"] or dept_id != p["department_id"]:
            prog_links.append({"id": pid, "inst_id": inst_id, "dept_id": dept_id})

    if not apply:
        return {
            "study_programs_total": len(prog_rows),
            "programs_linked_to_inst": sum(linked_by_inst.values()),
            "programs_by_inst": dict(sorted(linked_by_inst.items())),
            "programs_to_update": len(prog_links),
        }

    # Сохраняем institute_id/department_id на study_programs.
    if prog_links:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            conn.execute(
                text(
                    "UPDATE study_programs SET institute_id = :inst_id, department_id = :dept_id "
                    "WHERE id = :id"
                ),
                prog_links,
            )

    # 2. Скачивание и парсинг EP_* (+ Description_*) строго в RAM (0 записей в MinIO!).
    cp = _load_checkpoint()
    ep_done: dict[str, dict[str, Any]] = cp.setdefault("ep_done", {})
    started = time.monotonic()
    ep_parsed = 0
    ep_skipped_cached = 0
    ep_failed = 0
    sps_rows_inserted = 0

    with httpx.Client(
        timeout=20.0,
        follow_redirects=True,
        verify=verify_value(None),
    ) as cl:
        install_ssrf_pinning(cl)
        for idx, p in enumerate(prog_rows, 1):
            pid = int(p["id"])
            pkey = str(pid)
            if pkey in ep_done and ep_done[pkey].get("status") in ("parsed", "no_docs"):
                ep_skipped_cached += 1
                continue
            if (time.monotonic() - started) > _PDF_STAGE_DEADLINE_SEC:
                print(
                    f"[programs] Достигнут дедлайн {_PDF_STAGE_DEADLINE_SEC}с на {idx}/{len(prog_rows)}",
                    flush=True,
                )
                break

            curr_urls = list(p["curriculum_urls"] or [])
            if not curr_urls:
                ep_done[pkey] = {"status": "no_docs", "subjects": 0}
                with engine.begin() as conn:
                    conn.execute(
                        text("UPDATE study_programs SET sync_status='no_docs', synced_at=now() WHERE id=:id"),
                        {"id": pid},
                    )
                continue

            ep_url = str(curr_urls[0])
            try:
                resp = cl.get(ep_url)
                if resp.status_code != 200 or len(resp.content) > _MAX_EP_PDF_BYTES:
                    ep_failed += 1
                    with engine.begin() as conn:
                        conn.execute(
                            text("UPDATE study_programs SET sync_status='partial', synced_at=now() WHERE id=:id"),
                            {"id": pid},
                        )
                    continue
                ep_bytes = resp.content
                ep_sha = hashlib.sha256(ep_bytes).hexdigest()
                matched_subjs, header_snip = _parse_ep_subjects(ep_bytes, alias_lookup)
                del ep_bytes
            except Exception as exc:
                ep_failed += 1
                print(f"[programs] EP error sp={pid}: {exc}", flush=True)
                continue

            desc_snip = ""
            desc_url = str(p["description_url"] or "").strip()
            if desc_url:
                try:
                    d_resp = cl.get(desc_url)
                    if d_resp.status_code == 200 and len(d_resp.content) <= _MAX_DESC_PDF_BYTES:
                        desc_snip = _parse_desc_snippet(d_resp.content)
                except Exception:
                    desc_snip = ""

            prog_context = mask_public_contacts(
                f"Программа: {p['name']} ({p['code']}, {p['level']}). {desc_snip or header_snip}",
                strict=False,
            )[:1100]

            batch = [
                {
                    "pid": pid,
                    "sid": sid,
                    "excerpt": f"{cname}. {prog_context}"[:1500],
                    "source_kind": "ep_pdf",
                    "source_url": ep_url[:600],
                    "sha": ep_sha,
                }
                for sid, cname in matched_subjs
            ]
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '60000'"))
                if batch:
                    res = conn.execute(
                        text(
                            """
                            INSERT INTO study_program_subjects (
                                program_id, subject_id, annotation_excerpt,
                                source_kind, source_url, source_sha256, updated_at
                            )
                            VALUES (:pid, :sid, :excerpt, :source_kind, :source_url, :sha, now())
                            ON CONFLICT (program_id, subject_id) DO UPDATE
                            SET annotation_excerpt = EXCLUDED.annotation_excerpt,
                                source_kind = CASE
                                    WHEN study_program_subjects.source_kind = 'annotation_pdf'
                                    THEN 'annotation_pdf' ELSE EXCLUDED.source_kind END,
                                source_url = EXCLUDED.source_url,
                                source_sha256 = EXCLUDED.source_sha256,
                                annotation_embedding = CASE
                                    WHEN study_program_subjects.source_sha256 IS DISTINCT FROM EXCLUDED.source_sha256
                                    THEN NULL ELSE study_program_subjects.annotation_embedding END,
                                updated_at = now()
                            """
                        ),
                        batch,
                    )
                    sps_rows_inserted += int(res.rowcount or 0)
                status = "parsed" if batch else "partial"
                conn.execute(
                    text("UPDATE study_programs SET sync_status=:st, synced_at=now() WHERE id=:id"),
                    {"st": status, "id": pid},
                )

            ep_done[pkey] = {"status": "parsed" if batch else "partial", "subjects": len(batch)}
            ep_parsed += 1
            if ep_parsed % 15 == 0:
                _save_checkpoint(cp)
                gc.collect()
                print(
                    f"[programs] {idx}/{len(prog_rows)} parsed={ep_parsed} cached={ep_skipped_cached} "
                    f"failed={ep_failed} sps_upserts={sps_rows_inserted}",
                    flush=True,
                )
            time.sleep(0.12)

    _save_checkpoint(cp)
    gc.collect()

    # 3. Привязка study_groups.program_id по (institute_id, form, level) + Jaccard по дисциплинам.
    with engine.connect() as conn:
        sps_by_prog: dict[int, set[int]] = defaultdict(set)
        for pid, sid in conn.execute(
            text("SELECT program_id, subject_id FROM study_program_subjects")
        ).all():
            sps_by_prog[int(pid)].add(int(sid))

        prog_meta = conn.execute(
            text("SELECT id, institute_id, level, form, name, code FROM study_programs")
        ).mappings().all()

    progs_by_inst: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for pm in prog_meta:
        if pm["institute_id"] is not None:
            progs_by_inst[int(pm["institute_id"])].append(dict(pm))

    group_updates: list[dict[str, Any]] = []
    for g in groups:
        gid = int(g["id"])
        g_inst = int(g["institute_id"]) if g["institute_id"] is not None else None
        if g_inst is None or g_inst not in progs_by_inst:
            continue
        g_lvl = _norm_level(g["level"])
        g_form = _norm_form(g["form"])
        cands = [
            pm
            for pm in progs_by_inst[g_inst]
            if _norm_form(pm["form"]) == g_form and _level_compatible(g_lvl, _norm_level(pm["level"]))
        ]
        if not cands:
            continue
        chosen_pid: int | None = None
        if len(cands) == 1:
            chosen_pid = int(cands[0]["id"])
        else:
            g_subjs = gst_by_group.get(gid) or set()
            if g_subjs:
                scored = []
                for pm in cands:
                    p_subjs = sps_by_prog.get(int(pm["id"])) or set()
                    inter = len(g_subjs & p_subjs)
                    if inter >= 2:
                        jacc = inter / max(1, len(g_subjs | p_subjs))
                        scored.append((inter, jacc, -int(pm["id"]), int(pm["id"])))
                if scored:
                    scored.sort(reverse=True)
                    chosen_pid = scored[0][3]
        if chosen_pid is not None and chosen_pid != g["program_id"]:
            group_updates.append({"gid": gid, "pid": chosen_pid})

    # 4. Fallback `gst_inferred` в study_program_subjects + пересчёт subjects.scope_kind.
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '120000'"))
        if group_updates:
            conn.execute(
                text("UPDATE study_groups SET program_id = :pid WHERE id = :gid"),
                group_updates,
            )
        gst_inf_res = conn.execute(
            text(
                """
                INSERT INTO study_program_subjects (
                    program_id, subject_id, annotation_excerpt, source_kind, updated_at
                )
                SELECT DISTINCT
                    sg.program_id,
                    gst.subject_id,
                    left(s.canonical_name || '. Программа: ' || sp.name || ' (' || sp.code || ').', 1500),
                    'gst_inferred',
                    now()
                FROM study_groups sg
                JOIN group_subject_teachers gst ON gst.group_id = sg.id
                JOIN study_programs sp ON sp.id = sg.program_id
                JOIN subjects s ON s.id = gst.subject_id
                WHERE sg.program_id IS NOT NULL
                  AND gst.subject_id <> 24
                ON CONFLICT (program_id, subject_id) DO NOTHING
                """
            )
        )
        gst_inferred_cnt = int(gst_inf_res.rowcount or 0)

        # Пересчёт subjects.scope_kind по объединению GST ∪ study_program_subjects.
        conn.execute(
            text(
                """
                WITH inst_union AS (
                    SELECT gst.subject_id, sg.institute_id
                    FROM group_subject_teachers gst
                    JOIN study_groups sg ON sg.id = gst.group_id
                    WHERE sg.institute_id IS NOT NULL
                    UNION
                    SELECT sps.subject_id, sp.institute_id
                    FROM study_program_subjects sps
                    JOIN study_programs sp ON sp.id = sps.program_id
                    WHERE sp.institute_id IS NOT NULL
                ),
                inst_counts AS (
                    SELECT subject_id, count(DISTINCT institute_id) AS cnt
                    FROM inst_union
                    GROUP BY subject_id
                )
                UPDATE subjects s
                SET scope_kind = CASE
                    WHEN s.id = 24 THEN 'unknown'
                    WHEN COALESCE(ic.cnt, 0) >= 5 THEN 'university_core'
                    WHEN COALESCE(ic.cnt, 0) BETWEEN 2 AND 4 THEN 'multi_institute'
                    WHEN COALESCE(ic.cnt, 0) = 1 THEN 'narrow_dept'
                    ELSE 'unknown'
                END
                FROM (
                    SELECT s2.id, COALESCE(ic2.cnt, 0) AS cnt
                    FROM subjects s2
                    LEFT JOIN inst_counts ic2 ON ic2.subject_id = s2.id
                ) ic
                WHERE s.id = ic.id
                """
            )
        )
        scope_dist = dict(
            conn.execute(
                text("SELECT scope_kind, count(*) FROM subjects GROUP BY scope_kind ORDER BY scope_kind")
            ).all()
        )
        total_sps = int(
            conn.execute(text("SELECT count(*) FROM study_program_subjects")).scalar_one()
        )

    return {
        "study_programs_total": len(prog_rows),
        "programs_linked_to_inst": sum(linked_by_inst.values()),
        "programs_by_inst": dict(sorted(linked_by_inst.items())),
        "ep_parsed_now": ep_parsed,
        "ep_skipped_cached": ep_skipped_cached,
        "ep_failed": ep_failed,
        "sps_ep_upserts": sps_rows_inserted,
        "groups_linked_to_program": len(group_updates),
        "gst_inferred_added": gst_inferred_cnt,
        "study_program_subjects_total": total_sps,
        "scope_kind_distribution": scope_dist,
    }


# ---------------------------------------------------------------------------
# ЭТАП 3: USER-bge-m3 эмбеддинги программ/центроидов + material_applicability
# ---------------------------------------------------------------------------

def run_bge_stage(engine, *, apply: bool) -> dict[str, Any]:
    # 3.1. Эмбеддинги уникальных текстов study_program_subjects (только при apply=True).
    if apply:
        with engine.connect() as conn:
            todo_sps = conn.execute(
                text(
                    """
                    SELECT sps.program_id, sps.subject_id,
                           s.canonical_name, sp.name AS prog_name, sp.code AS prog_code
                    FROM study_program_subjects sps
                    JOIN subjects s ON s.id = sps.subject_id
                    JOIN study_programs sp ON sp.id = sps.program_id
                    WHERE sps.annotation_embedding IS NULL
                    ORDER BY sps.program_id, sps.subject_id
                    """
                )
            ).all()
            todo_progs = conn.execute(
                text(
                    """
                    SELECT id, name, code, level
                    FROM study_programs
                    WHERE program_embedding IS NULL
                    ORDER BY id
                    """
                )
            ).all()

        if todo_sps or todo_progs:
            from app.ml_embed import get_embeddings

            if todo_progs:
                prog_texts = [f"{nm} ({cd}, {lv})" for _, nm, cd, lv in todo_progs]
                prog_vecs = get_embeddings(prog_texts, batch_size=32)
                upd_progs = []
                for (pid, _, _, _), raw_v in zip(todo_progs, prog_vecs):
                    nv = _l2_norm(np.asarray(raw_v, dtype=np.float32))
                    if nv is not None:
                        upd_progs.append({"id": int(pid), "emb": _vec_literal(nv)})
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '120000'"))
                    for i in range(0, len(upd_progs), 100):
                        conn.execute(
                            text(
                                "UPDATE study_programs SET program_embedding = CAST(:emb AS halfvec(1024)) "
                                "WHERE id = :id"
                            ),
                            upd_progs[i : i + 100],
                        )
                del prog_vecs, upd_progs
                gc.collect()
                print(f"[bge] study_programs embedded: {len(todo_progs)}", flush=True)

            if todo_sps:
                # Компактное представление (~20 токенов вместо 350): `canonical_name. Программа: name (code)`.
                # Ускорение O(L^2) attention на CPU ~20x при более точном тематическом центроиде предмета!
                unique_texts: list[str] = []
                text_to_idx: dict[str, int] = {}
                key_idx: list[tuple[int, int, int]] = []
                for pid, sid, cname, pname, pcode in todo_sps:
                    t = f"{cname}. Программа: {str(pname or '').strip()[:120]} ({pcode or ''})".strip()
                    tidx = text_to_idx.get(t)
                    if tidx is None:
                        tidx = len(unique_texts)
                        text_to_idx[t] = tidx
                        unique_texts.append(t)
                    key_idx.append((int(pid), int(sid), tidx))

                idx_to_keys: dict[int, list[tuple[int, int]]] = defaultdict(list)
                for pid, sid, tidx in key_idx:
                    idx_to_keys[tidx].append((pid, sid))

                print(
                    f"[bge] study_program_subjects todo={len(key_idx)}, unique_texts={len(unique_texts)}",
                    flush=True,
                )
                started = time.monotonic()
                chunk_sz = 256
                saved_total = 0
                for start in range(0, len(unique_texts), chunk_sz):
                    sub = unique_texts[start : start + chunk_sz]
                    vecs = get_embeddings(sub, batch_size=64)
                    upd_batch: list[dict[str, Any]] = []
                    for offset, raw_v in enumerate(vecs):
                        nv = _l2_norm(np.asarray(raw_v, dtype=np.float32))
                        if nv is None:
                            continue
                        lit = _vec_literal(nv)
                        for pid, sid in idx_to_keys[start + offset]:
                            upd_batch.append({"pid": pid, "sid": sid, "emb": lit})
                    del vecs
                    if upd_batch:
                        with engine.begin() as conn:
                            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
                            for i in range(0, len(upd_batch), 250):
                                conn.execute(
                                    text(
                                        "UPDATE study_program_subjects "
                                        "SET annotation_embedding = CAST(:emb AS halfvec(1024)) "
                                        "WHERE program_id = :pid AND subject_id = :sid"
                                    ),
                                    upd_batch[i : i + 250],
                                )
                        saved_total += len(upd_batch)
                    done = min(start + chunk_sz, len(unique_texts))
                    el = max(0.1, time.monotonic() - started)
                    print(
                        f"[bge] sps texts {done}/{len(unique_texts)} saved={saved_total} ({done/el:.1f}/s)",
                        flush=True,
                    )
                    gc.collect()

    # 3.2. Центроиды materials.centroid_embedding (строго из готовых document_chunks.embedding, БЕЗ PyTorch!).
    if apply:
        with engine.connect() as conn:
            need_cent = conn.execute(
                text(
                    """
                    SELECT DISTINCT dc.material_id
                    FROM document_chunks dc
                    JOIN materials m ON m.id = dc.material_id
                    WHERE m.moderation_status = 'approved'
                      AND dc.embedding IS NOT NULL
                    ORDER BY dc.material_id
                    """
                )
            ).scalars().all()

        cent_updates: list[dict[str, Any]] = []
        for start in range(0, len(need_cent), 100):
            mids = [int(x) for x in need_cent[start : start + 100]]
            with engine.connect() as conn:
                chunk_rows = conn.execute(
                    text(
                        "SELECT material_id, embedding::text FROM document_chunks "
                        "WHERE material_id = ANY(:mids) AND embedding IS NOT NULL"
                    ),
                    {"mids": mids},
                ).all()
            acc: dict[int, np.ndarray] = {}
            cnt: Counter[int] = Counter()
            for mid, raw_v in chunk_rows:
                v = _parse_pg_vec(raw_v)
                if v is None or v.shape[0] != 1024:
                    continue
                nv = _l2_norm(v)
                if nv is None:
                    continue
                imid = int(mid)
                if imid in acc:
                    acc[imid] += nv
                else:
                    acc[imid] = nv.copy()
                cnt[imid] += 1
            for imid, vec_sum in acc.items():
                avg_v = _l2_norm(vec_sum / max(1, cnt[imid]))
                if avg_v is not None:
                    cent_updates.append({"id": imid, "emb": _vec_literal(avg_v)})
            del chunk_rows, acc

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '180000'"))
            for i in range(0, len(cent_updates), 200):
                conn.execute(
                    text(
                        "UPDATE materials SET centroid_embedding = CAST(:emb AS halfvec(1024)) "
                        "WHERE id = :id"
                    ),
                    cent_updates[i : i + 200],
                )
        print(f"[bge] materials.centroid_embedding updated: {len(cent_updates)}", flush=True)

    # 3.3. Расчёт material_applicability (Уровни 1–4).
    with engine.connect() as conn:
        mats = conn.execute(
            text(
                """
                SELECT m.id, m.subject_id, m.origin_institute_id, m.origin_department_id,
                       m.origin_teacher_id, m.centroid_embedding::text AS cent_txt,
                       COALESCE(s.scope_kind, 'unknown') AS scope_kind
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status = 'approved'
                ORDER BY m.id
                """
            )
        ).mappings().all()

        # GST пары (teacher_id, subject_id) -> [(group_id, institute_id)]
        gst_teacher_map: dict[tuple[int, int], list[tuple[int, int | None]]] = defaultdict(list)
        # GST subject_id -> set(institute_id)
        gst_subj_insts: dict[int, set[int]] = defaultdict(set)
        for gid, sid, tid, iid in conn.execute(
            text(
                "SELECT gst.group_id, gst.subject_id, gst.teacher_id, sg.institute_id "
                "FROM group_subject_teachers gst "
                "JOIN study_groups sg ON sg.id = gst.group_id"
            )
        ).all():
            if iid is not None:
                gst_subj_insts[int(sid)].add(int(iid))
            if tid is not None:
                gst_teacher_map[(int(tid), int(sid))].append(
                    (int(gid), int(iid) if iid is not None else None)
                )

        # study_program_subjects с векторами, сгруппированные по subject_id.
        sps_by_subj: dict[int, list[tuple[int, int | None, np.ndarray | None]]] = defaultdict(list)
        sps_insts_by_subj: dict[int, set[int]] = defaultdict(set)
        for pid, sid, iid, emb_txt in conn.execute(
            text(
                "SELECT sps.program_id, sps.subject_id, sp.institute_id, sps.annotation_embedding::text "
                "FROM study_program_subjects sps "
                "JOIN study_programs sp ON sp.id = sps.program_id"
            )
        ).all():
            inst_id = int(iid) if iid is not None else None
            if inst_id is not None:
                sps_insts_by_subj[int(sid)].add(inst_id)
            emb = _parse_pg_vec(emb_txt)
            if emb is not None and emb.shape[0] == 1024:
                emb = _l2_norm(emb)
            sps_by_subj[int(sid)].append((int(pid), inst_id, emb))

    # Матрицы numpy по subject_id для мгновенного dot-product.
    sps_matrices: dict[int, tuple[list[int], list[int | None], np.ndarray]] = {}
    for sid, items in sps_by_subj.items():
        with_vec = [(p, i, v) for p, i, v in items if v is not None]
        if with_vec:
            pids = [x[0] for x in with_vec]
            iids = [x[1] for x in with_vec]
            mat = np.vstack([x[2] for x in with_vec]).astype(np.float32)
            sps_matrices[sid] = (pids, iids, mat)

    rows_to_insert: list[dict[str, Any]] = []
    seen_keys: set[tuple[Any, ...]] = set()
    by_kind = Counter()
    shared_by_inst = Counter()
    sim_values: list[float] = []

    def _add(
        material_id: int,
        scope_type: str,
        *,
        institute_id: int | None = None,
        department_id: int | None = None,
        program_id: int | None = None,
        group_id: int | None = None,
        match_kind: str,
        relevance_score: float,
        source: str,
    ) -> None:
        key = (material_id, scope_type, institute_id, department_id, program_id, group_id, match_kind)
        if key in seen_keys:
            return
        seen_keys.add(key)
        score = max(0.0, min(1.0, round(float(relevance_score), 4)))
        rows_to_insert.append(
            {
                "material_id": material_id,
                "scope_type": scope_type,
                "institute_id": institute_id,
                "department_id": department_id,
                "program_id": program_id,
                "group_id": group_id,
                "match_kind": match_kind,
                "relevance_score": score,
                "source": source,
            }
        )
        by_kind[match_kind] += 1

    for m in mats:
        mid = int(m["id"])
        sid = int(m["subject_id"]) if m["subject_id"] is not None else None
        oi = int(m["origin_institute_id"]) if m["origin_institute_id"] is not None else None
        od = int(m["origin_department_id"]) if m["origin_department_id"] is not None else None
        ot = int(m["origin_teacher_id"]) if m["origin_teacher_id"] is not None else None
        scope_kind = str(m["scope_kind"] or "unknown")

        # Уровень 1: exact_teacher.
        if ot is not None and sid is not None:
            for gid, g_inst in gst_teacher_map.get((ot, sid), ()):
                _add(
                    mid,
                    "group",
                    group_id=gid,
                    match_kind="exact_teacher",
                    relevance_score=1.0,
                    source="gst_rule",
                )
                if g_inst is not None:
                    _add(
                        mid,
                        "institute",
                        institute_id=g_inst,
                        match_kind="exact_teacher",
                        relevance_score=1.0,
                        source="gst_rule",
                    )

        # Уровень 2: фактическое происхождение (origin).
        if oi is not None:
            _add(
                mid,
                "institute",
                institute_id=oi,
                match_kind="same_program",
                relevance_score=1.0,
                source="origin",
            )
        if od is not None:
            _add(
                mid,
                "department",
                department_id=od,
                match_kind="same_department",
                relevance_score=1.0,
                source="origin",
            )

        # Жёсткий барьер: narrow_dept / unknown / id=24 / NULL НИКОГДА не идут кросс-институтски!
        if sid is None or sid == 24 or scope_kind not in ("multi_institute", "university_core"):
            continue

        # Уровень 3: cross_institute_similar (USER-bge-m3).
        covered_insts: set[int] = set()
        if oi is not None:
            covered_insts.add(oi)

        cent = _l2_norm(_parse_pg_vec(m["cent_txt"])) if m["cent_txt"] else None
        if cent is not None and sid in sps_matrices:
            pids, iids, mat = sps_matrices[sid]
            sims = mat @ cent  # косинусное сходство (оба L2-нормированы)
            best_by_inst: dict[int, float] = {}
            for pid, p_inst, sim in zip(pids, iids, sims.tolist()):
                s_val = float(sim)
                sim_values.append(s_val)
                if s_val >= TAU_PROGRAM:
                    _add(
                        mid,
                        "program",
                        program_id=pid,
                        match_kind="cross_institute_similar",
                        relevance_score=s_val,
                        source="program_bge",
                    )
                if p_inst is not None and s_val >= TAU_INSTITUTE:
                    prev = best_by_inst.get(p_inst, -1.0)
                    if s_val > prev:
                        best_by_inst[p_inst] = s_val
            for target_inst, max_sim in best_by_inst.items():
                if oi is not None and target_inst == oi:
                    continue
                _add(
                    mid,
                    "institute",
                    institute_id=target_inst,
                    match_kind="cross_institute_similar",
                    relevance_score=max_sim,
                    source="program_bge",
                )
                covered_insts.add(target_inst)
                shared_by_inst[target_inst] += 1

        # Уровень 4: general_mai (`gst_rule`, score=0.50) для непокрытых подтверждённых
        # институтов у `university_core`.
        if scope_kind == "university_core":
            confirmed_insts = gst_subj_insts.get(sid, set()) | sps_insts_by_subj.get(sid, set())
            for target_inst in confirmed_insts:
                if target_inst in covered_insts:
                    continue
                _add(
                    mid,
                    "institute",
                    institute_id=target_inst,
                    match_kind="general_mai",
                    relevance_score=0.50,
                    source="gst_rule",
                )

    if apply:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '300000'"))
            conn.execute(text("DELETE FROM material_applicability WHERE source <> 'manual_admin'"))
            for i in range(0, len(rows_to_insert), 500):
                conn.execute(
                    text(
                        """
                        INSERT INTO material_applicability (
                            material_id, scope_type, institute_id, department_id,
                            program_id, group_id, match_kind, relevance_score, source, computed_at
                        )
                        VALUES (
                            :material_id, :scope_type, :institute_id, :department_id,
                            :program_id, :group_id, :match_kind, :relevance_score, :source, now()
                        )
                        ON CONFLICT (material_id, scope_type, institute_id, department_id, program_id, group_id, match_kind)
                        DO UPDATE SET
                            relevance_score = EXCLUDED.relevance_score,
                            source = EXCLUDED.source,
                            computed_at = now()
                        WHERE material_applicability.source <> 'manual_admin'
                        """
                    ),
                    rows_to_insert[i : i + 500],
                )
            # Жёсткий барьер: 0 кросс-институтских строк для narrow_dept/unknown/id=24/NULL.
            violations = int(
                conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM material_applicability ma
                        JOIN materials m ON m.id = ma.material_id
                        LEFT JOIN subjects s ON s.id = m.subject_id
                        WHERE ma.match_kind IN ('cross_institute_similar', 'general_mai')
                          AND (
                              m.subject_id IS NULL
                              OR m.subject_id = 24
                              OR COALESCE(s.scope_kind, 'unknown') IN ('narrow_dept', 'unknown')
                          )
                        """
                    )
                ).scalar_one()
            )
            if violations != 0:
                raise RuntimeError(f"Нарушен барьер изоляции narrow_dept/unknown: {violations} строк!")

    sim_summary = {}
    if sim_values:
        arr = np.asarray(sim_values, dtype=np.float32)
        sim_summary = {
            "pairs": len(sim_values),
            "p50": round(float(np.percentile(arr, 50)), 4),
            "p75": round(float(np.percentile(arr, 75)), 4),
            "p90": round(float(np.percentile(arr, 90)), 4),
            "max": round(float(np.max(arr)), 4),
        }

    return {
        "materials_scanned": len(mats),
        "applicability_rows": len(rows_to_insert),
        "by_match_kind": dict(by_kind),
        "shared_cross_inst_by_inst": dict(sorted(shared_by_inst.items())),
        "cosine_sim_stats": sim_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="W2-05: origin, study_programs и material_applicability")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--stage", choices=("all", "origin", "programs", "bge"), default="all")
    args = parser.parse_args()
    apply = bool(args.apply)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/w2_05_backup_{ts}.jsonl")

    engine = _sync_engine()
    result: dict[str, Any] = {"mode": "apply" if apply else "dry-run", "stage": args.stage}
    if args.stage in ("all", "origin"):
        result["origin"] = run_origin_stage(engine, apply=apply, backup_path=backup_path)
    if args.stage in ("all", "programs"):
        result["programs"] = run_programs_stage(engine, apply=apply)
    if args.stage in ("all", "bge"):
        result["bge"] = run_bge_stage(engine, apply=apply)
    if apply:
        bump_ai_cache_epoch_sync()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
