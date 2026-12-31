"""Синхронизация 4 столпов МАИ (Pillar 1, 3, 4): I12 + sources.yaml, subjects, study_programs, EP_*.pdf semesters.

По умолчанию работает в режиме `--dry-run`. Запись выполняется только при `--apply`.
Использование (внутри контейнера backend):
    python -m app.seeds.sync_pillars_mai --dry-run
    python -m app.seeds.sync_pillars_mai --apply
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

from app.services.ai_cache import bump_ai_cache_epoch_sync
from app.services.source_commands import install_ssrf_pinning
from app.services.subject_normalizer import normalize_alias_key
from app.services.subject_resolution import SubjectResolutionService
from app.services.tls_ca import verify_value
from .sync_pillars_ops import (
    CONFIRMED_SUBJECT_MERGES,
    STUB_SUBJECT_ID,
    SUBJECT_TYPO_FIXES,
    canonical_program_name_key,
    extract_ep_rows_from_pdf,
    infer_program_inst_from_urls,
    merge_program_loser_tx,
    merge_program_urls,
    relink_null_program_groups_tx,
    repair_program_name,
    sort_ep_urls_newest_first,
    sync_sources_and_i12_depts,
)
from .w2_04_subjects import _merge_subject_pair
from .w2_05_common import _sync_engine
from .w2_05_programs import _level_compatible, _norm_form, _norm_level

_MAX_EP_PDF_BYTES = 25 * 1024 * 1024
_DEFAULT_SOURCES_CANDIDATES: tuple[Path, ...] = (
    Path("/scraper/seed/sources.yaml"),
    Path(__file__).resolve().parents[3] / "scraper" / "seed" / "sources.yaml",
)


def _resolve_sources_yaml(explicit: str | None) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    for cand in _DEFAULT_SOURCES_CANDIDATES:
        if cand.is_file():
            return cand
    return None


def sync_subjects_cleanup(
    engine: Any,
    *,
    apply: bool,
    backup_path: Path,
) -> dict[str, Any]:
    with engine.connect() as conn:
        subj_map = {
            int(r["id"]): dict(r)
            for r in conn.execute(
                text("SELECT id, canonical_name, aliases, scope_kind FROM subjects ORDER BY id")
            ).mappings().all()
        }

    stub_exists = STUB_SUBJECT_ID in subj_map
    typo_plan = [
        {"id": sid, "old": subj_map[sid]["canonical_name"], "new": new_name}
        for sid, new_name in sorted(SUBJECT_TYPO_FIXES.items())
        if sid in subj_map and subj_map[sid]["canonical_name"] != new_name
    ]
    merge_plan = [
        {
            "loser_id": lid,
            "winner_id": wid,
            "loser_name": subj_map[lid]["canonical_name"],
            "winner_name": subj_map[wid]["canonical_name"],
            "reason": reason,
        }
        for lid, wid, reason in CONFIRMED_SUBJECT_MERGES
        if lid in subj_map and wid in subj_map
    ]

    merged_applied = 0
    typos_applied = 0
    stub_deleted = False

    if apply:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '120000'"))
            if stub_exists:
                conn.execute(text("UPDATE materials SET subject_id = NULL WHERE subject_id = :s"), {"s": STUB_SUBJECT_ID})
                conn.execute(text("UPDATE web_sources SET default_subject_id = NULL WHERE default_subject_id = :s"), {"s": STUB_SUBJECT_ID})
                conn.execute(text("UPDATE upload_prefs SET subject_id = NULL WHERE subject_id = :s"), {"s": STUB_SUBJECT_ID})
                conn.execute(text("UPDATE unmapped_subject_candidates SET suggested_subject_id = NULL WHERE suggested_subject_id = :s"), {"s": STUB_SUBJECT_ID})
                for tbl, col in (
                    ("subject_aliases", "subject_id"),
                    ("subject_teachers", "subject_id"),
                    ("group_subject_teachers", "subject_id"),
                    ("study_program_subjects", "subject_id"),
                    ("subject_redirects", "canonical_subject_id"),
                    ("subject_redirects", "old_subject_id"),
                ):
                    conn.execute(text(f"DELETE FROM {tbl} WHERE {col} = :s"), {"s": STUB_SUBJECT_ID})
                conn.execute(text("DELETE FROM anon_favorites WHERE entity_type = 'subject' AND entity_id = :s"), {"s": STUB_SUBJECT_ID})
                conn.execute(text("DELETE FROM subjects WHERE id = :s"), {"s": STUB_SUBJECT_ID})
                stub_deleted = True

            for item in typo_plan:
                sid = int(item["id"])
                old_name = str(item["old"])
                new_name = str(item["new"])
                old_norm = normalize_alias_key(old_name)
                new_norm = normalize_alias_key(new_name)
                conn.execute(
                    text("UPDATE subjects SET canonical_name = :nm WHERE id = :sid"),
                    {"nm": new_name, "sid": sid},
                )
                if old_norm:
                    conn.execute(
                        text(
                            "INSERT INTO subject_aliases (subject_id, alias, alias_norm, alias_type, priority, created_by) "
                            "VALUES (:sid, :al, :an, 'typo', 850, 'pillar4_cleanup') "
                            "ON CONFLICT (alias_norm) DO NOTHING"
                        ),
                        {"sid": sid, "al": old_name[:255], "an": old_norm[:255]},
                    )
                if new_norm:
                    conn.execute(
                        text(
                            "INSERT INTO subject_aliases (subject_id, alias, alias_norm, alias_type, priority, created_by) "
                            "VALUES (:sid, :al, :an, 'official_variant', 1000, 'pillar4_cleanup') "
                            "ON CONFLICT (alias_norm) DO UPDATE SET subject_id = EXCLUDED.subject_id, priority = 1000"
                        ),
                        {"sid": sid, "al": new_name[:255], "an": new_norm[:255]},
                    )
                typos_applied += 1

        for item in merge_plan:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE unmapped_subject_candidates SET suggested_subject_id = :w "
                        "WHERE suggested_subject_id = :l"
                    ),
                    {"w": item["winner_id"], "l": item["loser_id"]},
                )
                res = _merge_subject_pair(
                    conn, item["winner_id"], item["loser_id"], item["reason"], backup_path
                )
                if not res.get("skipped"):
                    merged_applied += 1

    return {
        "stub_24_exists": stub_exists,
        "stub_24_deleted": stub_deleted,
        "typo_fixes_planned": typo_plan,
        "typos_applied": typos_applied,
        "merges_planned": merge_plan,
        "merges_applied": merged_applied,
    }


def sync_programs_and_groups(engine: Any, *, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        inst_by_number = {
            int(num): int(iid)
            for iid, num in conn.execute(text("SELECT id, number FROM institutes")).all()
        }
        inst_num_by_id = {iid: num for num, iid in inst_by_number.items()}
        dept_by_code = {
            str(code).strip().upper(): (int(iid), int(did))
            for did, code, iid in conn.execute(
                text("SELECT id, code, institute_id FROM departments")
            ).all()
            if iid is not None
        }
        progs = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT id, code, name, level, form, description_url, curriculum_urls, "
                    "annotations_urls, schedule_graph_url, institute_id, department_id, sync_status "
                    "FROM study_programs ORDER BY id"
                )
            ).mappings().all()
        ]
        groups = [
            dict(r)
            for r in conn.execute(
                text("SELECT id, code, institute_id, level, form, program_id FROM study_groups ORDER BY id")
            ).mappings().all()
        ]
        gst_by_group: dict[int, set[int]] = defaultdict(set)
        for gid, sid in conn.execute(text("SELECT group_id, subject_id FROM group_subject_teachers")).all():
            gst_by_group[int(gid)].add(int(sid))
        sps_by_prog: dict[int, set[int]] = defaultdict(set)
        for pid, sid in conn.execute(text("SELECT program_id, subject_id FROM study_program_subjects")).all():
            sps_by_prog[int(pid)].add(int(sid))

    odd_quotes_cnt = sum(1 for p in progs if str(p["name"] or "").count('"') % 2 == 1)

    # Определяем effective (institute_id, department_id)
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for p in progs:
        urls = [*(p["curriculum_urls"] or []), *(p["annotations_urls"] or [])]
        inf_inst, inf_dept = infer_program_inst_from_urls(urls, dept_by_code, inst_by_number)
        eff_inst = p["institute_id"] if p["institute_id"] is not None else inf_inst
        eff_dept = p["department_id"] if p["department_id"] is not None else inf_dept
        p["_eff_inst"] = eff_inst
        p["_eff_dept"] = eff_dept
        p["_repaired_name"] = repair_program_name(p["name"])
        if eff_inst is not None:
            gkey = (int(eff_inst), str(p["code"]), str(p["level"]), str(p["form"]))
        else:
            gkey = (None, str(p["code"]), str(p["level"]), str(p["form"]), canonical_program_name_key(p["name"]))
        grouped[gkey].append(p)

    dedup_groups = [grp for grp in grouped.values() if len(grp) > 1]
    merges_planned = sum(len(grp) - 1 for grp in dedup_groups)

    def _winner_key(p: dict[str, Any]) -> tuple[int, int, int, int]:
        raw = str(p["name"] or "")
        clean_q = 1 if ('"' in raw and raw.count('"') % 2 == 0) else 0
        return (
            1 if p["sync_status"] == "parsed" else 0,
            clean_q,
            len(p["curriculum_urls"] or []),
            -int(p["id"]),
        )

    if apply:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '180000'"))
            for grp in grouped.values():
                grp_sorted = sorted(grp, key=_winner_key, reverse=True)
                winner = grp_sorted[0]
                wid = int(winner["id"])
                losers = grp_sorted[1:]
                merged_curr = merge_program_urls(*(p["curriculum_urls"] for p in grp_sorted))
                merged_ann = merge_program_urls(*(p["annotations_urls"] for p in grp_sorted))
                desc_url = next((p["description_url"] for p in grp_sorted if p["description_url"]), None)
                sched_url = next((p["schedule_graph_url"] for p in grp_sorted if p["schedule_graph_url"]), None)
                eff_inst = next((p["_eff_inst"] for p in grp_sorted if p["_eff_inst"] is not None), None)
                eff_dept = next((p["_eff_dept"] for p in grp_sorted if p["_eff_dept"] is not None), None)

                for loser in losers:
                    merge_program_loser_tx(conn, wid, int(loser["id"]))

                # Безопасное обновление имени: при коллизии uq_study_programs_key с другим институтом добавляем (И{num}) / #{wid}
                repaired_name = winner["_repaired_name"]
                candidates = [repaired_name]
                if eff_inst is not None and int(eff_inst) in inst_num_by_id:
                    candidates.append(f"{repaired_name} (И{inst_num_by_id[int(eff_inst)]})"[:400])
                candidates.append(f"{repaired_name} #{wid}"[:400])
                final_name = winner["name"]
                for cand_name in candidates:
                    clash = conn.execute(
                        text(
                            "SELECT id FROM study_programs "
                            "WHERE code = :c AND name = :n AND level = :lv AND form = :fm AND id <> :w LIMIT 1"
                        ),
                        {"c": winner["code"], "n": cand_name, "lv": winner["level"], "fm": winner["form"], "w": wid},
                    ).scalar_one_or_none()
                    if clash is None:
                        final_name = cand_name
                        break
                conn.execute(
                    text(
                        "UPDATE study_programs SET name = :nm, curriculum_urls = CAST(:cur AS jsonb), "
                        "annotations_urls = CAST(:ann AS jsonb), description_url = :desc, "
                        "schedule_graph_url = :sched, institute_id = :inst, department_id = :dept, "
                        "updated_at = now() WHERE id = :w"
                    ),
                    {
                        "nm": final_name,
                        "cur": json.dumps(merged_curr, ensure_ascii=False),
                        "ann": json.dumps(merged_ann, ensure_ascii=False),
                        "desc": desc_url,
                        "sched": sched_url,
                        "inst": eff_inst,
                        "dept": eff_dept,
                        "w": wid,
                    },
                )

            groups_relinked = relink_null_program_groups_tx(
                conn, groups, gst_by_group, _norm_level, _norm_form, _level_compatible
            )
    else:
        groups_relinked = 0

    return {
        "programs_total_before": len(progs),
        "odd_quotes_found": odd_quotes_cnt,
        "duplicate_groups": len(dedup_groups),
        "programs_to_merge": merges_planned,
        "groups_null_program_before": sum(1 for g in groups if g["program_id"] is None),
        "groups_relinked": groups_relinked,
    }


def backfill_ep_semesters(
    engine: Any,
    *,
    apply: bool,
    cache_dir: Path,
    limit_programs: int = 0,
    reset_ep: bool = False,
) -> dict[str, Any]:
    with engine.connect() as conn:
        progs = conn.execute(
            text("SELECT id, code, name, institute_id, curriculum_urls FROM study_programs ORDER BY id")
        ).mappings().all()
        alias_rows = conn.execute(
            text(
                "SELECT sa.alias_norm, sa.subject_id, s.canonical_name "
                "FROM subject_aliases sa JOIN subjects s ON s.id = sa.subject_id "
                "ORDER BY sa.priority DESC, sa.id ASC"
            )
        ).all()
        sps_src_sql = (
            "SELECT DISTINCT program_id, source_url FROM study_program_subjects "
            "WHERE source_kind = 'ep_pdf' AND source_url IS NOT NULL"
        )
        if not reset_ep:
            sps_src_sql += " AND (semesters IS NULL OR semesters = '{}')"
        sps_src_rows = conn.execute(text(sps_src_sql)).all()
        progs_needing_ep = set(
            int(x)
            for x in conn.execute(
                text(
                    "SELECT program_id FROM study_program_subjects "
                    "WHERE source_kind = 'ep_pdf' AND (semesters IS NULL OR semesters = '{}') "
                    "GROUP BY program_id"
                )
            ).scalars().all()
        )
        sps_before = int(
            conn.execute(
                text("SELECT count(*) FROM study_program_subjects WHERE semesters <> '{}'")
            ).scalar_one()
        )
        sps_total = int(conn.execute(text("SELECT count(*) FROM study_program_subjects")).scalar_one())

    alias_lookup: dict[str, tuple[int, str]] = {}
    for anorm, sid, cname in alias_rows:
        k = str(anorm or "").strip()
        if len(k) >= 3 and k not in alias_lookup:
            alias_lookup[k] = (int(sid), str(cname))

    sps_urls_by_prog: dict[int, list[str]] = defaultdict(list)
    for spid, surl in sps_src_rows:
        u = str(surl or "").strip()
        if u and u not in sps_urls_by_prog[int(spid)]:
            sps_urls_by_prog[int(spid)].append(u)

    pending_progs = list(progs) if reset_ep else [p for p in progs if int(p["id"]) in progs_needing_ep]
    if not apply:
        return {
            "programs_with_ep_urls": sum(1 for p in progs if p["curriculum_urls"]),
            "programs_needing_ep": len(progs_needing_ep),
            "sps_ep_referenced_urls": sum(len(v) for v in sps_urls_by_prog.values()),
            "sps_total": sps_total,
            "sps_with_semesters_before": sps_before,
        }

    if reset_ep:
        with engine.begin() as conn:
            conn.execute(text("UPDATE study_program_subjects SET semesters = '{}' WHERE source_kind = 'ep_pdf'"))

    cache_dir.mkdir(parents=True, exist_ok=True)
    target_progs = pending_progs[:limit_programs] if limit_programs > 0 else pending_progs
    pdfs_parsed = 0
    pdfs_cache_hits = 0
    pdfs_failed = 0
    rows_upserted = 0
    resolve_cache: dict[str, int | None] = {}

    def _consume_urls(
        cl: httpx.Client,
        urls: list[str],
        inst_id: int | None,
        subj_sems: dict[int, tuple[str, set[int], str, str]],
        *,
        stop_on_first_parsed: bool = False,
    ) -> bool:
        nonlocal pdfs_parsed, pdfs_cache_hits, pdfs_failed
        parsed_any = False
        for ep_url in urls:
            url_hash = hashlib.sha1(ep_url.encode("utf-8")).hexdigest()
            parsed_file = cache_dir / f"{url_hash}.parsed.json"
            rows: list[Any] = []
            ep_sha = ""
            if parsed_file.is_file():
                try:
                    cached = json.loads(parsed_file.read_text(encoding="utf-8"))
                    ep_sha = str(cached.get("sha") or "")
                    rows = list(cached.get("rows") or [])
                    pdfs_cache_hits += 1
                except Exception:
                    rows = []
            if not ep_sha:
                cache_file = cache_dir / f"{url_hash}.pdf"
                pdf_bytes: bytes | None = None
                if cache_file.is_file():
                    pdf_bytes = cache_file.read_bytes()
                else:
                    try:
                        resp = cl.get(ep_url)
                        if resp.status_code == 200 and len(resp.content) <= _MAX_EP_PDF_BYTES:
                            pdf_bytes = resp.content
                            cache_file.write_bytes(pdf_bytes)
                    except Exception:
                        pdf_bytes = None
                if not pdf_bytes:
                    pdfs_failed += 1
                    continue
                ep_sha = hashlib.sha256(pdf_bytes).hexdigest()
                rows, _ = extract_ep_rows_from_pdf(pdf_bytes)
                del pdf_bytes
                if rows:
                    pdfs_parsed += 1
                parsed_file.write_text(
                    json.dumps({"sha": ep_sha, "rows": rows}, ensure_ascii=False),
                    encoding="utf-8",
                )
                if (pdfs_parsed + pdfs_failed) % 5 == 0:
                    gc.collect()
            if not rows:
                continue
            parsed_any = True

            prepared: list[tuple[str, str, list[int]]] = []
            need_db = False
            for raw_name, sems in rows:
                if not sems:
                    continue
                norm_k = normalize_alias_key(raw_name)
                if not norm_k or len(norm_k) < 3:
                    continue
                prepared.append((raw_name, norm_k, sems))
                if norm_k not in alias_lookup and norm_k not in resolve_cache:
                    need_db = True

            conn = engine.connect() if need_db else None
            try:
                for raw_name, norm_k, sems in prepared:
                    hit = alias_lookup.get(norm_k)
                    if hit is not None:
                        sid, cname = hit
                    else:
                        if norm_k not in resolve_cache and conn is not None:
                            res = SubjectResolutionService.resolve_sync(
                                conn, raw_name, institute_id=inst_id, record_unmapped=False
                            )
                            resolve_cache[norm_k] = res.subject_id
                            if res.subject_id is not None:
                                alias_lookup[norm_k] = (res.subject_id, res.canonical_name)
                        sid = resolve_cache.get(norm_k)
                        if sid is None:
                            continue
                        cname = alias_lookup[norm_k][1]
                    bucket = subj_sems.setdefault(sid, (cname, set(), ep_url[:600], ep_sha))
                    bucket[1].update(sems)
            finally:
                if conn is not None:
                    conn.close()
            if stop_on_first_parsed:
                break
        return parsed_any

    with httpx.Client(timeout=20.0, follow_redirects=True, verify=verify_value(None)) as cl:
        install_ssrf_pinning(cl)
        total_t = len(target_progs)
        for idx, p in enumerate(target_progs, 1):
            pid = int(p["id"])
            inst_id = int(p["institute_id"]) if p["institute_id"] is not None else None
            primary_urls = list(sps_urls_by_prog.get(pid, []))
            sorted_curr = sort_ep_urls_newest_first(list(p["curriculum_urls"] or []))

            subj_sems: dict[int, tuple[str, set[int], str, str]] = {}
            parsed_any_for_prog = _consume_urls(cl, primary_urls, inst_id, subj_sems) if primary_urls else False

            if not parsed_any_for_prog:
                fallback_urls = [u for u in sorted_curr if u not in primary_urls]
                if fallback_urls:
                    parsed_any_for_prog = _consume_urls(cl, fallback_urls[:3], inst_id, subj_sems)
                if not parsed_any_for_prog and len(fallback_urls) > 3:
                    _consume_urls(cl, fallback_urls[3:], inst_id, subj_sems, stop_on_first_parsed=True)

            if subj_sems:
                batch = [
                    {
                        "pid": pid,
                        "sid": sid,
                        "excerpt": f"{cname}. Программа: {p['name']} ({p['code']})."[:1500],
                        "source_url": src_url,
                        "sha": src_sha,
                        "sems": sorted(sems),
                    }
                    for sid, (cname, sems, src_url, src_sha) in sorted(subj_sems.items())
                    if sems
                ]
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '60000'"))
                    res = conn.execute(
                        text(
                            "INSERT INTO study_program_subjects ("
                            "program_id, subject_id, annotation_excerpt, source_kind, "
                            "source_url, source_sha256, semesters, updated_at"
                            ") VALUES (:pid, :sid, :excerpt, 'ep_pdf', :source_url, :sha, CAST(:sems AS smallint[]), now()) "
                            "ON CONFLICT (program_id, subject_id) DO UPDATE SET "
                            "semesters = ARRAY(SELECT DISTINCT x FROM unnest("
                            "COALESCE(study_program_subjects.semesters, '{}'::smallint[]) || COALESCE(EXCLUDED.semesters, '{}'::smallint[])"
                            ") AS x ORDER BY x), "
                            "source_url = COALESCE(study_program_subjects.source_url, EXCLUDED.source_url), "
                            "source_sha256 = COALESCE(study_program_subjects.source_sha256, EXCLUDED.source_sha256), "
                            "updated_at = now()"
                        ),
                        batch,
                    )
                    rows_upserted += int(res.rowcount or 0)
            if idx % 20 == 0 or idx == total_t:
                sys.stderr.write(
                    f"[semesters] {idx}/{total_t} pid={pid} parsed={pdfs_parsed} "
                    f"hits={pdfs_cache_hits} upserts={rows_upserted}\n"
                )
                sys.stderr.flush()
                gc.collect()

    # Fallback {course*2-1, course*2} строго для gst_inferred без семестров
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '120000'"))
        fb_res = conn.execute(
            text(
                "WITH gst_sems AS ("
                "SELECT sg.program_id, gst.subject_id, "
                "ARRAY(SELECT DISTINCT sem FROM unnest(ARRAY_AGG(sg.course * 2 - 1) || ARRAY_AGG(sg.course * 2)) AS sem "
                "WHERE sem BETWEEN 1 AND 12 ORDER BY sem) AS calc_sems "
                "FROM study_groups sg JOIN group_subject_teachers gst ON gst.group_id = sg.id "
                "WHERE sg.program_id IS NOT NULL AND sg.course BETWEEN 1 AND 6 "
                "GROUP BY sg.program_id, gst.subject_id) "
                "UPDATE study_program_subjects sps SET semesters = gs.calc_sems, updated_at = now() "
                "FROM gst_sems gs WHERE sps.program_id = gs.program_id AND sps.subject_id = gs.subject_id "
                "AND sps.source_kind = 'gst_inferred' AND (sps.semesters IS NULL OR sps.semesters = '{}')"
            )
        )
        fallback_updated = int(fb_res.rowcount or 0)
        sps_after = int(conn.execute(text("SELECT count(*) FROM study_program_subjects WHERE semesters <> '{}'")).scalar_one())
        ep_after_ok = int(conn.execute(text("SELECT count(*) FROM study_program_subjects WHERE source_kind = 'ep_pdf' AND semesters <> '{}'")).scalar_one())
        ep_after_tot = int(conn.execute(text("SELECT count(*) FROM study_program_subjects WHERE source_kind = 'ep_pdf'")).scalar_one())

    return {
        "pdfs_parsed": pdfs_parsed,
        "pdfs_cache_hits": pdfs_cache_hits,
        "pdfs_failed": pdfs_failed,
        "ep_rows_upserted": rows_upserted,
        "gst_fallback_updated": fallback_updated,
        "sps_with_semesters_before": sps_before,
        "sps_with_semesters_after": sps_after,
        "ep_pdf_semesters_pct": round(100.0 * ep_after_ok / max(1, ep_after_tot), 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Синхронизация 4 столпов МАИ (Pillar 1, 3, 4)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Только анализ (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="Применить изменения в БД")
    parser.add_argument(
        "--only",
        default="all",
        help="Секции через запятую: pillars1,subjects,programs,semesters (или all)",
    )
    parser.add_argument("--sources-yaml", default=None, help="Путь к scraper/seed/sources.yaml")
    parser.add_argument("--cache-dir", default="/tmp/ep_pdf_cache", help="Локальный кэш EP_*.pdf")
    parser.add_argument("--limit-programs", type=int, default=0, help="Ограничить число программ в semesters")
    parser.add_argument("--reset-ep", action="store_true", help="Сбросить semesters у ep_pdf перед пересбором")
    args = parser.parse_args(argv)

    raw_only = {s.strip().lower() for s in str(args.only or "all").split(",") if s.strip()}
    if "pillar1" in raw_only:
        raw_only.add("pillars1")
    run_all = "all" in raw_only or not raw_only

    apply = bool(args.apply)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = Path(f"/tmp/sync_pillars_backup_{ts}.jsonl")
    engine = _sync_engine()
    sources_path = _resolve_sources_yaml(args.sources_yaml)

    report: dict[str, Any] = {"mode": "apply" if apply else "dry-run", "only": sorted(raw_only)}
    if run_all or "pillars1" in raw_only:
        report["pillars1"] = sync_sources_and_i12_depts(engine, sources_yaml=sources_path, apply=apply)
    if run_all or "subjects" in raw_only:
        report["subjects"] = sync_subjects_cleanup(engine, apply=apply, backup_path=backup_path)
    if run_all or "programs" in raw_only:
        report["programs"] = sync_programs_and_groups(engine, apply=apply)
    if run_all or "semesters" in raw_only:
        report["semesters"] = backfill_ep_semesters(
            engine,
            apply=apply,
            cache_dir=Path(args.cache_dir),
            limit_programs=int(args.limit_programs or 0),
            reset_ep=bool(args.reset_ep),
        )
    if apply:
        bump_ai_cache_epoch_sync()

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
