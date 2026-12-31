"""Этап `programs` для `backfill_w2_05_applicability` (<= 650 L)."""
from __future__ import annotations

import gc
import hashlib
import re
import time
from collections import Counter, defaultdict
from typing import Any

import httpx
from sqlalchemy import text

from app.services.privacy import mask_public_contacts
from app.services.source_commands import install_ssrf_pinning
from app.services.subject_normalizer import normalize_alias_key
from app.services.tls_ca import verify_value
from .sync_pillars_ops import extract_ep_rows_from_pdf
from .w2_05_common import _load_checkpoint, _save_checkpoint

#: Код кафедры/ОЦ в URL файлов `files.mai.ru/site/sveden/oop3/...`.
_URL_DEPT_HINT_RE = re.compile(
    r"МАИ_(?:ОЦ\s*)?(И-\d{2}|\d{1,4})(?:[._\s]|$)",
    re.IGNORECASE,
)
_EP_DISCIPLINE_LINE_RE = re.compile(r"^[A-ZА-ЯЁ0-9.\s]{2,140}$")
_EP_NUM_ONLY_RE = re.compile(r"^\d{1,3}(?:\.\d{1,2})?$")
_EP_PREFIX_NUM_RE = re.compile(r"^\d{1,3}(?:\.\d{1,2})?\s+(.+)$")

_MAX_EP_PDF_BYTES = 25 * 1024 * 1024
_MAX_DESC_PDF_BYTES = 5 * 1024 * 1024
_MAX_ANN_PDF_BYTES = 25 * 1024 * 1024
_PDF_STAGE_DEADLINE_SEC = 12 * 60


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


def _parse_ep_subjects_with_semesters(
    pdf_bytes: bytes,
    alias_lookup: dict[str, tuple[int, str]],
) -> tuple[list[tuple[int, str, list[int]]], str]:
    import pymupdf

    table_rows, header_snippet = extract_ep_rows_from_pdf(pdf_bytes)
    matched_names: dict[int, str] = {}
    matched_sems: dict[int, set[int]] = defaultdict(set)

    for raw_name, sems in table_rows:
        k = normalize_alias_key(raw_name)
        if not k or len(k) < 4:
            continue
        hit = alias_lookup.get(k)
        if hit is not None and hit[0] != 24:
            sid, cname = hit
            matched_names[sid] = cname
            if sems:
                matched_sems[sid].update(sems)

    # Текстовый fallback для названий, не попавших в таблицу (без перезаписи найденных семестров)
    doc = None
    full_lines: list[str] = []
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        for i in range(min(len(doc), 12)):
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
        if hit is not None and hit[0] != 24 and hit[0] not in matched_names:
            matched_names[hit[0]] = hit[1]

    if not header_snippet and full_lines:
        header_snippet = " ".join(full_lines[:40])[:1000]

    result = [
        (sid, cname, sorted(matched_sems.get(sid, ())))
        for sid, cname in sorted(matched_names.items())
    ]
    return result, header_snippet


def _parse_ep_subjects(
    pdf_bytes: bytes,
    alias_lookup: dict[str, tuple[int, str]],
) -> tuple[list[tuple[int, str]], str]:
    rows, header_snippet = _parse_ep_subjects_with_semesters(pdf_bytes, alias_lookup)
    return [(sid, cname) for sid, cname, _ in rows], header_snippet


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
                matched_subjs, header_snip = _parse_ep_subjects_with_semesters(ep_bytes, alias_lookup)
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
                    "semesters": sems,
                }
                for sid, cname, sems in matched_subjs
            ]
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '60000'"))
                if batch:
                    res = conn.execute(
                        text(
                            """
                            INSERT INTO study_program_subjects (
                                program_id, subject_id, annotation_excerpt,
                                source_kind, source_url, source_sha256, semesters, updated_at
                            )
                            VALUES (:pid, :sid, :excerpt, :source_kind, :source_url, :sha, CAST(:semesters AS smallint[]), now())
                            ON CONFLICT (program_id, subject_id) DO UPDATE
                            SET annotation_excerpt = EXCLUDED.annotation_excerpt,
                                source_kind = CASE
                                    WHEN study_program_subjects.source_kind = 'annotation_pdf'
                                    THEN 'annotation_pdf' ELSE EXCLUDED.source_kind END,
                                source_url = EXCLUDED.source_url,
                                source_sha256 = EXCLUDED.source_sha256,
                                semesters = ARRAY(
                                    SELECT DISTINCT x
                                    FROM unnest(
                                        COALESCE(study_program_subjects.semesters, '{}'::smallint[])
                                        || COALESCE(EXCLUDED.semesters, '{}'::smallint[])
                                    ) AS x
                                    ORDER BY x
                                ),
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
