"""Параметризованные read-only SQL-запросы для X-Ray монитора (`scripts/soak/xray_sql.py`)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from .shell_clients import compose_cmd, parse_iso

_EMAIL_MASK_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_MASK_RE = re.compile(r"(?:\+7|8)[\s\-\(]?\d{3}[\s\-\)]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")

XRAY_SQL_SCRIPT = r"""
SET default_transaction_read_only = on;
SELECT json_build_object(
  'cursor', json_build_object(
    'max_material_id', COALESCE((SELECT max(id) FROM materials), 0),
    'max_material_ts', COALESCE(
      (SELECT to_char(max(GREATEST(created_at, updated_at)) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"') FROM materials),
      '1970-01-01T00:00:00+00:00'
    )
  ),
  'tick_materials', COALESCE((
    SELECT json_agg(row_to_json(tm)) FROM (
      SELECT
        m.id,
        left(COALESCE(m.raw_title, ''), 120) AS raw_title,
        left(COALESCE(m.title, ''), 140) AS title,
        COALESCE(m.title_source, '') AS title_source,
        m.subject_id,
        COALESCE(s.canonical_name, '') AS subject_name,
        m.semester,
        COALESCE(inst.short_name, CASE WHEN inst.number IS NOT NULL THEN 'И' || inst.number::text ELSE '' END) AS origin_institute,
        m.is_folder,
        COALESCE(m.series_key, '') AS series_key,
        m.files_count,
        m.chunk_count,
        m.status,
        m.moderation_status,
        left(COALESCE(m.moderation_note, ''), 140) AS moderation_note,
        left(COALESCE(m.source_url, ''), 200) AS source_url,
        COALESCE(ws.name, '') AS source_name,
        COALESCE(ws.adapter_name, ws.source_type, '') AS adapter_name,
        COALESCE(ws.tg_username, '') AS tg_username,
        COALESCE(tgm.message_id::text, '') AS tg_msg_id,
        COALESCE(q.ai_classification->>'resolve_mode', CASE WHEN m.subject_id IS NOT NULL THEN 'matched' ELSE 'unmapped' END) AS resolve_mode,
        (
          SELECT json_build_object(
            'raw_name', usc.raw_name,
            'suggested_subject_id', usc.suggested_subject_id,
            'occurrences', usc.occurrences
          )
          FROM unmapped_subject_candidates usc
          WHERE m.subject_id IS NULL AND usc.sample_material_id = m.id
          ORDER BY usc.id DESC
          LIMIT 1
        ) AS unmapped,
        COALESCE((
          SELECT json_agg(json_build_object(
            'file_id', mf.id,
            'variant_label', COALESCE(mf.variant_label, ''),
            'sanitization_status', mf.sanitization_status,
            'source_ext', COALESCE(mf.source_ext, mf.original_ext, ''),
            'redactions_count', COALESCE(mf.redactions_count, 0),
            'mode', COALESCE(mf.sanitization_meta->>'mode', ''),
            'categories', COALESCE(mf.sanitization_meta->'categories', '[]'::jsonb),
            'residual_pii', COALESCE(mf.sanitization_meta->'residual_pii', '[]'::jsonb)
          ) ORDER BY mf.id)
          FROM material_files mf
          WHERE mf.material_id = m.id
        ), '[]'::json) AS files
      FROM materials m
      LEFT JOIN subjects s ON s.id = m.subject_id
      LEFT JOIN institutes inst ON inst.id = m.origin_institute_id
      LEFT JOIN LATERAL (
        SELECT sq.source_id, sq.id AS queue_id, sq.ai_classification
        FROM scraped_items_queue sq
        WHERE sq.material_id = m.id
        ORDER BY sq.id DESC
        LIMIT 1
      ) q ON true
      LEFT JOIN web_sources ws ON ws.id = q.source_id
      LEFT JOIN LATERAL (
        SELECT tm2.message_id
        FROM telegram_messages tm2
        WHERE tm2.queue_item_id = q.queue_id
        ORDER BY tm2.id DESC
        LIMIT 1
      ) tgm ON true
      WHERE GREATEST(m.created_at, m.updated_at) > :'prev_tick_ts'::timestamptz
         OR m.id > :last_seen_id::bigint
      ORDER BY m.id DESC
      LIMIT 120
    ) tm
  ), '[]'::json),
  'sanitizer_summary', json_build_object(
    'by_status', COALESCE((
      SELECT json_object_agg(st, n)
      FROM (SELECT COALESCE(sanitization_status, 'null') AS st, count(*) AS n FROM material_files GROUP BY 1) x
    ), '{}'::json),
    'by_mode', COALESCE((
      SELECT json_agg(row_to_json(bm)) FROM (
        SELECT
          COALESCE(NULLIF(sanitization_meta->>'mode', ''), sanitization_status, 'unknown') AS mode,
          count(*) AS files_count,
          COALESCE(sum(COALESCE(redactions_count, 0)), 0) AS redactions_sum,
          count(*) FILTER (WHERE COALESCE(redactions_count, 0) > 0) AS redacted_files
        FROM material_files
        GROUP BY 1
        ORDER BY 2 DESC, 1 ASC
      ) bm
    ), '[]'::json),
    'doc_conversion', (
      SELECT json_build_object(
        'total_doc', count(*) FILTER (WHERE lower(COALESCE(source_ext, '')) = 'doc' OR lower(COALESCE(original_ext, '')) = 'doc'),
        'converted_ok', count(*) FILTER (WHERE lower(COALESCE(source_ext, '')) = 'doc' AND sanitization_status IN ('clean', 'skipped_official')),
        'doc_legacy_or_failed', count(*) FILTER (WHERE (lower(COALESCE(source_ext, '')) = 'doc' OR lower(COALESCE(original_ext, '')) = 'doc') AND sanitization_status IN ('manual_review', 'failed'))
      )
      FROM material_files
    )
  ),
  'sources_matrix', COALESCE((
    SELECT json_agg(row_to_json(sm)) FROM (
      SELECT
        ws.id AS source_id,
        left(ws.name, 60) AS name,
        ws.adapter_name,
        ws.source_type,
        COALESCE(inst.short_name, CASE WHEN inst.number IS NOT NULL THEN 'И' || inst.number::text ELSE '' END) AS default_institute,
        ws.is_active,
        COALESCE(ws.last_status, '') AS last_status,
        ws.empty_runs_count,
        ws.consecutive_dns_failures,
        COALESCE(ws.frozen_reason, '') AS frozen_reason,
        COALESCE(cp.pages_total, 0) AS pages_total,
        COALESCE(cp.pages_2xx, 0) AS pages_2xx,
        COALESCE(cp.pages_3xx, 0) AS pages_3xx,
        COALESCE(cp.pages_4xx, 0) AS pages_4xx,
        COALESCE(cp.pages_5xx, 0) AS pages_5xx,
        COALESCE(lr.status, '') AS last_run_status,
        COALESCE(lr.pages_scanned, 0) AS last_run_scanned,
        COALESCE(lr.items_created, 0) AS last_run_created,
        COALESCE(lr.items_skipped, 0) AS last_run_skipped,
        left(COALESCE(lr.error_summary, ws.last_error, ''), 120) AS last_error
      FROM web_sources ws
      LEFT JOIN institutes inst ON inst.id = ws.default_institute_id
      LEFT JOIN LATERAL (
        SELECT
          count(*) AS pages_total,
          count(*) FILTER (WHERE http_status BETWEEN 200 AND 299) AS pages_2xx,
          count(*) FILTER (WHERE http_status BETWEEN 300 AND 399) AS pages_3xx,
          count(*) FILTER (WHERE http_status BETWEEN 400 AND 499) AS pages_4xx,
          count(*) FILTER (WHERE http_status >= 500) AS pages_5xx
        FROM crawled_pages cp0
        WHERE cp0.source_id = ws.id
      ) cp ON true
      LEFT JOIN LATERAL (
        SELECT cr.status, cr.pages_scanned, cr.items_created, cr.items_skipped, cr.error_summary
        FROM crawl_runs cr
        WHERE cr.source_id = ws.id
        ORDER BY cr.id DESC
        LIMIT 1
      ) lr ON true
      WHERE ws.source_type <> 'telegram'
      ORDER BY ws.is_active DESC, ws.id ASC
      LIMIT 80
    ) sm
  ), '[]'::json),
  'tg_media_retries', json_build_object(
    'by_status', COALESCE((
      SELECT json_object_agg(st, n)
      FROM (SELECT COALESCE(status, 'null') AS st, count(*) AS n FROM tg_media_retries GROUP BY 1) r
    ), '{}'::json),
    'top_errors', COALESCE((
      SELECT json_agg(row_to_json(te)) FROM (
        SELECT left(COALESCE(last_error, ''), 120) AS last_error, count(*) AS n
        FROM tg_media_retries
        WHERE COALESCE(last_error, '') <> ''
        GROUP BY 1
        ORDER BY 2 DESC
        LIMIT 10
      ) te
    ), '[]'::json)
  ),
  'tracked_repositories', COALESCE((
    SELECT json_agg(row_to_json(tr)) FROM (
      SELECT provider, COALESCE(last_status, 'null') AS last_status, is_active, count(*) AS n,
             COALESCE(sum(files_ingested), 0) AS files_ingested,
             COALESCE(sum(pending_files_count), 0) AS pending_files
      FROM tracked_repositories
      GROUP BY 1, 2, 3
      ORDER BY 1, 2
    ) tr
  ), '[]'::json),
  'discovered_sources', COALESCE((
    SELECT json_agg(row_to_json(ds)) FROM (
      SELECT source_type, status, COALESCE(decided_by, '') AS decided_by,
             left(COALESCE(preview_meta->>'reject_reason', ''), 80) AS reject_reason,
             count(*) AS n
      FROM discovered_sources
      GROUP BY 1, 2, 3, 4
      ORDER BY 5 DESC, 1, 2
      LIMIT 40
    ) ds
  ), '[]'::json),
  'outbox_events', json_build_object(
    'breakdown', COALESCE((
      SELECT json_agg(row_to_json(ob)) FROM (
        SELECT event_type, status, count(*) AS n
        FROM outbox_events
        GROUP BY 1, 2
        ORDER BY 1, 2
      ) ob
    ), '[]'::json),
    'pending_max_age_s', COALESCE((
      SELECT round(EXTRACT(EPOCH FROM (now() - min(created_at))))
      FROM outbox_events
      WHERE status = 'pending'
    ), 0)
  ),
  'scraped_items_queue', COALESCE((
    SELECT json_agg(row_to_json(sq)) FROM (
      SELECT COALESCE(ws.adapter_name, ws.source_type, 'unknown') AS adapter,
             q.moderation_status, count(*) AS n
      FROM scraped_items_queue q
      LEFT JOIN web_sources ws ON ws.id = q.source_id
      GROUP BY 1, 2
      ORDER BY 1, 2
    ) sq
  ), '[]'::json),
  'anomalies_data', json_build_object(
    'approved_zero_chunks_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT id FROM materials
        WHERE status = 'ready'
          AND moderation_status = 'approved'
          AND COALESCE(chunk_count, 0) = 0
          AND created_at < now() - interval '20 minutes'
        ORDER BY id DESC LIMIT 50
      ) t
    ), '[]'::json),
    'raw_title_stuck_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT id FROM materials
        WHERE moderation_status = 'approved'
          AND title_source IN ('raw', 'filename')
          AND created_at < now() - interval '15 minutes'
        ORDER BY id DESC LIMIT 50
      ) t
    ), '[]'::json),
    'bracket_leak_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT id FROM materials
        WHERE moderation_status <> 'rejected'
          AND (
            COALESCE(title, '') ~* '\[\s*скрыто\s*\]'
            OR (char_length(COALESCE(title, '')) - char_length(replace(COALESCE(title, ''), '(', '')))
               <> (char_length(COALESCE(title, '')) - char_length(replace(COALESCE(title, ''), ')', '')))
            OR (char_length(COALESCE(title, '')) - char_length(replace(COALESCE(title, ''), '[', '')))
               <> (char_length(COALESCE(title, '')) - char_length(replace(COALESCE(title, ''), ']', '')))
          )
        ORDER BY id DESC LIMIT 50
      ) t
    ), '[]'::json),
    'official_skipped_llm_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT DISTINCT m.id FROM materials m
        JOIN material_files mf ON mf.material_id = m.id
        WHERE m.status = 'ready'
          AND m.moderation_status <> 'rejected'
          AND mf.sanitization_status = 'skipped_official'
          AND m.title_source = 'raw'
          AND m.created_at < now() - interval '20 minutes'
        ORDER BY m.id DESC LIMIT 50
      ) t
    ), '[]'::json),
    'drawing_pdf_total', (
      SELECT count(*) FROM material_files
      WHERE lower(COALESCE(source_ext, original_ext, '')) = 'pdf'
    ),
    'drawing_stamp_count', (
      SELECT count(*) FROM material_files
      WHERE lower(COALESCE(source_ext, original_ext, '')) = 'pdf'
        AND (
          sanitization_meta->>'mode' = 'drawing_gost_stamp'
          OR COALESCE(sanitization_note, '') ~* 'drawing_gost_stamp'
        )
    ),
    'drawing_stamp_ids', COALESCE((
      SELECT json_agg(material_id) FROM (
        SELECT DISTINCT material_id FROM material_files
        WHERE sanitization_meta->>'mode' = 'drawing_gost_stamp'
           OR COALESCE(sanitization_note, '') ~* 'drawing_gost_stamp'
        ORDER BY material_id DESC LIMIT 30
      ) t
    ), '[]'::json),
    'student_zero_redactions_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT DISTINCT m.id FROM materials m
        JOIN material_files mf ON mf.material_id = m.id
        WHERE (m.tags::text[] @> ARRAY['anonymous-source'] OR m.uploader_kind IN ('web', 'bot'))
          AND mf.sanitization_status = 'clean'
          AND COALESCE(mf.redactions_count, 0) = 0
          AND lower(COALESCE(mf.source_ext, mf.original_ext, '')) IN ('pdf', 'docx', 'doc')
          AND COALESCE(mf.sanitization_meta->>'mode', '') <> 'drawing_gost_stamp'
        ORDER BY m.id DESC LIMIT 30
      ) t
    ), '[]'::json),
    'series_unmerged_collisions', COALESCE((
      SELECT json_agg(row_to_json(sc)) FROM (
        SELECT series_key, json_agg(id ORDER BY id) AS material_ids
        FROM materials
        WHERE moderation_status = 'approved'
          AND series_key IS NOT NULL
          AND created_at < now() - interval '10 minutes'
        GROUP BY series_key
        HAVING count(*) >= 2
        ORDER BY count(*) DESC, series_key ASC
        LIMIT 25
      ) sc
    ), '[]'::json),
    'raw_storage_orphan_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT DISTINCT m.id FROM materials m
        JOIN material_files mf ON mf.material_id = m.id
        WHERE m.status = 'ready'
          AND mf.raw_storage_key IS NOT NULL
          AND COALESCE(mf.sanitization_status, '') NOT IN ('manual_review', 'failed')
          AND m.updated_at < now() - interval '10 minutes'
        ORDER BY m.id DESC LIMIT 50
      ) t
    ), '[]'::json),
    'frozen_or_dns_sources', COALESCE((
      SELECT json_agg(row_to_json(fs)) FROM (
        SELECT id, left(name, 60) AS name, COALESCE(frozen_reason, '') AS frozen_reason,
               consecutive_dns_failures
        FROM web_sources
        WHERE frozen_reason = 'nxdomain_auto_frozen' OR consecutive_dns_failures >= 2
        ORDER BY id ASC LIMIT 50
      ) fs
    ), '[]'::json),
    'tick_files_total', (
      SELECT count(*) FROM material_files
      WHERE created_at > :'prev_tick_ts'::timestamptz
    ),
    'tick_quarantined_pii_count', (
      SELECT count(DISTINCT mf.material_id) FROM material_files mf
      JOIN materials m ON m.id = mf.material_id
      WHERE mf.created_at > :'prev_tick_ts'::timestamptz
        AND (
          mf.sanitization_status IN ('manual_review', 'failed')
          OR COALESCE(m.moderation_note, '') ~* 'карантин пдн|residual_pii|personal_journal'
        )
    ),
    'tick_quarantined_pii_ids', COALESCE((
      SELECT json_agg(id) FROM (
        SELECT DISTINCT mf.material_id AS id FROM material_files mf
        JOIN materials m ON m.id = mf.material_id
        WHERE mf.created_at > :'prev_tick_ts'::timestamptz
          AND (
            mf.sanitization_status IN ('manual_review', 'failed')
            OR COALESCE(m.moderation_note, '') ~* 'карантин пдн|residual_pii|personal_journal'
          )
        ORDER BY mf.material_id DESC LIMIT 30
      ) t
    ), '[]'::json)
  )
)::text;
"""


def mask_no_pii(text: str | None) -> str:
    """Дополнительная защита вывода X-Ray от случайных email/телефонов."""
    val = str(text or "")
    if not val:
        return ""
    val = _EMAIL_MASK_RE.sub("[email]", val)
    val = _PHONE_MASK_RE.sub("[phone]", val)
    return val


def _sanitize_material_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    out["raw_title"] = mask_no_pii(out.get("raw_title"))
    out["title"] = mask_no_pii(out.get("title"))
    out["moderation_note"] = mask_no_pii(out.get("moderation_note"))
    url = str(out.get("source_url") or "")
    out["source_url"] = url.split("?", 1)[0] if "?" in url else url
    return out


def sanitize_xray_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Удаляет возможные query-токены и контакты из JSON-среза X-Ray."""
    items = payload.get("tick_materials")
    if isinstance(items, list):
        payload["tick_materials"] = [
            _sanitize_material_row(item) if isinstance(item, dict) else item
            for item in items
        ]
    return payload


def _safe_prev_tick_ts(prev_tick_ts: str | None) -> str:
    dt = parse_iso(prev_tick_ts)
    if dt is None:
        return "1970-01-01T00:00:00+00:00"
    return dt.astimezone(timezone.utc).isoformat()


def collect_xray_db(
    compose_dir: Any,
    *,
    prev_tick_ts: str | None = None,
    last_seen_id: int = 0,
    db_user: str = "forum",
    db_name: str = "forum",
) -> dict[str, Any]:
    """Выполняет параметризованный read-only X-Ray запрос к PostgreSQL."""
    safe_ts = _safe_prev_tick_ts(prev_tick_ts)
    safe_id = max(0, int(last_seen_id or 0))
    rc, out, err = compose_cmd(
        compose_dir,
        "exec", "-T", "db", "psql",
        "-U", db_user, "-d", db_name,
        "-v", "ON_ERROR_STOP=1",
        "-v", f"prev_tick_ts={safe_ts}",
        "-v", f"last_seen_id={safe_id}",
        "-At",
        input_text=XRAY_SQL_SCRIPT,
        timeout=120,
    )
    if rc != 0:
        return {"error": (err or out or "xray psql failed")[:400]}
    text = (out or "").strip()
    if not text:
        return {"error": "xray psql: пустой ответ"}
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return sanitize_xray_payload(parsed)
            except ValueError as exc:
                return {"error": f"xray psql JSON parse: {exc}", "raw": line[:300]}
    return {"error": "xray psql: JSON не найден", "raw": text[:300]}
