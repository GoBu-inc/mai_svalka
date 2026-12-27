"""Рендер списков, фильтров и карточки материала Библиотеки (Фаза F.5)."""
from __future__ import annotations

import logging
import time
from typing import Any

from . import common as c

PAGE_SIZE, FILTER_PAGE_SIZE, CACHE_TTL_SECONDS = 5, 10, 120.0
SORT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("c", "created_at", "🆕 Новые"),
    ("s", "score", "⭐ По рейтингу"),
    ("d", "downloads", "📥 По скачиваниям"),
    ("r", "relevance", "🎯 По релевантности"),
)
SORT_API_BY_CODE = {code: api for code, api, _ in SORT_OPTIONS}
SORT_LABEL_BY_CODE = {code: label for code, _, label in SORT_OPTIONS}
_CACHE: dict[str, tuple[float, Any]] = {}


def _cache_get(key: str) -> Any | None:
    cached = _CACHE.get(key)
    return cached[1] if cached and (time.monotonic() - cached[0]) < CACHE_TTL_SECONDS else None


def _cache_put(key: str, value: Any) -> Any:
    _CACHE[key] = (time.monotonic(), value)
    return value


async def _fetch_cached_list(cache_key: str, path: str, params: dict | None = None) -> list[dict]:
    cached = _cache_get(cache_key)
    if cached is not None:
        return list(cached)
    try:
        resp = await c.api_get(path, params=params)
        if resp.status_code == 200:
            return _cache_put(cache_key, list(resp.json() or []))
    except Exception as exc:  # noqa: BLE001
        logging.warning("Библиотека: %s недоступно: %s", cache_key, exc)
    return []


async def _institutes() -> list[dict]:
    return await _fetch_cached_list("institutes", "/structure/institutes")


async def _subjects() -> list[dict]:
    """Только предметы с approved-материалами (`with_materials=true`)."""
    return await _fetch_cached_list("subjects", "/directory/subjects", {"with_materials": "true", "limit": 500})


async def _profile(user_id: int | None) -> dict | None:
    try:
        resp = await c.api_get("/me/profile", user_id=user_id)
        return resp.json() or {} if resp.status_code == 200 else None
    except Exception as exc:  # noqa: BLE001
        logging.info("Библиотека: профиль недоступен: %s", exc)
        return None


async def _material(mid: int, user_id: int | None = None) -> dict | None:
    try:
        resp = await c.api_get(f"/materials/{int(mid)}", user_id=user_id)
        return resp.json() or {} if resp.status_code == 200 else None
    except Exception as exc:  # noqa: BLE001
        logging.info("Библиотека: материал #%s недоступен: %s", mid, exc)
        return None


def _institute_label(inst_id: int, institutes: list[dict]) -> str:
    return c.format_institute_label(inst_id, institutes) if inst_id else "Все"


def _subject_label(subj_id: int, subjects: list[dict]) -> str:
    if not subj_id:
        return "Все"
    subject = next((s for s in subjects if int(s.get("id") or 0) == int(subj_id)), None)
    return c.clip_field(subject.get("canonical_name"), 40) if subject else f"#{subj_id}"


def _is_favorite(profile: dict | None, mid: int) -> bool:
    return any(
        ref.get("entity_type") == "material" and int(ref.get("entity_id") or 0) == int(mid)
        for ref in (profile or {}).get("favorites") or []
    )


def _file_display_name(file_item: dict, fallback: str = "file") -> str:
    return str(file_item.get("download_filename") or file_item.get("filename") or fallback)


def _norm_sort(sort_code: str | None) -> str:
    code = str(sort_code or "c").strip()
    return code if code in SORT_API_BY_CODE else "c"


def _norm_course(course: int | str | None) -> int:
    try:
        val = int(course or 0)
    except (TypeError, ValueError):
        return 0
    return val if 1 <= val <= 6 else 0


def list_cb(page: int, inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c") -> str:
    """Компактный callback списка Библиотеки `lb:p:{page}:{inst}:{course}:{subj}:{type}:{sort}`."""
    return f"lb:p:{max(1, int(page))}:{int(inst_id)}:{_norm_course(course)}:{int(subj_id)}:{tcode or 'a'}:{_norm_sort(sort_code)}"


def parse_list_parts(parts: list[str]) -> tuple[int, int, int, int, str, str]:
    """Разбирает `lb:p:...` (8-сегментный новый и 6-сегментный legacy формат)."""
    if len(parts) >= 8:
        return int(parts[2]), int(parts[3]), _norm_course(parts[4]), int(parts[5]), parts[6] or "a", _norm_sort(parts[7])
    return int(parts[2]), int(parts[3]), 0, int(parts[4]), parts[5] if len(parts) > 5 else "a", "c"


def _filter_kb(rows: list[list], inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str):
    rows.append([c.btn("⬅️ К списку", list_cb(1, inst_id, course, subj_id, tcode, sort_code))])
    rows.append(c.menu_row())
    return c.kb(rows)


async def render_library(
    page: int = 1, inst_id: int = 0, subj_id: int = 0, tcode: str = "a",
    user_id: int | None = None, query: str = "", *, course: int = 0, sort_code: str = "c",
) -> tuple[str, object]:
    institutes, subjects = await _institutes(), await _subjects()
    course, sort_code = _norm_course(course), _norm_sort(sort_code)
    params: dict[str, Any] = {"page": max(1, int(page)), "page_size": PAGE_SIZE}
    normalized_type = c.type_from_code(tcode)
    if normalized_type:
        params["type"] = normalized_type
    if inst_id:
        params["institute_id"] = int(inst_id)
    if course:
        params["course"] = course
    if subj_id:
        params["subject_id"] = int(subj_id)
    if query:
        params["q"] = query[:200]
    sort_api = SORT_API_BY_CODE.get(sort_code)
    if sort_api and (sort_code != "c" or not query):
        params["sort"] = sort_api
    try:
        response = await c.api_get("/materials", user_id=user_id, params=params)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Библиотека: список недоступен: %s", exc)
        response = None
    if response is None or response.status_code != 200:
        return (
            "📚 <b>Библиотека</b>\n\nСписок материалов временно недоступен — попробуйте позже.",
            c.kb([[c.btn("🔄 Обновить", list_cb(1, inst_id, course, subj_id, tcode, sort_code))], c.menu_row()]),
        )
    payload = response.json() or {}
    items, total = list(payload.get("items") or []), int(payload.get("total") or 0)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    type_text = c.type_name(normalized_type) if normalized_type else "Все"
    course_text = f"{course} курс" if course else "Все курсы"
    sort_text = SORT_LABEL_BY_CODE.get(sort_code, "🆕 Новые")
    filters_line = (
        f"🏫 {c.esc(_institute_label(inst_id, institutes))} · 🎓 {c.esc(course_text)} · "
        f"📚 {c.esc(_subject_label(subj_id, subjects))} · 🏷 {c.esc(type_text)} · {c.esc(sort_text)}"
        + (f" · 🔍 {c.esc(query[:60])}" if query else "")
    )
    lines = ["📚 <b>Библиотека материалов</b>", f"Фильтры: {filters_line}", f"Найдено: <b>{total}</b> · стр. {page}/{pages}"]
    if not items:
        lines.append("\nНичего не найдено — попробуйте изменить фильтры или запрос.")

    num_row: list = []
    for index, item in enumerate(items, start=1):
        mid = int(item.get("id") or 0)
        title = c.clip_field(c.sanitize_display_text(item.get("title")) or c.clean_text(item.get("title")), 110)
        meta: list[str] = []
        if item.get("discipline"):
            meta.append(c.esc(c.clip_field(c.sanitize_display_text(item.get("discipline")), 40)))
        if item.get("type"):
            meta.append(c.esc(c.type_name(item.get("type"))))
        if item.get("teacher"):
            meta.append("👤 " + c.esc(c.clip_field(c.sanitize_display_text(item.get("teacher")), 30)))
        if str(item.get("status") or "") == "failed":
            meta.append("⚠️ индексация не удалась")
        lines.extend(["", f"{index}. 📄 <b>{c.esc(title)}</b>"])
        if meta:
            lines.append(" · ".join(meta))
        num_row.append(c.btn(f"{index}", f"mt:{mid}"))

    rows: list[list] = [num_row] if num_row else []
    tail = f"{int(inst_id)}:{course}:{int(subj_id)}:{tcode or 'a'}:{sort_code}"
    rows.append([c.btn("🏫 Институт", f"lb:fi:1:{tail}"), c.btn("🎓 Курс", f"lb:fc:{tail}"), c.btn("📚 Предмет", f"lb:fs:1:{tail}")])
    rows.append([c.btn("🏷 Тип", f"lb:ft:{tail}"), c.btn("↕️ Сортировка", f"lb:fo:{tail}"), c.btn("🔍 Поиск", f"lb:q:{tail}")])
    extra_row = [c.btn("🎓 Материалы моей группы", "lb:my")]
    if inst_id or course or subj_id or (tcode and tcode != "a") or query or sort_code != "c":
        extra_row.append(c.btn("♻️ Сбросить фильтры", "lb:x"))
    rows.append(extra_row)
    rows.append(c.pager_custom(lambda p: list_cb(p, inst_id, course, subj_id, tcode, sort_code), page, pages))
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


async def render_filter_institutes(
    page: int, inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c"
) -> tuple[str, object]:
    institutes = await _institutes()
    pages = max(1, (len(institutes) + FILTER_PAGE_SIZE - 1) // FILTER_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * FILTER_PAGE_SIZE
    tail = f"{_norm_course(course)}:{int(subj_id)}:{tcode or 'a'}:{_norm_sort(sort_code)}"
    rows = [
        [c.btn(f"{'✅ ' if int(inst.get('id') or 0) == int(inst_id) else ''}{c.format_institute_short(inst)}", f"lb:si:{int(inst['id'])}:{tail}")]
        for inst in institutes[start : start + FILTER_PAGE_SIZE]
    ]
    rows.append([c.btn("🌐 Все институты", f"lb:si:0:{tail}")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"lb:fi:{p}:{int(inst_id)}:{tail}", page, pages))
    return f"🏫 <b>Фильтр по институту</b>\n<i>Страница {page}/{pages}</i>", _filter_kb(rows, inst_id, course, subj_id, tcode, sort_code)


async def render_filter_courses(
    inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c"
) -> tuple[str, object]:
    course, sort_code = _norm_course(course), _norm_sort(sort_code)
    rows = [
        [c.btn(f"{'✅ ' if course == n else ''}{n} курс", f"lb:sc:{n}:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}:{sort_code}") for n in grp]
        for grp in ((1, 2, 3), (4, 5, 6))
    ]
    rows.append([c.btn("🌐 Все курсы", f"lb:sc:0:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}:{sort_code}")])
    return "🎓 <b>Фильтр по курсу</b>", _filter_kb(rows, inst_id, course, subj_id, tcode, sort_code)


async def render_filter_subjects(
    page: int, inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c"
) -> tuple[str, object]:
    subjects = await _subjects()
    pages = max(1, (len(subjects) + FILTER_PAGE_SIZE - 1) // FILTER_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start, course, sort_code = (page - 1) * FILTER_PAGE_SIZE, _norm_course(course), _norm_sort(sort_code)
    rows = [
        [c.btn(f"{'✅ ' if int(subject.get('id') or 0) == int(subj_id) else ''}{c.clip_field(subject.get('canonical_name'), 38)}", f"lb:ss:{int(subject['id'])}:{int(inst_id)}:{course}:{tcode or 'a'}:{sort_code}")]
        for subject in subjects[start : start + FILTER_PAGE_SIZE]
    ]
    rows.append([c.btn("🌐 Все предметы", f"lb:ss:0:{int(inst_id)}:{course}:{tcode or 'a'}:{sort_code}")])
    if pages > 1:
        rows.append(c.pager_custom(lambda p: f"lb:fs:{p}:{int(inst_id)}:{course}:{int(subj_id)}:{tcode or 'a'}:{sort_code}", page, pages))
    return (
        f"📚 <b>Фильтр по предмету</b> (только предметы с материалами, всего {len(subjects)})\n<i>Страница {page}/{pages}</i>",
        _filter_kb(rows, inst_id, course, subj_id, tcode, sort_code),
    )


async def render_filter_types(
    inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c"
) -> tuple[str, object]:
    course, sort_code = _norm_course(course), _norm_sort(sort_code)
    rows = [
        [c.btn(f"{'✅ ' if (tcode or 'a') == code else ''}{c.type_name(c.type_from_code(code)) if code != 'a' else '🌐 Все типы'}", f"lb:st:{code}:{int(inst_id)}:{course}:{int(subj_id)}:{sort_code}")]
        for code in ("a", "l", "b", "t", "e", "r", "h", "c", "o")
    ]
    return "🏷 <b>Фильтр по типу материала</b>", _filter_kb(rows, inst_id, course, subj_id, tcode, sort_code)


async def render_filter_sorts(
    inst_id: int, course: int, subj_id: int, tcode: str, sort_code: str = "c"
) -> tuple[str, object]:
    course, sort_code = _norm_course(course), _norm_sort(sort_code)
    rows = [[c.btn(f"{'✅ ' if sort_code == code else ''}{label}", f"lb:so:{code}:{int(inst_id)}:{course}:{int(subj_id)}:{tcode or 'a'}")] for code, _api, label in SORT_OPTIONS]
    return "↕️ <b>Сортировка материалов</b>", _filter_kb(rows, inst_id, course, subj_id, tcode, sort_code)


def report_keyboard(mid: int) -> object:
    rows = [[c.btn(label, f"mt:rp:{int(mid)}:{code}")] for code, label in c.REPORT_REASONS]
    rows.append([c.btn("⬅️ К материалу", f"mt:{int(mid)}")])
    return c.kb(rows)


async def render_material_card(mid: int, user_id: int | None) -> tuple[str, object]:
    material = await _material(mid, user_id)
    if not material:
        return (
            f"📄 <b>Материал #{int(mid)}</b>\n\nМатериал не найден или скрыт модерацией.",
            c.kb([[c.btn("🔄 Обновить", f"mt:{int(mid)}")], c.back_row(), c.menu_row()]),
        )
    profile = await _profile(user_id)
    favorite, files = _is_favorite(profile, mid), list(material.get("files") or [])
    title = c.clip_field(c.sanitize_display_text(material.get("title")) or c.clean_text(material.get("title")), 200)
    disc = c.clip_field(c.sanitize_display_text(material.get("discipline")) or "—", 100)
    inst = c.clip_field(c.sanitize_display_text(material.get("institute")) or "—", 100)
    teacher = c.clip_field(c.sanitize_display_text(material.get("teacher")) or "—", 100)
    lines = [
        f"📄 <b>{c.esc(title)}</b>", f"📚 Предмет: {c.esc(disc)}", f"🏫 Институт: {c.esc(inst)}",
        f"🏷 Тип: {c.esc(c.type_name(material.get('type')))}", f"👤 Преподаватель: {c.esc(teacher)}",
    ]
    extra = [f"{int(material['course'])} курс"] if material.get("course") else []
    score, user_vote = int(material.get("score") or 0), int(material.get("user_vote") or 0)
    if score != 0:
        extra.append(f"⭐ Рейтинг: {score}")
    extra.append(f"📥 {int(material.get('downloads') or 0)}")
    lines.append(" · ".join(extra))
    if str(material.get("status") or "") == "failed":
        lines.append("⚠️ <i>Статус: индексация текста не удалась (файл доступен, но не ищется через ИИ).</i>")

    raw_desc = c.sanitize_display_text(material.get("description"))
    if not raw_desc or raw_desc.lower().startswith(("открытый студенческий архив", "автоматически собрано")):
        raw_vs = c.sanitize_display_text(material.get("vision_summary"))
        if raw_vs and not raw_vs.lower().startswith("[vision:"):
            raw_desc = raw_vs
    if (description := c.clip_field(raw_desc, 500)):
        lines.extend(["", f"📝 {c.esc(description)}"])
    lines.append("")
    downloadable: list[dict] = []
    if files:
        lines.append(f"📦 Файлы ({len(files)}):")
        for number, file_item in enumerate(files[:5], start=1):
            name = c.clip_field(_file_display_name(file_item, "file"), 90)
            if str(file_item.get("sanitization_status") or "clean").lower() == "legacy":
                lines.append(f"{number}. {c.esc(name)} — {c.fmt_size(file_item.get('size'))} (🔒 на проверке ПДн)")
            else:
                lines.append(f"{number}. {c.esc(name)} — {c.fmt_size(file_item.get('size'))}")
                downloadable.append(file_item)
        if len(files) > 5:
            lines.append(f"…и ещё {len(files) - 5} файл(ов) на сайте.")
    else:
        lines.append("📦 Файлы: нет доступных файлов.")

    rows: list[list] = [[c.btn(f"📥 Скачать: {c.clip_field(_file_display_name(f, 'файл'), 28)}", f"mt:d:{int(mid)}:{int(f.get('id') or 0)}")] for f in downloadable]
    rows.append([c.btn("✅ 👍" if user_vote == 1 else "👍", f"mt:v:{int(mid)}:1"), c.btn("✅ 👎" if user_vote == -1 else "👎", f"mt:v:{int(mid)}:-1")])
    rows.append([c.btn("💔 Убрать из избранного" if favorite else "⭐ В избранное", f"mt:f:{int(mid)}"), c.btn("🚩 Пожаловаться", f"mt:r:{int(mid)}")])
    source_url = str(material.get("source_url") or "").strip()
    if source_url.startswith(("http://", "https://")):
        rows.append([c.url_btn("🌐 Первоисточник", source_url)])
    rows.append(c.back_row())
    share_row = [c.url_btn("🌐 Открыть / поделиться", f"{c.PUBLIC_WEB_URL}/m/{int(mid)}")]
    if (tma := c.webapp_btn("📱 Приложение", f"/m/{int(mid)}")) is not None:
        share_row.append(tma)
    rows.append(share_row)
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)
