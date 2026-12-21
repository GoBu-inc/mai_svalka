"""📚 Библиотека материалов, карточка материала, скачивание в чат, жалобы.

Фильтры: институт, предмет (строго `with_materials=true` — ~76 предметов),
тип материала и текстовый поиск. Карточка открывается из Библиотеки, Дерева,
Поиска и ИИ-ответа (все ведут на префикс `mt:`).
"""
from __future__ import annotations

import logging
import time
from typing import Any
import os
import tempfile
from urllib.parse import quote

import httpx
from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import FSInputFile

from ..services.search_guard import guard_bot_query
from . import common as c

router = Router(name="library")
PAGE_SIZE = 5
FILTER_PAGE_SIZE = 10
CACHE_TTL_SECONDS = 120.0


class LibraryStates(StatesGroup):
    """Ожидание текстового запроса для фильтра Библиотеки."""

    waiting_query = State()


# --- Кэш справочников на процесс (институты/предметы) ----------------------
_CACHE: dict[str, tuple[float, Any]] = {}


def _cache_get(key: str) -> Any | None:
    cached = _CACHE.get(key)
    if cached and (time.monotonic() - cached[0]) < CACHE_TTL_SECONDS:
        return cached[1]
    return None


def _cache_put(key: str, value: Any) -> Any:
    _CACHE[key] = (time.monotonic(), value)
    return value


async def _institutes() -> list[dict]:
    cached = _cache_get("institutes")
    if cached is not None:
        return list(cached)
    try:
        response = await c.api_get("/structure/institutes")
        if response.status_code == 200:
            return _cache_put("institutes", list(response.json() or []))
    except Exception as exc:  # noqa: BLE001
        logging.warning("Библиотека: институты недоступны: %s", exc)
    return []


async def _subjects() -> list[dict]:
    """Только предметы с approved-материалами (`with_materials=true`)."""
    cached = _cache_get("subjects")
    if cached is not None:
        return list(cached)
    try:
        response = await c.api_get(
            "/directory/subjects",
            params={"with_materials": "true", "limit": 500},
        )
        if response.status_code == 200:
            return _cache_put("subjects", list(response.json() or []))
    except Exception as exc:  # noqa: BLE001
        logging.warning("Библиотека: предметы недоступны: %s", exc)
    return []


def _institute_label(inst_id: int, institutes: list[dict]) -> str:
    if not inst_id:
        return "Все"
    inst = next((i for i in institutes if int(i.get("id") or 0) == int(inst_id)), None)
    if inst is None:
        return f"#{inst_id}"
    short = inst.get("short_name") or inst.get("name") or ""
    return f"№{inst.get('number')} {short}".strip()


def _subject_label(subj_id: int, subjects: list[dict]) -> str:
    if not subj_id:
        return "Все"
    subject = next((s for s in subjects if int(s.get("id") or 0) == int(subj_id)), None)
    if subject is None:
        return f"#{subj_id}"
    return c.clip_field(subject.get("canonical_name"), 40)


def _list_cb(page: int, inst_id: int, subj_id: int, tcode: str) -> str:
    return f"lb:p:{int(page)}:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}"


# --- Экран Библиотеки -------------------------------------------------------
async def render_library(
    page: int,
    inst_id: int,
    subj_id: int,
    tcode: str,
    user_id: int | None,
    query: str = "",
) -> tuple[str, object]:
    institutes, subjects = await _institutes(), await _subjects()
    params: dict[str, Any] = {"page": max(1, int(page)), "page_size": PAGE_SIZE}
    normalized_type = c.type_from_code(tcode)
    if normalized_type:
        params["type"] = normalized_type
    if inst_id:
        params["institute_id"] = int(inst_id)
    if subj_id:
        params["subject_id"] = int(subj_id)
    if query:
        params["q"] = query[:200]
    try:
        response = await c.api_get("/materials", user_id=user_id, params=params)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Библиотека: список недоступен: %s", exc)
        response = None
    rows: list[list] = []
    if response is None or response.status_code != 200:
        text = "📚 <b>Библиотека</b>\n\nСписок материалов временно недоступен — попробуйте позже."
        rows.append([c.btn("🔄 Обновить", _list_cb(1, inst_id, subj_id, tcode))])
        rows.append(c.menu_row())
        return text, c.kb(rows)
    payload = response.json() or {}
    items = list(payload.get("items") or [])
    total = int(payload.get("total") or 0)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    type_text = c.type_name(normalized_type) if normalized_type else "Все"
    filters_line = (
        f"🏫 {c.esc(_institute_label(inst_id, institutes))} · "
        f"📚 {c.esc(_subject_label(subj_id, subjects))} · 🏷 {c.esc(type_text)}"
        + (f" · 🔍 {c.esc(query[:60])}" if query else "")
    )
    lines = [
        "📚 <b>Библиотека материалов</b>",
        f"Фильтры: {filters_line}",
        f"Найдено: <b>{total}</b> · стр. {page}/{pages}",
    ]
    if not items:
        lines.append("\nНичего не найдено — попробуйте изменить фильтры или запрос.")
    for index, item in enumerate(items, start=1):
        mid = int(item.get("id") or 0)
        title = c.clip_field(item.get("title"), 110)
        meta: list[str] = []
        if item.get("discipline"):
            meta.append(c.esc(c.clip_field(item.get("discipline"), 40)))
        if item.get("type"):
            meta.append(c.esc(c.type_name(item.get("type"))))
        if item.get("teacher"):
            meta.append("👤 " + c.esc(c.clip_field(item.get("teacher"), 30)))
        lines.append("")
        lines.append(f"{index}. 📄 <b>{c.esc(title)}</b>")
        if meta:
            lines.append(" · ".join(meta))
        rows.append([c.btn(f"{index}. 📄 {title[:28]}", f"mt:{mid}")])
    rows.append(
        [
            c.btn("🏫 Институт", f"lb:fi:1:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}"),
            c.btn("📚 Предмет", f"lb:fs:1:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}"),
        ]
    )
    rows.append(
        [
            c.btn("🏷 Тип", f"lb:ft:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}"),
            c.btn("🔍 Поиск", f"lb:q:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}"),
            c.btn("♻️ Сброс", "lb:x"),
        ]
    )
    rows.append(c.pager_custom(lambda p: _list_cb(p, inst_id, subj_id, tcode), page, pages))
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Экраны фильтров --------------------------------------------------------
async def render_filter_institutes(
    page: int, inst_id: int, subj_id: int, tcode: str
) -> tuple[str, object]:
    institutes = await _institutes()
    pages = max(1, (len(institutes) + FILTER_PAGE_SIZE - 1) // FILTER_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * FILTER_PAGE_SIZE
    rows: list[list] = []
    for inst in institutes[start : start + FILTER_PAGE_SIZE]:
        mark = "✅ " if int(inst.get("id") or 0) == int(inst_id) else ""
        label = f"{mark}№{inst.get('number')} {c.clip_field(inst.get('short_name') or inst.get('name'), 30)}"
        rows.append(
            [c.btn(label, f"lb:si:{int(inst['id'])}:{int(subj_id)}:{tcode or 'a'}")]
        )
    rows.append([c.btn("🌐 Все институты", f"lb:si:0:{int(subj_id)}:{tcode or 'a'}")])
    if pages > 1:
        rows.append(
            c.pager_custom(
                lambda p: f"lb:fi:{p}:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}",
                page,
                pages,
            )
        )
    rows.append([c.btn("⬅️ К списку", _list_cb(1, inst_id, subj_id, tcode))])
    rows.append(c.menu_row())
    return (
        f"🏫 <b>Фильтр по институту</b>\n<i>Страница {page}/{pages}</i>",
        c.kb(rows),
    )


async def render_filter_subjects(
    page: int, inst_id: int, subj_id: int, tcode: str
) -> tuple[str, object]:
    subjects = await _subjects()
    pages = max(1, (len(subjects) + FILTER_PAGE_SIZE - 1) // FILTER_PAGE_SIZE)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * FILTER_PAGE_SIZE
    rows: list[list] = []
    for subject in subjects[start : start + FILTER_PAGE_SIZE]:
        mark = "✅ " if int(subject.get("id") or 0) == int(subj_id) else ""
        name = c.clip_field(subject.get("canonical_name"), 38)
        rows.append(
            [c.btn(f"{mark}{name}", f"lb:ss:{int(subject['id'])}:{int(inst_id)}:{tcode or 'a'}")]
        )
    rows.append([c.btn("🌐 Все предметы", f"lb:ss:0:{int(inst_id)}:{tcode or 'a'}")])
    if pages > 1:
        rows.append(
            c.pager_custom(
                lambda p: f"lb:fs:{p}:{int(inst_id)}:{int(subj_id)}:{tcode or 'a'}",
                page,
                pages,
            )
        )
    rows.append([c.btn("⬅️ К списку", _list_cb(1, inst_id, subj_id, tcode))])
    rows.append(c.menu_row())
    return (
        f"📚 <b>Фильтр по предмету</b> (только предметы с материалами, всего {len(subjects)})\n"
        f"<i>Страница {page}/{pages}</i>",
        c.kb(rows),
    )


async def render_filter_types(inst_id: int, subj_id: int, tcode: str) -> tuple[str, object]:
    rows: list[list] = []
    for code in ("a", "l", "b", "t", "e", "r", "h", "c", "o"):
        mark = "✅ " if (tcode or "a") == code else ""
        name = c.type_name(c.type_from_code(code)) if code != "a" else "🌐 Все типы"
        rows.append([c.btn(f"{mark}{name}", f"lb:st:{code}:{int(inst_id)}:{int(subj_id)}")])
    rows.append([c.btn("⬅️ К списку", _list_cb(1, inst_id, subj_id, tcode))])
    rows.append(c.menu_row())
    return "🏷 <b>Фильтр по типу материала</b>", c.kb(rows)


# --- Карточка материала -----------------------------------------------------
async def _profile(user_id: int | None) -> dict | None:
    try:
        response = await c.api_get("/me/profile", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Библиотека: профиль недоступен: %s", exc)
    return None


async def _material(mid: int, user_id: int | None = None) -> dict | None:
    try:
        response = await c.api_get(f"/materials/{int(mid)}", user_id=user_id)
        if response.status_code == 200:
            return response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logging.info("Библиотека: материал #%s недоступен: %s", mid, exc)
    return None


def _is_favorite(profile: dict | None, mid: int) -> bool:
    for ref in (profile or {}).get("favorites") or []:
        if ref.get("entity_type") == "material" and int(ref.get("entity_id") or 0) == int(mid):
            return True
    return False


def _file_key(file_item: dict) -> str:
    url = str(file_item.get("url") or "")
    if "/materials/download/" in url:
        return url.split("/materials/download/", 1)[1]
    return ""


def _file_display_name(file_item: dict, fallback: str = "file") -> str:
    return str(file_item.get("download_filename") or file_item.get("filename") or fallback)


def _file_api_path(file_item: dict) -> str:
    url = str(file_item.get("url") or "").strip()
    if url.startswith("/api/materials/"):
        return url[len("/api"):]
    if url.startswith("/materials/"):
        return url
    key = _file_key(file_item)
    if key:
        return f"/materials/download/{quote(key, safe='/')}"
    fid = int(file_item.get("id") or 0)
    if fid:
        return f"/materials/files/{fid}/download"
    return ""


def report_keyboard(mid: int) -> object:
    rows = [
        [c.btn(label, f"mt:rp:{int(mid)}:{code}")]
        for code, label in c.REPORT_REASONS
    ]
    rows.append([c.btn("⬅️ К материалу", f"mt:{int(mid)}")])
    return c.kb(rows)


async def render_material_card(mid: int, user_id: int | None) -> tuple[str, object]:
    material = await _material(mid, user_id)
    if not material:
        return (
            f"📄 <b>Материал #{int(mid)}</b>\n\nМатериал не найден или скрыт модерацией.",
            c.kb([[c.btn("🔄 Обновить", f"mt:{int(mid)}")], c.menu_row()]),
        )
    profile = await _profile(user_id)
    favorite = _is_favorite(profile, mid)
    files = list(material.get("files") or [])
    title = c.clip_field(material.get("title"), 200)
    lines = [
        f"📄 <b>{c.esc(title)}</b>",
        f"📚 Предмет: {c.esc(c.clip_field(material.get('discipline') or '—', 100))}",
        f"🏫 Институт: {c.esc(c.clip_field(material.get('institute') or '—', 100))}",
        f"🏷 Тип: {c.esc(c.type_name(material.get('type')))}",
        f"👤 Преподаватель: {c.esc(c.clip_field(material.get('teacher') or '—', 100))}",
    ]
    extra = []
    if material.get("course"):
        extra.append(f"{int(material['course'])} курс")
    score = int(material.get("score") or 0)
    user_vote = int(material.get("user_vote") or 0)
    if score != 0:
        extra.append(f"⭐ Рейтинг: {score}")
    extra.append(f"📥 {int(material.get('downloads') or 0)}")
    lines.append(" · ".join(extra))
    description = c.clip_field(material.get("description"), 500)
    desc_low = description.lower()
    if (
        not description
        or desc_low.startswith(("открытый студенческий архив", "автоматически собрано"))
    ):
        raw_vs = str(material.get("vision_summary") or "").strip()
        if raw_vs and not raw_vs.lower().startswith("[vision:"):
            description = c.clip_field(raw_vs, 500)
    if description:
        lines.append("")
        lines.append(f"📝 {c.esc(description)}")
    lines.append("")
    if files:
        lines.append(f"📦 Файлы ({len(files)}):")
        for number, file_item in enumerate(files[:5], start=1):
            name = c.clip_field(_file_display_name(file_item, "file"), 90)
            lines.append(f"{number}. {c.esc(name)} — {c.fmt_size(file_item.get('size'))}")
        if len(files) > 5:
            lines.append(f"…и ещё {len(files) - 5} файл(ов) на сайте.")
    else:
        lines.append("📦 Файлы: нет доступных файлов.")
    rows: list[list] = []
    for file_item in files[:5]:
        fid = int(file_item.get("id") or 0)
        name = c.clip_field(_file_display_name(file_item, "файл"), 28)
        rows.append([c.btn(f"📥 Скачать: {name}", f"mt:d:{int(mid)}:{fid}")])
    if len(files) > 5:
        first_id = int(files[0].get("id") or 0)
        rows.append([c.btn("📥 Скачать первый файл", f"mt:d:{int(mid)}:{first_id}")])
    up_label = "✅ 👍" if user_vote == 1 else "👍"
    down_label = "✅ 👎" if user_vote == -1 else "👎"
    rows.append([c.btn(up_label, f"mt:v:{int(mid)}:1"), c.btn(down_label, f"mt:v:{int(mid)}:-1")])
    fav_label = "💔 Убрать из избранного" if favorite else "⭐ В избранное"
    rows.append([c.btn(fav_label, f"mt:f:{int(mid)}"), c.btn("🚩 Пожаловаться", f"mt:r:{int(mid)}")])
    rows.append([c.btn("⬅️ Назад к списку", "lb:p:1:0:0:a")])
    share_row = [c.url_btn("🌐 Открыть / поделиться", f"{c.PUBLIC_WEB_URL}/m/{int(mid)}")]
    tma = c.webapp_btn("📱 Приложение", f"/m/{int(mid)}")
    if tma is not None:
        share_row.append(tma)
    rows.append(share_row)
    rows.append(c.menu_row())
    return "\n".join(lines), c.kb(rows)


# --- Скачивание файла прямо в чат ------------------------------------------
def _public_download_link(key: str, mid: int, api_path: str = "") -> str:
    if api_path and api_path.startswith("/materials/files/"):
        return f"{c.PUBLIC_WEB_URL}/api{api_path}"
    if key:
        return f"{c.PUBLIC_WEB_URL}/api/materials/download/{quote(key, safe='/')}"
    return f"{c.PUBLIC_WEB_URL}/m/{int(mid)}"


async def send_material_file(
    callback: types.CallbackQuery, mid: int, file_id: int, user_id: int
) -> None:
    """Скачивает файл с backend и отправляет в Telegram (≤ 45 МБ) или даёт ссылку."""
    message = getattr(callback, "message", None)
    if message is None:
        await c.answer_callback(callback)
        return
    material = await _material(mid, user_id)
    if not material:
        await c.answer_callback(callback, "Материал не найден", alert=True)
        return
    files = list(material.get("files") or [])
    file_item = next(
        (f for f in files if int(f.get("id") or 0) == int(file_id)),
        files[0] if files else None,
    )
    if file_item is None:
        await c.answer_callback(callback, "У материала нет файлов", alert=True)
        return
    key = _file_key(file_item)
    api_path = _file_api_path(file_item)
    filename = c.clean_text(_file_display_name(file_item, f"material-{int(mid)}.bin"))
    size = int(file_item.get("size") or 0)
    title = c.clip_field(material.get("title"), 120)
    link = _public_download_link(key, mid, api_path=api_path)
    if not api_path or size > c.MAX_DOWNLOAD_BYTES:
        await c.answer_callback(callback)
        tma_btn = c.webapp_btn("📱 Открыть в приложении", f"/m/{int(mid)}")
        reply_kb = c.kb([[tma_btn]]) if tma_btn is not None else None
        await message.answer(
            f"📦 Файл «{c.esc(c.clip_field(filename, 80))}» больше 45 МБ "
            f"({c.fmt_size(size)}) — Telegram не примет его в чат.\n"
            f"🔗 Скачать: {c.esc(link)}\n"
            f"🌐 Страница материала: {c.esc(c.PUBLIC_WEB_URL)}/m/{int(mid)}",
            parse_mode="HTML",
            reply_markup=reply_kb,
            disable_web_page_preview=True,
        )
        return
    await c.answer_callback(callback, "Скачиваю файл…")
    bot = getattr(callback, "bot", None) or getattr(message, "bot", None)
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    if bot is not None and chat_id:
        try:
            await bot.send_chat_action(chat_id=chat_id, action="upload_document")
        except Exception:  # noqa: BLE001 — статус не критичен
            pass

    # W4-04 (P2-28): потоковое скачивание чанками 64 КБ во временный файл (без OOM в RAM).
    tmp_path: str | None = None
    try:
        from ..http_clients import use_async_http_client

        request_path = f"/materials/download/{quote(key, safe='/')}" if key else api_path
        fd, tmp_path = tempfile.mkstemp(prefix="mai_dl_", suffix=".bin")
        os.close(fd)
        total_written = 0
        status_code = 0

        async with use_async_http_client(
            "bot_backend",
            client_cls=httpx.AsyncClient,
            trust_env=False,
            timeout=c.DOWNLOAD_TIMEOUT,
        ) as (client, is_pooled):
            req_kwargs = {"timeout": c.DOWNLOAD_TIMEOUT} if is_pooled else {}
            if hasattr(client, "stream"):
                async with client.stream(
                    "GET",
                    c.build_api_url(request_path),
                    headers=c.tg_headers(user_id),
                    cookies=c.user_cookie(user_id) if user_id else None,
                    **req_kwargs,
                ) as response:
                    status_code = response.status_code
                    if status_code == 200:
                        with open(tmp_path, "wb") as out:
                            async for chunk in response.aiter_bytes(65_536):
                                if not chunk:
                                    continue
                                total_written += len(chunk)
                                if total_written > c.MAX_DOWNLOAD_BYTES:
                                    break
                                out.write(chunk)
            else:
                response = await client.get(
                    c.build_api_url(request_path),
                    headers=c.tg_headers(user_id),
                    cookies=c.user_cookie(user_id) if user_id else None,
                    **req_kwargs,
                )
                status_code = response.status_code
                if status_code == 200:
                    data_bytes = response.content
                    total_written = len(data_bytes)
                    if total_written <= c.MAX_DOWNLOAD_BYTES:
                        with open(tmp_path, "wb") as out:
                            out.write(data_bytes)

        if status_code != 200:
            await message.answer(
                f"❌ Файл недоступен (HTTP {status_code}). Откройте на сайте: {c.esc(link)}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return
        if total_written > c.MAX_DOWNLOAD_BYTES:
            await message.answer(
                f"📦 Файл оказался больше 45 МБ — скачайте по ссылке: {c.esc(link)}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return
        caption = c.clip(f"📄 <b>{c.esc(title)}</b>", 900)
        if bot is None:
            raise RuntimeError("bot is None")
        await bot.send_document(
            chat_id=chat_id,
            document=FSInputFile(tmp_path, filename=filename),
            caption=caption,
            parse_mode="HTML",
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Скачивание/отправка файла материала #%s не удалась: %s", mid, exc)
        await message.answer(
            f"❌ Не удалось отправить файл в чат. Скачайте на сайте: {c.esc(link)}",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# --- Оценка, избранное и жалобы ---------------------------------------------
async def vote_material(
    callback: types.CallbackQuery, mid: int, val: int, user_id: int
) -> None:
    if val not in (-1, 1):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    material = await _material(mid, user_id)
    if not material:
        await c.answer_callback(callback, "Материал не найден", alert=True)
        return
    current_vote = int(material.get("user_vote") or 0)
    next_value = 0 if current_vote == val else val
    try:
        response = await c.api_post(
            f"/materials/{int(mid)}/vote",
            user_id=user_id,
            json={"value": next_value},
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("Оценка материала #%s недоступна: %s", mid, exc)
        await c.answer_callback(callback, "Сервис оценок недоступен", alert=True)
        return
    if response.status_code == 429:
        await c.answer_callback(
            callback, "Слишком много оценок, попробуйте позже", alert=True
        )
        return
    if response.status_code >= 400:
        await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
        return
    if next_value == 1:
        done = "👍 Оценка сохранена"
    elif next_value == -1:
        done = "👎 Оценка сохранена"
    else:
        done = "Оценка снята"
    await c.answer_callback(callback, done)
    text, keyboard = await render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


async def toggle_material_favorite(
    callback: types.CallbackQuery, mid: int, user_id: int
) -> None:
    profile = await _profile(user_id)
    favorite = _is_favorite(profile, mid)
    try:
        if favorite:
            response = await c.api_delete(f"/me/favorites/material/{int(mid)}", user_id=user_id)
            done = "💔 Убрано из избранного"
        else:
            response = await c.api_post(
                "/me/favorites",
                user_id=user_id,
                json={"entity_type": "material", "entity_id": int(mid)},
            )
            done = "⭐ Добавлено в избранное"
    except Exception as exc:  # noqa: BLE001
        logging.warning("Избранное недоступно: %s", exc)
        await c.answer_callback(callback, "Сервис избранного недоступен", alert=True)
        return
    if response.status_code >= 400:
        await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)
        return
    await c.answer_callback(callback, done)
    text, keyboard = await render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


async def submit_material_report(
    callback: types.CallbackQuery, mid: int, code: str, user_id: int
) -> None:
    category = c.REPORT_CATEGORY_BY_CODE.get(code)
    if not category:
        await c.answer_callback(callback, "Неизвестная причина", alert=True)
        return
    payload = {
        "kind": "material_report",
        "category": category,
        "material_id": int(mid),
        "description": "Жалоба из Telegram-бота",
        "page_url": f"{c.PUBLIC_WEB_URL}/m/{int(mid)}",
    }
    try:
        response = await c.api_post("/reports", user_id=user_id, json=payload)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Жалоба не отправлена: %s", exc)
        await c.answer_callback(callback, "Сервис жалоб недоступен", alert=True)
        return
    message = getattr(callback, "message", None)
    if response.status_code in (200, 201):
        result = {}
        try:
            result = response.json() or {}
        except Exception:  # noqa: BLE001
            result = {}
        await c.answer_callback(callback, "Жалоба отправлена")
        if message is not None:
            note = c.clip_field(result.get("message") or "Жалоба принята и уходит на автопроверку.", 300)
            await message.answer(f"🚩 {c.esc(note)}")
        return
    if response.status_code == 409:
        await c.answer_callback(callback, "Вы уже жаловались на этот материал", alert=True)
        return
    await c.answer_callback(callback, c.http_error_text(response)[:190], alert=True)


# --- Вход и навигация -------------------------------------------------------
async def open_library(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    text, keyboard = await render_library(
        1, 0, 0, "a", c.user_id_from_message(message), ""
    )
    await c.send_html(message, text, keyboard)


@router.message(Command("library"), StateFilter("*"))
async def cmd_library(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await open_library(message, state)


@router.message(StateFilter(LibraryStates.waiting_query), F.text, ~F.text.startswith("/"))
async def library_query_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    data = await state.get_data()
    inst_id = int(data.get("lb_inst") or 0)
    subj_id = int(data.get("lb_subj") or 0)
    tcode = str(data.get("lb_t") or "a")
    query = c.clean_text(message.text).strip()[:200]
    await state.clear()
    if len(query) < 2:
        await c.send_html(
            message,
            "Слишком короткий запрос — введите хотя бы 2 символа (например, «физика»).",
            c.kb(
                [
                    [c.btn("🔍 Повторить", f"lb:q:{inst_id}:{subj_id}:{tcode}")],
                    c.menu_row(),
                ]
            ),
        )
        return
    refusal = guard_bot_query(query)
    if refusal:
        await c.send_html(
            message,
            c.esc(refusal),
            c.kb(
                [
                    [c.btn("🔍 Повторить", f"lb:q:{inst_id}:{subj_id}:{tcode}")],
                    c.menu_row(),
                ]
            ),
        )
        return
    await state.update_data(lb_q=query)
    text, keyboard = await render_library(
        1, inst_id, subj_id, tcode, c.user_id_from_message(message), query
    )
    await c.send_html(message, text, keyboard)


@router.callback_query(F.data.startswith("lb:"))
async def library_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    if action == "x":
        await state.clear()
        await c.answer_callback(callback, "Фильтры сброшены")
        text, keyboard = await render_library(1, 0, 0, "a", user_id, "")
        await c.safe_edit(callback, text, keyboard)
        return
    try:
        state_data = await state.get_data()
        query = c.clean_text(state_data.get("lb_q")).strip()
        if action == "p":
            page = int(parts[2])
            inst_id = int(parts[3])
            subj_id = int(parts[4])
            tcode = parts[5] if len(parts) > 5 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_library(page, inst_id, subj_id, tcode, user_id, query)
        elif action == "fi":
            page = int(parts[2])
            inst_id = int(parts[3])
            subj_id = int(parts[4])
            tcode = parts[5] if len(parts) > 5 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_filter_institutes(page, inst_id, subj_id, tcode)
        elif action == "si":
            inst_id = int(parts[2])
            subj_id = int(parts[3])
            tcode = parts[4] if len(parts) > 4 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_library(1, inst_id, subj_id, tcode, user_id, query)
        elif action == "fs":
            page = int(parts[2])
            inst_id = int(parts[3])
            subj_id = int(parts[4])
            tcode = parts[5] if len(parts) > 5 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_filter_subjects(page, inst_id, subj_id, tcode)
        elif action == "ss":
            subj_id = int(parts[2])
            inst_id = int(parts[3])
            tcode = parts[4] if len(parts) > 4 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_library(1, inst_id, subj_id, tcode, user_id, query)
        elif action == "ft":
            inst_id = int(parts[2])
            subj_id = int(parts[3])
            tcode = parts[4] if len(parts) > 4 else "a"
            await c.answer_callback(callback)
            text, keyboard = await render_filter_types(inst_id, subj_id, tcode)
        elif action == "st":
            tcode = parts[2]
            inst_id = int(parts[3])
            subj_id = int(parts[4])
            await c.answer_callback(callback)
            text, keyboard = await render_library(1, inst_id, subj_id, tcode, user_id, query)
        elif action == "q":
            inst_id = int(parts[2])
            subj_id = int(parts[3])
            tcode = parts[4] if len(parts) > 4 else "a"
            await state.set_state(LibraryStates.waiting_query)
            await state.update_data(lb_inst=inst_id, lb_subj=subj_id, lb_t=tcode)
            await c.answer_callback(callback, "Введите запрос")
            if callback.message is not None:
                await c.send_html(
                    callback.message,
                    "🔍 Введите текст для поиска по библиотеке (например, «физика»).",
                    c.cancel_keyboard(),
                )
            return
        else:
            await c.answer_callback(callback)
            return
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)


@router.callback_query(F.data.startswith("mt:"))
async def material_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Карточка материала: `mt:<id>`, скачивание `mt:d:`, избранное `mt:f:`, жалоба."""
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    user_id = c.user_id_from_callback(callback)
    try:
        if action == "d":
            await send_material_file(callback, int(parts[2]), int(parts[3]), user_id)
            return
        if action == "v":
            await vote_material(callback, int(parts[2]), int(parts[3]), user_id)
            return
        if action == "f":
            await toggle_material_favorite(callback, int(parts[2]), user_id)
            return
        if action == "r":
            mid = int(parts[2])
            await c.answer_callback(callback)
            await c.safe_edit(
                callback,
                f"🚩 <b>Жалоба на материал #{mid}</b>\nВыберите причину — жалоба уйдёт на автопроверку:",
                report_keyboard(mid),
            )
            return
        if action == "rp":
            await submit_material_report(callback, int(parts[2]), parts[3], user_id)
            return
        mid = int(parts[1])
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.answer_callback(callback)
    text, keyboard = await render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


__all__ = [
    "LibraryStates",
    "PAGE_SIZE",
    "cmd_library",
    "library_callback",
    "library_query_text",
    "material_callback",
    "open_library",
    "render_filter_institutes",
    "render_filter_subjects",
    "render_filter_types",
    "render_library",
    "render_material_card",
    "report_keyboard",
    "router",
    "send_material_file",
    "submit_material_report",
    "toggle_material_favorite",
    "vote_material",
]

