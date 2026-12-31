#!/usr/bin/env python3
"""Очистка `teachers`, маскирование `teacher_reviews` и подготовка `web_sources` (F6-2).

По умолчанию работает в режиме `--dry-run` (только read-only SELECT).
Запись выполняется только при явном `--apply`.
Секреты `.env` и сырые ПДн отзывов НИКОГДА не выводятся в stdout/JSON-отчёт.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Protocol

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from f6_cleanup_ops import (  # noqa: E402
    ROOT_DIR,
    build_teacher_merge_plan,
    is_forbidden_source,
    load_env_db_defaults,
    norm_yo,
    plan_review_masking,
    plan_teacher_deletions,
    plan_teacher_repairs,
    plan_web_sources,
)


def _b64_sql_expr(text_val: str | None) -> str:
    if text_val is None:
        return "NULL"
    encoded = base64.b64encode(str(text_val).encode("utf-8")).decode("ascii")
    return f"convert_from(decode('{encoded}', 'base64'), 'UTF8')"


def _b64_jsonb_expr(obj: Any) -> str:
    encoded = base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return f"convert_from(decode('{encoded}', 'base64'), 'UTF8')::jsonb"


def _int_list_sql(ids: list[int]) -> str:
    return "ARRAY[" + ",".join(str(int(x)) for x in ids) + "]::integer[]"


class DbRunner(Protocol):
    def fetch_json(self, sql: str) -> list[dict[str, Any]]: ...
    def execute_sql_script(self, sql: str) -> str: ...


class DockerPsqlRunner:
    """Выполнение SQL через `docker compose exec -T db psql` без shell-интерполяции."""

    def __init__(self, compose_dir: str | Path, db_user: str, db_name: str) -> None:
        self.compose_dir = str(Path(compose_dir).resolve())
        self.db_user = db_user
        self.db_name = db_name

    def _run_psql(self, sql: str, *, tuple_only: bool = True) -> str:
        cmd = [
            "docker", "compose", "exec", "-T", "db",
            "psql", "-U", self.db_user, "-d", self.db_name,
            "-v", "ON_ERROR_STOP=1",
        ]
        if tuple_only:
            cmd.extend(["-t", "-A"])
        proc = subprocess.run(
            cmd,
            cwd=self.compose_dir,
            input=sql,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            shell=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"psql failed (rc={proc.returncode}): {err[:400]}")
        return (proc.stdout or "").strip()

    def fetch_json(self, sql: str) -> list[dict[str, Any]]:
        wrapped = f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({sql.rstrip().rstrip(';')}) t;"
        out = self._run_psql(wrapped, tuple_only=True)
        return json.loads(out or "[]")

    def execute_sql_script(self, sql: str) -> str:
        return self._run_psql(sql, tuple_only=False)


def _merge_json_lists(dst_val: Any, src_val: Any, *, extra_items: list[str] | None = None, exclude_norm: str = "") -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    if exclude_norm:
        seen.add(norm_yo(exclude_norm))
    for seq in (dst_val or [], src_val or [], extra_items or []):
        if not isinstance(seq, list):
            seq = [seq]
        for item in seq:
            s = str(item or "").strip()
            k = norm_yo(s)
            if not s or not k or k in seen:
                continue
            seen.add(k)
            merged.append(s)
    return merged


def _build_merge_sql(
    merges: list[dict[str, Any]],
    by_id: dict[int, dict[str, Any]],
    *,
    skip_review_dedup: bool = False,
) -> list[str]:
    lines: list[str] = []
    # Поддерживаем актуальное состояние целевых записей по мере слияния
    state = {tid: dict(row) for tid, row in by_id.items()}
    occupied_norm_dept: set[tuple[str, int | None]] = {
        (norm_yo(r.get("normalized_name")), r.get("department_id"))
        for r in state.values()
    }

    for m in merges:
        src_id = int(m["source_id"])
        dst_id = int(m["target_id"])
        if src_id not in state or dst_id not in state or src_id == dst_id:
            continue
        src = state[src_id]
        dst = state[dst_id]

        # 1. Отзывы: при работе в _build_apply_sql дубли уже удалены по del_rev_ids,
        # поэтому просто переносим выжившие отзывы на dst_id без удаления с src_id.
        if not skip_review_dedup:
            lines.append(
                f"DELETE FROM teacher_reviews s WHERE s.teacher_id = {src_id} "
                f"AND EXISTS (SELECT 1 FROM teacher_reviews d WHERE d.teacher_id = {dst_id} "
                f"AND (d.review_hash = s.review_hash OR "
                f"regexp_replace(lower(replace(btrim(d.raw_text), 'ё', 'е')), '\\s+', ' ', 'g') = "
                f"regexp_replace(lower(replace(btrim(s.raw_text), 'ё', 'е')), '\\s+', ' ', 'g')));"
            )
        lines.append(f"UPDATE teacher_reviews SET teacher_id = {dst_id} WHERE teacher_id = {src_id};")

        # 2. subject_teachers
        lines.append(
            f"INSERT INTO subject_teachers (subject_id, teacher_id, updated_at) "
            f"SELECT subject_id, {dst_id}, updated_at FROM subject_teachers WHERE teacher_id = {src_id} "
            f"ON CONFLICT (subject_id, teacher_id) DO NOTHING;"
        )
        lines.append(f"DELETE FROM subject_teachers WHERE teacher_id = {src_id};")

        # 3. group_subject_teachers (uq_gst_group_subject_teacher)
        lines.append(
            f"DELETE FROM group_subject_teachers g WHERE g.teacher_id = {src_id} "
            f"AND EXISTS (SELECT 1 FROM group_subject_teachers d "
            f"WHERE d.group_id = g.group_id AND d.subject_id = g.subject_id AND d.teacher_id = {dst_id});"
        )
        lines.append(f"UPDATE group_subject_teachers SET teacher_id = {dst_id}, updated_at = now() WHERE teacher_id = {src_id};")

        # 4. materials
        lines.append(f"UPDATE materials SET teacher_id = {dst_id} WHERE teacher_id = {src_id};")
        lines.append(f"UPDATE materials SET origin_teacher_id = {dst_id} WHERE origin_teacher_id = {src_id};")

        # 5. Профиль dst + безопасный перенос schedule_guid и department_id
        merged_aliases = _merge_json_lists(
            dst.get("aliases"), src.get("aliases"),
            extra_items=[str(src.get("full_name") or "")],
            exclude_norm=str(dst.get("full_name") or ""),
        )
        merged_subjects = _merge_json_lists(dst.get("subjects_json"), src.get("subjects_json"))
        dst["aliases"] = merged_aliases
        dst["subjects_json"] = merged_subjects

        set_parts: list[str] = [
            f"aliases = {_b64_jsonb_expr(merged_aliases)}",
            f"subjects_json = {_b64_jsonb_expr(merged_subjects)}",
            "updated_at = now()",
        ]
        if dst.get("department_id") is None and src.get("department_id") is not None:
            cand_key = (norm_yo(dst.get("normalized_name")), int(src["department_id"]))
            if cand_key not in occupied_norm_dept:
                occupied_norm_dept.discard((norm_yo(dst.get("normalized_name")), None))
                occupied_norm_dept.add(cand_key)
                dst["department_id"] = int(src["department_id"])
                set_parts.append(f"department_id = {int(src['department_id'])}")

        for col in ("academic_degree", "official_url", "bio_raw"):
            if not dst.get(col) and src.get(col):
                dst[col] = src[col]
                set_parts.append(f"{col} = {_b64_sql_expr(str(src[col]))}")

        transfer_guid = bool(src.get("schedule_guid")) and not dst.get("schedule_guid")
        if src.get("schedule_guid"):
            lines.append(f"UPDATE teachers SET schedule_guid = NULL WHERE id = {src_id};")
        if transfer_guid:
            dst["schedule_guid"] = src["schedule_guid"]
            set_parts.append(f"schedule_guid = '{src['schedule_guid']}'::uuid")

        lines.append(f"UPDATE teachers SET {', '.join(set_parts)} WHERE id = {dst_id};")
        lines.append(f"DELETE FROM teachers WHERE id = {src_id};")
        state.pop(src_id, None)

    return lines


def _build_apply_sql(
    *,
    merges: list[dict[str, Any]],
    by_id: dict[int, dict[str, Any]],
    delete_teachers: list[dict[str, Any]],
    repair_teachers: list[dict[str, Any]] | None = None,
    review_plan: dict[str, Any],
    source_plan: dict[str, Any],
    extra_sources: list[dict[str, Any]],
) -> str:
    stmts: list[str] = ["BEGIN;"]

    # 1. Сначала удаляем проигравшие дубли и тестовые артефакты отзывов (del_rev_ids),
    # чтобы не потерять победителей на src_id и не нарушить unique(review_hash)
    del_rev_ids = [int(x) for x in review_plan.get("delete_ids") or []]
    if del_rev_ids:
        stmts.append(f"DELETE FROM teacher_reviews WHERE id = ANY({_int_list_sql(del_rev_ids)});")

    # 2. Склейки дублей teachers (дубли отзывов уже удалены на шаге 1)
    stmts.extend(_build_merge_sql(merges, by_id, skip_review_dedup=True))

    # 3. Удаление подтверждённого мусора и SELFTEST-карточек (319, 320)
    del_teacher_ids = [int(d["id"]) for d in delete_teachers]
    if del_teacher_ids:
        arr = _int_list_sql(del_teacher_ids)
        stmts.append(f"UPDATE materials SET teacher_id = NULL WHERE teacher_id = ANY({arr});")
        stmts.append(f"UPDATE materials SET origin_teacher_id = NULL WHERE origin_teacher_id = ANY({arr});")
        stmts.append(f"UPDATE group_subject_teachers SET teacher_id = NULL WHERE teacher_id = ANY({arr});")
        stmts.append(f"DELETE FROM subject_teachers WHERE teacher_id = ANY({arr});")
        stmts.append(f"DELETE FROM teachers WHERE id = ANY({arr});")

    # 3b. Исправление одиночных битых/гомоглифных карточек teachers
    merged_set = {int(m["source_id"]) for m in merges}
    deleted_set = set(del_teacher_ids)
    occupied_norm_dept = {
        (norm_yo(r.get("normalized_name")), r.get("department_id"))
        for tid, r in by_id.items()
        if tid not in merged_set and tid not in deleted_set
    }
    for rep in repair_teachers or []:
        tid = int(rep["id"])
        if tid not in by_id or tid in merged_set or tid in deleted_set:
            continue
        dept_id = by_id[tid].get("department_id")
        old_nk = (norm_yo(by_id[tid].get("normalized_name")), dept_id)
        new_nk = (norm_yo(rep["normalized_name"]), dept_id)
        set_parts = [
            f"full_name = {_b64_sql_expr(rep['full_name'])}",
            f"surname = {_b64_sql_expr(rep['surname'])}",
            "updated_at = now()",
        ]
        if new_nk == old_nk or new_nk not in occupied_norm_dept:
            occupied_norm_dept.discard(old_nk)
            occupied_norm_dept.add(new_nk)
            set_parts.append(f"normalized_name = {_b64_sql_expr(rep['normalized_name'])}")
        stmts.append(f"UPDATE teachers SET {', '.join(set_parts)} WHERE id = {tid};")

    # 4. Обновление замаскированных отзывов + review_hash
    rev_updates = review_plan.get("updates") or []
    hash_changing = [u for u in rev_updates if u["old_hash"] != u["new_hash"]]
    if hash_changing:
        tmp_ids = _int_list_sql([int(u["id"]) for u in hash_changing])
        stmts.append(
            f"UPDATE teacher_reviews SET review_hash = md5('tmp_f6:' || id::text) WHERE id = ANY({tmp_ids});"
        )
    for u in rev_updates:
        rid = int(u["id"])
        stmts.append(
            f"UPDATE teacher_reviews SET raw_text = {_b64_sql_expr(u['masked_text'])}, "
            f"review_hash = '{u['new_hash']}' WHERE id = {rid};"
        )

    # 4. Пересчёт reviews_count и reviews_hash для всех затронутых (или всех) преподавателей
    stmts.append(
        "UPDATE teachers t "
        "SET reviews_count = COALESCE(r.cnt, 0), "
        "    reviews_hash = r.calc, "
        "    updated_at = now() "
        "FROM ("
        "    SELECT t2.id AS teacher_id, "
        "           COUNT(tr.id) FILTER (WHERE tr.moderation_status = 'approved') AS cnt, "
        "           md5(string_agg(tr.review_hash, '|' ORDER BY tr.review_hash) "
        "               FILTER (WHERE tr.moderation_status = 'approved')) AS calc "
        "    FROM teachers t2 "
        "    LEFT JOIN teacher_reviews tr ON tr.teacher_id = t2.id "
        "    GROUP BY t2.id"
        ") r "
        "WHERE t.id = r.teacher_id "
        "  AND (t.reviews_count IS DISTINCT FROM COALESCE(r.cnt, 0) OR t.reviews_hash IS DISTINCT FROM r.calc);"
    )

    # 5. Extra TG sources + web_sources активация и сброс курсоров
    for src in extra_sources:
        if is_forbidden_source(src):
            continue
        name = _b64_sql_expr(str(src["name"]))
        base_url = _b64_sql_expr(str(src.get("base_url") or src.get("chat_ref") or "https://t.me"))
        chat_ref = _b64_sql_expr(src.get("chat_ref"))
        tg_username = _b64_sql_expr(src.get("tg_username"))
        display_title = _b64_sql_expr(src.get("display_title") or src["name"])
        tg_chat_id = str(int(src["tg_chat_id"])) if src.get("tg_chat_id") is not None else "NULL"
        history_limit = int(src.get("history_limit") or 100)
        is_active = "true" if src.get("is_active", True) else "false"
        stmts.append(
            "INSERT INTO web_sources (name, base_url, source_type, adapter_name, chat_ref, "
            "tg_chat_id, tg_username, display_title, history_limit, is_active) "
            f"VALUES ({name}, {base_url}, 'telegram', 'telethon', {chat_ref}, "
            f"{tg_chat_id}, {tg_username}, {display_title}, {history_limit}, {is_active}) "
            "ON CONFLICT (name) DO UPDATE SET "
            "chat_ref = EXCLUDED.chat_ref, tg_username = EXCLUDED.tg_username, "
            "display_title = EXCLUDED.display_title, is_active = EXCLUDED.is_active, updated_at = now();"
        )

    act_ids = [int(x) for x in source_plan.get("to_activate_ids") or []]
    if act_ids:
        stmts.append(
            f"UPDATE web_sources SET is_active = true, updated_at = now() "
            f"WHERE id = ANY({_int_list_sql(act_ids)}) AND id NOT IN (91, 92, 509);"
        )

    reset_ids = [int(x) for x in source_plan.get("reset_cursor_ids") or []]
    if reset_ids:
        stmts.append(
            "UPDATE web_sources SET "
            "last_message_id = NULL, last_sync_at = NULL, last_crawled_at = NULL, "
            "last_new_item_at = NULL, etag = NULL, last_modified = NULL, "
            "empty_runs_count = 0, last_status = NULL, last_error = NULL, "
            "run_requested_at = now(), updated_at = now() "
            f"WHERE id = ANY({_int_list_sql(reset_ids)});"
        )

    stmts.append("COMMIT;")
    return "\n".join(stmts) + "\n"


def _parse_int_csv(raw: str | None) -> set[int]:
    out: set[int] = set()
    for part in str(raw or "").split(","):
        s = part.strip()
        if s:
            out.add(int(s))
    return out


def _load_merge_map(path: str | None) -> dict[int, int]:
    if not path:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return {int(k): int(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {int(pair[0]): int(pair[1]) for pair in raw if isinstance(pair, (list, tuple)) and len(pair) == 2}
    raise ValueError("merge-map must be JSON object {src: dst} or list [[src, dst]]")


def _load_extra_tg_sources(path: str | None) -> list[dict[str, Any]]:
    if not path:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("extra-tg-sources must be a JSON list")
    return [dict(item) for item in raw if isinstance(item, dict)]


def run_cleanup(
    runner: DbRunner,
    *,
    apply: bool = False,
    merge_map: dict[int, int] | None = None,
    delete_ids: set[int] | None = None,
    activate_ids: set[int] | None = None,
    extra_sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    teachers = runner.fetch_json(
        "SELECT id, full_name, surname, normalized_name, department_id, "
        "academic_degree, official_url, schedule_guid::text AS schedule_guid, "
        "subjects_json, aliases, bio_raw, reviews_count, reviews_hash "
        "FROM teachers ORDER BY id"
    )
    reviews = runner.fetch_json(
        "SELECT id, teacher_id, source_id, source_url, raw_text, rating, "
        "review_date::text AS review_date, review_hash, moderation_status "
        "FROM teacher_reviews ORDER BY id"
    )
    sources = runner.fetch_json(
        "SELECT id, name, base_url, source_type, adapter_name, is_active, "
        "tg_chat_id, tg_username, chat_ref "
        "FROM web_sources ORDER BY id"
    )
    tg_candidates = runner.fetch_json(
        "SELECT id, tg_chat_id, topic_id, title, kind, is_enabled, source_id "
        "FROM tg_dialog_candidates ORDER BY id"
    )

    by_id = {int(t["id"]): t for t in teachers}
    merges, merge_manual = build_teacher_merge_plan(teachers, extra_merge_map=merge_map)
    redirect = {int(m["source_id"]): int(m["target_id"]) for m in merges}
    auto_delete, delete_manual = plan_teacher_deletions(
        teachers,
        merged_source_ids=set(redirect.keys()),
        explicit_delete_ids=delete_ids,
        reviews=reviews,
    )
    deleted_tids = {int(d["id"]) for d in auto_delete}
    repair_teachers = plan_teacher_repairs(
        teachers,
        merged_source_ids=set(redirect.keys()),
        deleted_ids=deleted_tids,
    )
    review_plan = plan_review_masking(
        reviews,
        teacher_redirect=redirect,
        deleted_teacher_ids=deleted_tids,
    )
    source_plan = plan_web_sources(sources, tg_candidates, activate_ids=activate_ids)
    extra_list = [s for s in (extra_sources or []) if not is_forbidden_source(s)]

    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "counts": {
            "teachers_total": len(teachers),
            "reviews_total": len(reviews),
            "web_sources_total": len(sources),
            "tg_candidates_total": len(tg_candidates),
            "merges_high": len(merges),
            "repairs": len(repair_teachers),
            "deletions_auto": len(auto_delete),
            "manual_review_candidates": len(merge_manual) + len(delete_manual),
            "reviews_to_mask": review_plan["masked_count"],
            "review_hash_updates": review_plan["hash_updates_count"],
            "review_collisions_delete": review_plan["collision_deletes_count"],
            "review_test_deletes": review_plan["test_deletes_count"],
            "sources_to_activate": len(source_plan["to_activate_ids"]),
            "sources_blocked_forbidden": len(source_plan["blocked_forbidden_ids"]),
            "sources_reset_cursors": len(source_plan["reset_cursor_ids"]),
            "extra_tg_sources_valid": len(extra_list),
        },
        "merges": merges,
        "repairs": repair_teachers,
        "deletions": auto_delete,
        "manual_review_candidates": merge_manual + delete_manual,
        "review_masking": {
            "masked_events": review_plan["masked_events"],
            "collision_events": review_plan["collision_events"],
            "test_delete_events": review_plan["test_delete_events"],
        },
        "web_sources": source_plan,
        "applied": False,
    }

    if apply:
        sql_script = _build_apply_sql(
            merges=merges,
            by_id=by_id,
            delete_teachers=auto_delete,
            repair_teachers=repair_teachers,
            review_plan=review_plan,
            source_plan=source_plan,
            extra_sources=extra_list,
        )
        runner.execute_sql_script(sql_script)
        report["applied"] = True
    return report


def _print_summary(report: dict[str, Any]) -> None:
    c = report["counts"]
    lines = [
        f"=== cleanup_teachers_and_reviews ({report['mode']}) ===",
        f"teachers: {c['teachers_total']} | reviews: {c['reviews_total']} | web_sources: {c['web_sources_total']}",
        f"merges (HIGH): {c['merges_high']} | repairs: {c.get('repairs', 0)} | auto-delete (0 reviews/SELFTEST): {c['deletions_auto']}",
        f"manual_review_candidates (protected / MEDIUM): {c['manual_review_candidates']}",
        f"reviews to mask (strict=True, no PII logged): {c['reviews_to_mask']} "
        f"| hash updates: {c['review_hash_updates']} | collisions delete: {c['review_collisions_delete']} "
        f"| test deletes: {c.get('review_test_deletes', 0)}",
        f"web_sources activate: {c['sources_to_activate']} | blocked forbidden: {c['sources_blocked_forbidden']} "
        f"| reset cursors: {c['sources_reset_cursors']}",
    ]
    if report["merges"]:
        lines.append("--- merges (first 15) ---")
        for m in report["merges"][:15]:
            lines.append(f"  #{m['source_id']} ({m['source_name']}) -> #{m['target_id']} ({m['target_name']}) [{m['reason']}]")
    if report.get("repairs"):
        lines.append("--- repairs (first 15) ---")
        for rep in report["repairs"][:15]:
            lines.append(f"  FIX #{rep['id']}: {rep['old_full_name']} -> {rep['full_name']}")
    if report["deletions"]:
        lines.append("--- auto-deletions (first 15) ---")
        for d in report["deletions"][:15]:
            lines.append(f"  DEL #{d['id']} ({d['full_name']}) [{d['reason']}]")
    if report["manual_review_candidates"]:
        lines.append("--- manual_review_candidates (first 15) ---")
        for mc in report["manual_review_candidates"][:15]:
            lines.append(f"  [{mc['kind']}] {mc}")
    if report["review_masking"]["masked_events"]:
        lines.append("--- reviews masked (IDs + categories only) ---")
        for ev in report["review_masking"]["masked_events"][:20]:
            lines.append(f"  review #{ev['review_id']} (teacher #{ev['teacher_id']}): {ev['categories']}")
    print("\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="F6-2: Очистка teachers, teacher_reviews и web_sources")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Только анализ без изменений (по умолчанию)")
    mode.add_argument("--apply", action="store_true", help="Применить изменения в транзакции")
    p.add_argument("--merge-map", default=None, help="JSON-файл с дополнительными парами {src: dst}")
    p.add_argument("--delete-ids", default="", help="CSV ID преподавателей для явного удаления")
    p.add_argument("--activate-ids", default="", help="CSV ID web_sources для дополнительной активации")
    p.add_argument("--extra-tg-sources", default=None, help="JSON-файл с доп. TG-источниками")
    p.add_argument("--report-json", default=None, help="Путь для сохранения JSON-отчёта (без ПДн)")
    p.add_argument("--compose-dir", default=str(ROOT_DIR), help="Каталог docker-compose.yml")
    p.add_argument("--db-user", default=None, help="Пользователь БД (по умолчанию из .env)")
    p.add_argument("--db-name", default=None, help="Имя БД (по умолчанию из .env)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    defaults = load_env_db_defaults(args.compose_dir)
    db_user = args.db_user or defaults["db_user"]
    db_name = args.db_name or defaults["db_name"]
    runner = DockerPsqlRunner(args.compose_dir, db_user, db_name)

    report = run_cleanup(
        runner,
        apply=bool(args.apply),
        merge_map=_load_merge_map(args.merge_map),
        delete_ids=_parse_int_csv(args.delete_ids),
        activate_ids=_parse_int_csv(args.activate_ids),
        extra_sources=_load_extra_tg_sources(args.extra_tg_sources),
    )
    if args.report_json:
        out_path = Path(args.report_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_summary(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
