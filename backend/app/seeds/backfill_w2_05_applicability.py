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
    python -m app.seeds.backfill_w2_05_applicability --dry-run --stage missing
    python -m app.seeds.backfill_w2_05_applicability --apply --stage missing
"""
from __future__ import annotations

import argparse
import gc
import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.services.ai_cache import bump_ai_cache_epoch_sync
from app.services.applicability_service import (
    DEFAULT_UPDATER,
    MaterialApplicabilityInput,
    ProgramSubjectEmbedding,
    SubjectApplicabilityContext,
    TeacherGroupBinding,
    compute_centroid_vector,
    format_pg_vector,
    l2_normalize,
    parse_pg_vector,
    refresh_missing_applicability_sync,
)
from .w2_05_common import (  # noqa: F401 — реэкспорт для совместимости
    _CHECKPOINT_PATH,
    _GROUP_CODE_RE,
    _GROUP_PREFIX_NORM_RE,
    _backup_jsonl,
    _load_checkpoint,
    _normalize_group_code,
    _percentile,
    _save_checkpoint,
    _sync_engine,
    run_origin_stage,
)
from .w2_05_programs import (  # noqa: F401 — реэкспорт для совместимости
    _extract_program_inst_dept,
    _level_compatible,
    _norm_form,
    _norm_level,
    _parse_desc_snippet,
    _parse_ep_subjects,
    run_programs_stage,
)


def run_bge_stage(engine, *, apply: bool) -> dict[str, Any]:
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
                    nv = l2_normalize(parse_pg_vector(raw_v))
                    if nv is not None:
                        upd_progs.append({"id": int(pid), "emb": format_pg_vector(nv)})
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
                        nv = l2_normalize(parse_pg_vector(raw_v))
                        if nv is None:
                            continue
                        lit = format_pg_vector(nv)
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
            grouped: dict[int, list[str]] = defaultdict(list)
            for mid, raw_v in chunk_rows:
                grouped[int(mid)].append(str(raw_v))
            for imid, raw_list in grouped.items():
                avg_v = compute_centroid_vector(raw_list)
                if avg_v is not None:
                    cent_updates.append({"id": imid, "emb": format_pg_vector(avg_v)})
            del chunk_rows, grouped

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

    with engine.connect() as conn:
        mats = conn.execute(
            text(
                """
                SELECT m.id, m.moderation_status, m.subject_id,
                       m.origin_institute_id, m.origin_department_id,
                       m.origin_teacher_id, m.teacher_id,
                       m.centroid_embedding::text AS cent_txt,
                       COALESCE(s.scope_kind, 'unknown') AS scope_kind
                FROM materials m
                LEFT JOIN subjects s ON s.id = m.subject_id
                WHERE m.moderation_status = 'approved'
                ORDER BY m.id
                """
            )
        ).mappings().all()

        gst_teacher_map: dict[tuple[int, int], list[TeacherGroupBinding]] = defaultdict(list)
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
                    TeacherGroupBinding(
                        group_id=int(gid),
                        institute_id=int(iid) if iid is not None else None,
                    )
                )

        sps_by_subj: dict[int, list[ProgramSubjectEmbedding]] = defaultdict(list)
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
            emb = l2_normalize(parse_pg_vector(emb_txt)) if emb_txt else None
            sps_by_subj[int(sid)].append(
                ProgramSubjectEmbedding(program_id=int(pid), institute_id=inst_id, embedding=emb)
            )

    rows_to_insert: list[dict[str, Any]] = []
    by_kind: Counter[str] = Counter()
    shared_by_inst: Counter[int] = Counter()
    sim_values: list[float] = []

    for m in mats:
        sid = int(m["subject_id"]) if m["subject_id"] is not None else None
        ot = int(m["origin_teacher_id"]) if m["origin_teacher_id"] is not None else None
        cent = l2_normalize(parse_pg_vector(m["cent_txt"])) if m["cent_txt"] else None
        item = MaterialApplicabilityInput(
            material_id=int(m["id"]),
            moderation_status=str(m["moderation_status"] or "approved"),
            subject_id=sid,
            scope_kind=str(m["scope_kind"] or "unknown"),
            origin_institute_id=int(m["origin_institute_id"]) if m["origin_institute_id"] is not None else None,
            origin_department_id=int(m["origin_department_id"]) if m["origin_department_id"] is not None else None,
            origin_teacher_id=ot,
            teacher_id=int(m["teacher_id"]) if m["teacher_id"] is not None else None,
            centroid=cent,
        )
        ctx = SubjectApplicabilityContext(
            teacher_bindings=tuple(gst_teacher_map.get((ot, sid), ())) if (ot is not None and sid is not None) else (),
            program_subjects=tuple(sps_by_subj.get(sid, ())) if sid is not None else (),
            confirmed_institutes=(
                frozenset(gst_subj_insts.get(sid, set()) | sps_insts_by_subj.get(sid, set()))
                if sid is not None
                else frozenset()
            ),
        )
        computed = DEFAULT_UPDATER.compute_rows(item, ctx, sim_out=sim_values)
        for row in computed:
            rows_to_insert.append(row.to_sql_params())
            by_kind[row.match_kind] += 1
            if row.match_kind == "cross_institute_similar" and row.scope_type == "institute" and row.institute_id is not None:
                shared_by_inst[row.institute_id] += 1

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
        sorted_sims = sorted(sim_values)
        sim_summary = {
            "pairs": len(sorted_sims),
            "p50": round(_percentile(sorted_sims, 50.0), 4),
            "p75": round(_percentile(sorted_sims, 75.0), 4),
            "p90": round(_percentile(sorted_sims, 90.0), 4),
            "max": round(sorted_sims[-1], 4),
        }

    return {
        "materials_scanned": len(mats),
        "applicability_rows": len(rows_to_insert),
        "by_match_kind": dict(by_kind),
        "shared_cross_inst_by_inst": dict(sorted(shared_by_inst.items())),
        "cosine_sim_stats": sim_summary,
    }


def run_missing_stage(engine, *, apply: bool, limit: int = 0) -> dict[str, Any]:
    """Инкрементальный страховочный добор отставших материалов и зачистка stale non-approved."""
    return refresh_missing_applicability_sync(engine, apply=apply, limit=limit).to_dict()


def main() -> int:
    parser = argparse.ArgumentParser(description="W2-05: origin, study_programs и material_applicability")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--stage",
        choices=("all", "origin", "programs", "bge", "missing"),
        default="all",
    )
    parser.add_argument("--limit", type=int, default=0, help="Ограничение числа материалов для --stage missing")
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
    if args.stage == "missing":
        result["missing"] = run_missing_stage(engine, apply=apply, limit=int(args.limit or 0))
    if apply:
        bump_ai_cache_epoch_sync()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
