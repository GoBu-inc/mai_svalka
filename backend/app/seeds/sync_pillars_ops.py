"""Вспомогательные алгоритмы для `sync_pillars_mai.py` и парсера `EP_*.pdf` (<= 650 L)."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import text

# --- Pillar 1: Институт №12 и синхронизация sources.yaml -> web_sources --------
I12_MISSING_DEPTS: tuple[tuple[str, str], ...] = (
    ("1202", "Кафедра 1202"),
    ("1205", "Кафедра 1205"),
    ("1206", "Кафедра 1206"),
)
SELFTEST_WEB_SOURCE_IDS: tuple[int, ...] = (91, 92)

_SLUG_TO_INST_NUM: dict[str, int] = {
    "avia": 1, "engines": 2, "control": 3, "radioelectronics": 4,
    "economics": 5, "space": 6, "robotics": 7, "computing": 8,
    "engineering": 9, "foreign": 10, "materials": 11, "production": 12, "advanced": 14,
}
_SOURCE_INST_NAME_RE = re.compile(r"институт\s*№\s*(\d{1,2})\b", re.IGNORECASE)
_SOURCE_DEPT_NAME_RE = re.compile(r"(?:кафедр[аы]\s*|mai)(\d{3,4})\b", re.IGNORECASE)

# --- Pillar 4: Чистка subjects (опечатки, регистр, дефисы, 9 дублей + 1479->908)
STUB_SUBJECT_ID = 24
SUBJECT_TYPO_FIXES: dict[int, str] = {
    199: "Анализ данных с использованием Microsoft Office Excel",
    908: "Планирование эксперимента и методы обработки экспериментальных данных",
    155: "Аэродинамика ЛА",
    149: "Основы проектирования ЛА",
    854: "Риск-менеджмент проектов",
    644: "Информационные технологии в производстве авиационных приборов и измерительно-вычислительных комплексов",
    642: "Элионные технологии при производстве авиационных приборов и измерительно-вычислительных комплексов",
    254: "Тепломассообмен между потоком и поверхностью. Теория, расчетные модели",
}
CONFIRMED_SUBJECT_MERGES: tuple[tuple[int, int, str], ...] = (
    (967, 177, "pillar4_confirmed_dupe"), (1032, 986, "pillar4_confirmed_dupe"),
    (241, 18, "pillar4_confirmed_dupe"), (665, 18, "pillar4_confirmed_dupe"),
    (183, 152, "pillar4_confirmed_dupe"), (747, 700, "pillar4_confirmed_dupe"),
    (571, 213, "pillar4_confirmed_dupe"), (678, 773, "pillar4_confirmed_dupe"),
    (1520, 713, "pillar4_confirmed_dupe"), (1479, 908, "pillar4_confirmed_dupe"),
)

# --- Pillar 3/4: EP_*.pdf парсер и study_programs ---------------------------
_SEM_INT_RE = re.compile(r"(?<![.\d])(1[0-2]|[1-9])(?![.\d])")
_EP_YEAR_RE = re.compile(r"(\d{4})-(\d{2})")
_URL_DEPT_HINT_EXT_RE = re.compile(
    r"(?:МАИ_(?:ОЦ\s*)?|_)((?:И-\d{2}|\d{3,4}))(?:\.pdf|[._\s]|$)",
    re.IGNORECASE,
)
_SPACE_RE = re.compile(r"\s+")

_SOURCE_FIELDS: tuple[str, ...] = (
    "name", "base_url", "source_type", "adapter_name", "crawl_interval_hours",
    "max_pages", "allowed_domains", "config_json", "is_active",
    "chat_ref", "tg_chat_id", "default_institute_id", "default_subject_id",
    "last_message_id", "history_limit",
)


def parse_semesters_cell(cell_text: str | None) -> list[int]:
    """Извлекает отсортированные уникальные номера семестров `1..12` из ячейки."""
    raw = str(cell_text or "").strip()
    if not raw:
        return []
    found: set[int] = set()
    for m in _SEM_INT_RE.finditer(raw):
        val = int(m.group(1))
        if 1 <= val <= 12:
            found.add(val)
    return sorted(found)


def _find_table_columns(rows: list[list[Any]]) -> tuple[int | None, list[int]]:
    """Ищет `(name_col, sem_cols)` в шапке таблицы `EP_*.pdf`."""
    name_col: int | None = None
    sem_cols: list[int] = []
    sem_group_start: int | None = None
    hours_start: int | None = None

    for row in rows[:6]:
        for idx, raw_cell in enumerate(row):
            low = _SPACE_RE.sub(" ", str(raw_cell or "").lower()).strip()
            if not low:
                continue
            if "назван" in low and ("дисциплин" in low or "модул" in low or "практик" in low):
                name_col = idx
            if "распределение" in low and "семестр" in low and sem_group_start is None:
                sem_group_start = idx
            if any(
                tok in low
                for tok in ("экзамен", "зачет", "зачёт", "курсовые проект", "курсовые работ")
            ) and "часов" not in low:
                if idx not in sem_cols:
                    sem_cols.append(idx)
            if any(tok in low for tok in ("виды занятий", "трудоемкость", "трудоёмкость")) or low == "зе":
                if hours_start is None or idx < hours_start:
                    hours_start = idx

    if sem_cols:
        sem_cols = sorted(c for c in sem_cols if hours_start is None or c < hours_start)
        if name_col is None and sem_cols:
            name_col = max(0, sem_cols[0] - 1)
        return name_col, sem_cols

    if sem_group_start is not None:
        end = hours_start if hours_start and hours_start > sem_group_start else sem_group_start + 4
        sem_cols = list(range(sem_group_start, min(end, sem_group_start + 4)))
        if name_col is None:
            name_col = max(0, sem_group_start - 1)
        return name_col, sem_cols
    return None, []


_EP_HEADER_SKIP_PREFIXES: tuple[str, ...] = (
    "название дисц", "блок ", "обязательная часть", "часть, формир",
    "базовая часть", "вариативная часть", "элективные дисц",
    "дисциплины по выбору", "итого", "всего",
)


def _extract_rows_from_words(
    page: Any,
    *,
    saved_bounds: tuple[float, float, float] | None = None,
) -> tuple[list[tuple[str, list[int]]], tuple[float, float, float] | None]:
    """Row-clustering fallback по `page.get_text('words')` без границ таблицы."""
    words = page.get_text("words") or []
    if not words:
        return [], saved_bounds

    header_y_max = 0.0
    left_col_x1: float | None = None
    header_name_x0: float | None = None
    sem_x0: float | None = None
    sem_x1: float | None = None

    for x0, y0, x1, y1, w, *_ in words:
        low = str(w or "").strip().lower()
        if y0 >= 450:
            continue
        if (low in ("№", "по", "порядку", "кафедра") or "обеспечивающ" in low) and x1 < 120:
            left_col_x1 = x1 if left_col_x1 is None else max(left_col_x1, x1)
            header_y_max = max(header_y_max, y1)
        if any(k in low for k in ("назван", "дисциплин")):
            header_name_x0 = x0 if header_name_x0 is None else min(header_name_x0, x0)
            header_y_max = max(header_y_max, y1)
        if any(k in low for k in ("распределен", "экзамен", "зачет", "зачёт", "курсовые")):
            sem_x0 = x0 - 4.0 if sem_x0 is None else min(sem_x0, x0 - 4.0)
            header_y_max = max(header_y_max, y1)
        if low in ("зе", "з.е.", "виды", "часах"):
            if sem_x0 is not None and x0 > sem_x0 + 20.0:
                sem_x1 = x0 - 2.0 if sem_x1 is None else min(sem_x1, x0 - 2.0)
            header_y_max = max(header_y_max, y1)

    if sem_x0 is not None:
        if sem_x1 is None:
            sem_x1 = sem_x0 + 180.0
        if left_col_x1 is not None:
            name_x0 = left_col_x1 + 3.0
        elif header_name_x0 is not None:
            name_x0 = max(0.0, header_name_x0 - 70.0)
        else:
            name_x0 = max(0.0, sem_x0 - 220.0)
        bounds = (name_x0, sem_x0, sem_x1)
    elif saved_bounds is not None:
        name_x0, sem_x0, sem_x1 = saved_bounds
        bounds = saved_bounds
        header_y_max = 0.0
    else:
        return [], None

    body = sorted((w for w in words if w[1] > header_y_max + 2.0), key=lambda it: (round(it[1], 1), it[0]))
    clusters: list[list[tuple[float, float, float, float, str]]] = []
    for x0, y0, x1, y1, txt, *_ in body:
        if not clusters or abs(y0 - clusters[-1][0][1]) > 3.5:
            clusters.append([(x0, y0, x1, y1, str(txt))])
        else:
            clusters[-1].append((x0, y0, x1, y1, str(txt)))

    items: list[dict[str, Any]] = []
    for row_words in clusters:
        row_words.sort(key=lambda it: it[0])
        y_mid = row_words[0][1]
        has_left_id = any(((x0 + x1) / 2.0) < (name_x0 - 2.0) and any(ch.isdigit() for ch in t) for x0, _, x1, _, t in row_words)
        has_right_hours = any(((x0 + x1) / 2.0) > (sem_x1 + 2.0) and any(ch.isdigit() for ch in t) for x0, _, x1, _, t in row_words)
        name_parts = [t for x0, _, x1, _, t in row_words if (name_x0 - 2.0) <= ((x0 + x1) / 2.0) < sem_x0]
        sem_parts = [t for x0, _, x1, _, t in row_words if sem_x0 <= ((x0 + x1) / 2.0) <= sem_x1]
        name = _SPACE_RE.sub(" ", " ".join(name_parts)).strip()
        if not name:
            continue
        low_name = name.lower()
        if low_name.startswith(_EP_HEADER_SKIP_PREFIXES) or low_name.endswith(" цикл"):
            continue
        sems = parse_semesters_cell(" ".join(sem_parts))

        if items:
            prev = items[-1]
            dy = y_mid - prev["y"]
            if 0.0 <= dy <= 16.0 and not has_left_id:
                # 1) Перенос 2-й строки названия без дублирования часов/семестров
                if not sems and not has_right_hours and prev["has_left_id"]:
                    prev["name"] = f"{prev['name']} {name}".strip()
                    prev["y"] = y_mid
                    continue
                # 2) Первая строка была без семестров (текст на 2 строки, семестры на 2-й)
                if not prev["sems"] and not prev["has_right_hours"] and (sems or name[:1].islower()):
                    prev["name"] = f"{prev['name']} {name}".strip()
                    prev["sems"] = sems
                    prev["has_right_hours"] = has_right_hours
                    prev["y"] = y_mid
                    continue

        if len(name) >= 3:
            items.append({
                "name": name,
                "sems": sems,
                "y": y_mid,
                "has_left_id": has_left_id,
                "has_right_hours": has_right_hours,
            })

    return [(it["name"], it["sems"]) for it in items], bounds


def extract_ep_rows_from_pdf(
    pdf_bytes: bytes,
    *,
    max_pages: int = 15,
) -> tuple[list[tuple[str, list[int]]], str]:
    """Извлекает `(discipline_name, semesters)` из `EP_*.pdf` через `find_tables()` + `words` fallback."""
    import pymupdf

    doc = None
    rows_out: list[tuple[str, list[int]]] = []
    full_lines: list[str] = []
    saved_name_col: int | None = None
    saved_sem_cols: list[int] = []
    saved_col_count: int = 0
    saved_word_bounds: tuple[float, float, float] | None = None

    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        for pno in range(min(len(doc), max_pages)):
            page = doc.load_page(pno)
            txt = page.get_text("text") or ""
            if len(full_lines) < 50:
                full_lines.extend(ln.strip() for ln in txt.splitlines() if ln.strip())

            found_on_page = False
            try:
                tabs = page.find_tables()
                tables = list(getattr(tabs, "tables", ()) or ())
            except Exception:
                tables = []

            for tab in tables:
                ext = tab.extract() or []
                if not ext:
                    continue
                name_col, sem_cols = _find_table_columns(ext)
                if name_col is not None and sem_cols:
                    saved_name_col = name_col
                    saved_sem_cols = sem_cols
                    saved_col_count = max(len(r) for r in ext)
                elif (
                    saved_name_col is not None
                    and saved_sem_cols
                    and max(len(r) for r in ext) == saved_col_count
                ):
                    name_col = saved_name_col
                    sem_cols = saved_sem_cols
                else:
                    continue

                found_on_page = True
                for row in ext:
                    if name_col >= len(row):
                        continue
                    raw_name = _SPACE_RE.sub(" ", str(row[name_col] or "")).strip()
                    if len(raw_name) < 3:
                        continue
                    low_name = raw_name.lower()
                    if low_name.startswith(_EP_HEADER_SKIP_PREFIXES):
                        continue
                    sems_set: set[int] = set()
                    for ci in sem_cols:
                        if ci < len(row):
                            sems_set.update(parse_semesters_cell(row[ci]))
                    rows_out.append((raw_name, sorted(sems_set)))

            if not found_on_page:
                word_rows, saved_word_bounds = _extract_rows_from_words(
                    page, saved_bounds=saved_word_bounds
                )
                if word_rows:
                    rows_out.extend(word_rows)
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        pymupdf.TOOLS.store_shrink(100)

    header_snippet = " ".join(full_lines[:40])[:1000]
    return rows_out, header_snippet


def load_sources_yaml(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [dict(item) for item in (data.get("sources") or []) if isinstance(item, dict)]


def infer_institute_number_for_source(
    item: dict[str, Any],
    dept_inst_by_code: dict[str, int],
) -> int | None:
    cfg = dict(item.get("config_json") or {})
    for key in ("default_institute_number", "default_institute"):
        val = item.get(key) if item.get(key) is not None else cfg.get(key)
        if val is not None:
            try:
                num = int(val)
                if 1 <= num <= 14 and num != 13:
                    return num
            except (TypeError, ValueError):
                pass

    name = str(item.get("name") or "")
    m_inst = _SOURCE_INST_NAME_RE.search(name)
    if m_inst:
        num = int(m_inst.group(1))
        if 1 <= num <= 14 and num != 13:
            return num

    urls = [
        str(item.get("base_url") or ""),
        *(str(u) for u in (item.get("start_urls") or [])),
        *(str(u) for u in (cfg.get("seed_urls") or [])),
        *(str(u) for u in (cfg.get("list_urls") or [])),
    ]
    joined = " ".join(urls).lower()
    if "institute12mai.ru" in joined:
        return 12
    for slug, num in _SLUG_TO_INST_NUM.items():
        if f"institutes.mai.ru/{slug}/" in joined:
            return num

    m_dept = _SOURCE_DEPT_NAME_RE.search(f"{name} {joined}")
    if m_dept:
        code = m_dept.group(1)
        if code in dept_inst_by_code:
            return dept_inst_by_code[code]
        if len(code) == 3 and code[0].isdigit():
            num = int(code[0])
            if 1 <= num <= 9:
                return num
        if code.startswith("120"):
            return 12
    return None


def normalize_source_payload(
    item: dict[str, Any],
    inst_by_number: dict[int, int],
    dept_inst_by_code: dict[str, int],
) -> dict[str, Any]:
    """Преобразует запись `sources.yaml` к контракту `web_sources`."""
    payload: dict[str, Any] = {k: item[k] for k in _SOURCE_FIELDS if k in item}
    payload["source_type"] = str(item.get("source_type") or item.get("kind") or "edu_archive")
    payload.setdefault("allowed_domains", [])
    payload.setdefault("is_active", True)

    cfg = dict(item.get("config_json") or {})
    if item.get("start_urls") and not cfg.get("seed_urls"):
        cfg["seed_urls"] = list(item["start_urls"])
    tls_policy = item.get("tls_policy") or cfg.get("tls_policy")
    if tls_policy:
        cfg["tls_policy"] = tls_policy
        if str(tls_policy).lower() in ("insecure", "no_verify", "skip_verify"):
            cfg["verify_ssl"] = False
    payload["config_json"] = cfg

    if payload.get("default_institute_id") is None:
        inst_num = infer_institute_number_for_source(item, dept_inst_by_code)
        if inst_num is not None and inst_num in inst_by_number:
            payload["default_institute_id"] = inst_by_number[inst_num]
    return payload


def repair_program_name(raw_name: str | None) -> str:
    """Чинит оборванные кавычки в `study_programs.name`."""
    s = _SPACE_RE.sub(" ", str(raw_name or "")).strip()
    if not s:
        return s
    if s.count('"') % 2 == 1:
        s = f'{s}"'
    return s[:400]


def canonical_program_name_key(raw_name: str | None) -> str:
    return repair_program_name(raw_name).replace('"', "").replace("«", "").replace("»", "").lower().strip()


def merge_program_urls(*url_lists: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for seq in url_lists:
        for u in seq or []:
            s = str(u or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return sort_ep_urls_newest_first(out)


def sort_ep_urls_newest_first(urls: list[str]) -> list[str]:
    def _key(u: str) -> tuple[int, str]:
        m = _EP_YEAR_RE.search(u)
        yr = int(m.group(1)) if m else 0
        return (-yr, u)

    return sorted(urls, key=_key)


def infer_program_inst_from_urls(
    urls: list[str],
    dept_by_code: dict[str, tuple[int, int]],
    inst_by_number: dict[int, int],
) -> tuple[int | None, int | None]:
    """Определяет `(institute_id, department_id)` по URL файлов `EP_*`/`Annotations_*`."""
    for u in urls:
        m = _URL_DEPT_HINT_EXT_RE.search(str(u or ""))
        if not m:
            continue
        code = m.group(1).strip().upper()
        if code in dept_by_code:
            return dept_by_code[code]
        digits = re.sub(r"\D", "", code)
        if not digits:
            continue
        if len(digits) == 4 and digits.startswith(("19", "20")):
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


def sync_sources_and_i12_depts(engine: Any, *, sources_yaml: Path | None, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn:
        inst_by_number = {int(num): int(iid) for iid, num in conn.execute(text("SELECT id, number FROM institutes")).all()}
        dept_rows = conn.execute(text("SELECT id, code, institute_id FROM departments")).all()
        existing_depts = {str(code).strip().upper() for _, code, _ in dept_rows}
        inst_num_by_id = {iid: num for num, iid in inst_by_number.items()}
        dept_inst_by_code = {
            str(code).strip().upper(): inst_num_by_id[int(iid)]
            for _, code, iid in dept_rows if iid is not None and int(iid) in inst_num_by_id
        }
        selftest_existing = [
            int(x) for x in conn.execute(
                text("SELECT id FROM web_sources WHERE id = ANY(:ids) ORDER BY id"),
                {"ids": list(SELFTEST_WEB_SOURCE_IDS)},
            ).scalars().all()
        ]
    i12_id = inst_by_number.get(12)
    missing_i12 = [
        {"code": code, "name": name, "institute_id": i12_id}
        for code, name in I12_MISSING_DEPTS if code not in existing_depts and i12_id is not None
    ]
    raw_sources = load_sources_yaml(sources_yaml) if sources_yaml else []
    payloads = [normalize_source_payload(item, inst_by_number, dept_inst_by_code) for item in raw_sources]
    if apply:
        with engine.begin() as conn:
            if missing_i12:
                conn.execute(text("INSERT INTO departments (code, name, institute_id) VALUES (:code, :name, :institute_id) ON CONFLICT (code) DO NOTHING"), missing_i12)
            for p in payloads:
                row_params = {
                    "name": str(p["name"])[:200], "base_url": str(p["base_url"])[:600],
                    "source_type": str(p["source_type"])[:30], "adapter_name": str(p["adapter_name"])[:60],
                    "crawl_interval_hours": int(p.get("crawl_interval_hours") or 168),
                    "max_pages": int(p.get("max_pages") or 50),
                    "allowed_domains": json.dumps(p.get("allowed_domains") or [], ensure_ascii=False),
                    "config_json": json.dumps(p.get("config_json") or {}, ensure_ascii=False),
                    "is_active": bool(p.get("is_active", True)),
                    "default_institute_id": p.get("default_institute_id"),
                    "default_subject_id": p.get("default_subject_id"),
                }
                conn.execute(
                    text(
                        "INSERT INTO web_sources (name, base_url, source_type, adapter_name, crawl_interval_hours, "
                        "max_pages, allowed_domains, config_json, is_active, default_institute_id, default_subject_id, created_at, updated_at) "
                        "VALUES (:name, :base_url, :source_type, :adapter_name, :crawl_interval_hours, :max_pages, "
                        "CAST(:allowed_domains AS jsonb), CAST(:config_json AS jsonb), :is_active, :default_institute_id, :default_subject_id, now(), now()) "
                        "ON CONFLICT (name) DO UPDATE SET base_url = EXCLUDED.base_url, source_type = EXCLUDED.source_type, "
                        "adapter_name = EXCLUDED.adapter_name, crawl_interval_hours = EXCLUDED.crawl_interval_hours, "
                        "max_pages = EXCLUDED.max_pages, allowed_domains = EXCLUDED.allowed_domains, config_json = EXCLUDED.config_json, "
                        "is_active = EXCLUDED.is_active, default_institute_id = COALESCE(EXCLUDED.default_institute_id, web_sources.default_institute_id), "
                        "default_subject_id = COALESCE(EXCLUDED.default_subject_id, web_sources.default_subject_id), updated_at = now()"
                    ),
                    row_params,
                )
            if selftest_existing:
                conn.execute(text("DELETE FROM web_sources WHERE id = ANY(:ids)"), {"ids": selftest_existing})
    return {
        "i12_depts_to_add": [d["code"] for d in missing_i12],
        "sources_yaml": str(sources_yaml) if sources_yaml else None,
        "sources_yaml_count": len(payloads),
        "sources_with_default_inst": sum(1 for p in payloads if p.get("default_institute_id") is not None),
        "selftest_web_sources_to_delete": selftest_existing,
    }


def merge_program_loser_tx(conn: Any, wid: int, lid: int) -> None:
    """Переносит связи `study_program_subjects`, `study_groups` и `material_applicability` с дубля `lid` на `wid`."""
    conn.execute(
        text(
            "INSERT INTO study_program_subjects ("
            "program_id, subject_id, annotation_excerpt, annotation_embedding, "
            "source_kind, source_url, source_sha256, is_core_general, semesters, updated_at"
            ") SELECT :w, subject_id, annotation_excerpt, annotation_embedding, "
            "source_kind, source_url, source_sha256, is_core_general, "
            "COALESCE(semesters, '{}'::smallint[]), now() "
            "FROM study_program_subjects WHERE program_id = :l "
            "ON CONFLICT (program_id, subject_id) DO UPDATE SET "
            "annotation_excerpt = COALESCE(study_program_subjects.annotation_excerpt, EXCLUDED.annotation_excerpt), "
            "annotation_embedding = COALESCE(study_program_subjects.annotation_embedding, EXCLUDED.annotation_embedding), "
            "source_kind = CASE WHEN study_program_subjects.source_kind = 'annotation_pdf' THEN 'annotation_pdf' "
            "WHEN EXCLUDED.source_kind = 'annotation_pdf' THEN 'annotation_pdf' "
            "WHEN study_program_subjects.source_kind = 'ep_pdf' THEN 'ep_pdf' ELSE EXCLUDED.source_kind END, "
            "is_core_general = study_program_subjects.is_core_general OR EXCLUDED.is_core_general, "
            "semesters = ARRAY(SELECT DISTINCT x FROM unnest("
            "COALESCE(study_program_subjects.semesters, '{}'::smallint[]) || COALESCE(EXCLUDED.semesters, '{}'::smallint[])"
            ") AS x ORDER BY x), updated_at = now()"
        ),
        {"w": wid, "l": lid},
    )
    conn.execute(text("DELETE FROM study_program_subjects WHERE program_id = :l"), {"l": lid})
    conn.execute(text("UPDATE study_groups SET program_id = :w WHERE program_id = :l"), {"w": wid, "l": lid})
    conn.execute(
        text(
            "DELETE FROM material_applicability ma_l WHERE ma_l.program_id = :l AND EXISTS ("
            "SELECT 1 FROM material_applicability ma_w WHERE ma_w.material_id = ma_l.material_id "
            "AND ma_w.scope_type = ma_l.scope_type AND ma_w.institute_id IS NOT DISTINCT FROM ma_l.institute_id "
            "AND ma_w.department_id IS NOT DISTINCT FROM ma_l.department_id AND ma_w.program_id = :w "
            "AND ma_w.group_id IS NOT DISTINCT FROM ma_l.group_id AND ma_w.match_kind = ma_l.match_kind)"
        ),
        {"w": wid, "l": lid},
    )
    conn.execute(text("UPDATE material_applicability SET program_id = :w WHERE program_id = :l"), {"w": wid, "l": lid})
    conn.execute(text("DELETE FROM study_programs WHERE id = :l"), {"l": lid})


def relink_null_program_groups_tx(
    conn: Any,
    groups: list[dict[str, Any]],
    gst_by_group: dict[int, set[int]],
    norm_level_fn: Any,
    norm_form_fn: Any,
    level_compat_fn: Any,
) -> int:
    """Перепривязывает `study_groups` с `program_id IS NULL` к дедуплицированным `study_programs`."""
    fresh_progs = conn.execute(
        text("SELECT id, institute_id, level, form, code FROM study_programs ORDER BY id")
    ).mappings().all()
    progs_by_inst: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for pm in fresh_progs:
        if pm["institute_id"] is not None:
            progs_by_inst[int(pm["institute_id"])].append(dict(pm))
    fresh_sps: dict[int, set[int]] = defaultdict(set)
    for pid, sid in conn.execute(text("SELECT program_id, subject_id FROM study_program_subjects")).all():
        fresh_sps[int(pid)].add(int(sid))

    group_updates: list[dict[str, Any]] = []
    for g in groups:
        if g["program_id"] is not None or g["institute_id"] is None:
            continue
        gid = int(g["id"])
        g_lvl = norm_level_fn(g["level"])
        g_form = norm_form_fn(g["form"])
        cands = [
            pm for pm in progs_by_inst.get(int(g["institute_id"]), [])
            if norm_form_fn(pm["form"]) == g_form and level_compat_fn(g_lvl, norm_level_fn(pm["level"]))
        ]
        if not cands:
            continue
        chosen_pid: int | None = int(cands[0]["id"]) if len(cands) == 1 else None
        if chosen_pid is None:
            g_subjs = gst_by_group.get(gid) or set()
            scored = []
            for pm in cands:
                p_subjs = fresh_sps.get(int(pm["id"])) or set()
                inter = len(g_subjs & p_subjs)
                if inter >= 1:
                    scored.append((inter, inter / max(1, len(g_subjs | p_subjs)), -int(pm["id"]), int(pm["id"])))
            if scored:
                scored.sort(reverse=True)
                chosen_pid = scored[0][3]
        if chosen_pid is not None:
            group_updates.append({"gid": gid, "pid": chosen_pid})

    if group_updates:
        conn.execute(text("UPDATE study_groups SET program_id = :pid WHERE id = :gid"), group_updates)
    return len(group_updates)
