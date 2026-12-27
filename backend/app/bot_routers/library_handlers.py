"""Обработчики скачивания (Semaphore + L1/L2 кэш), оценок, жалоб и «моей группы»."""
from __future__ import annotations

import logging
import os
import tempfile
from urllib.parse import quote

import httpx
from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import FSInputFile

from . import common as c
from . import library_views as views
from .storage import bot_state_delete, bot_state_get, bot_state_put

_TG_FILE_ID_TTL_SECONDS = 30 * 86_400


def _file_key(file_item: dict) -> str:
    url = str(file_item.get("url") or "")
    return url.split("/materials/download/", 1)[1] if "/materials/download/" in url else ""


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
    return f"/materials/files/{fid}/download" if fid else ""


def _public_download_link(key: str, mid: int, api_path: str = "") -> str:
    if api_path and api_path.startswith("/materials/files/"):
        return f"{c.PUBLIC_WEB_URL}/api{api_path}"
    if key:
        return f"{c.PUBLIC_WEB_URL}/api/materials/download/{quote(key, safe='/')}"
    return f"{c.PUBLIC_WEB_URL}/m/{int(mid)}"


def _download_http_error_text(status_code: int, link: str) -> str:
    code = int(status_code)
    if code == 429:
        return "⏳ Слишком много скачиваний. Попробуйте через минуту."
    if code == 451:
        return "🚫 Материал заблокирован по требованию правообладателя (451)."
    if code >= 500:
        return f"❌ Сервер временно недоступен ({code}). Попробуйте позже."
    return f"❌ Файл недоступен (HTTP {code}). Откройте на сайте: {c.esc(link)}"


async def _get_cached_tg_file_id(file_item: dict) -> str | None:
    if (l2 := str(file_item.get("telegram_file_id") or "").strip()):
        return l2
    fid = int(file_item.get("id") or 0)
    if fid <= 0:
        return None
    found, val = await bot_state_get(f"bot:tg_file_id:{fid}")
    return val.strip() if found and isinstance(val, str) and val.strip() else None


async def _save_tg_file_id(file_id: int, tg_file_id: str | None, user_id: int) -> None:
    if file_id <= 0:
        return
    key = f"bot:tg_file_id:{int(file_id)}"
    try:
        if tg_file_id:
            await bot_state_put(key, tg_file_id, ttl_seconds=_TG_FILE_ID_TTL_SECONDS)
        else:
            await bot_state_delete(key)
    except Exception as exc:  # noqa: BLE001
        logging.debug("L1 кэш telegram_file_id(%s): %s", file_id, exc)
    try:
        await c.api_patch(
            f"/internal/bot/files/{int(file_id)}/telegram-file-id",
            json={"telegram_file_id": tg_file_id}, headers=c.internal_bot_headers(user_id),
        )
    except Exception as exc:  # noqa: BLE001
        logging.debug("L2 кэш telegram_file_id(%s): %s", file_id, exc)


async def _stream_to_temp(request_path: str, user_id: int, tmp_path: str) -> tuple[int, int]:
    from ..http_clients import use_async_http_client

    total_written, status_code = 0, 0
    async with use_async_http_client(
        "bot_backend", client_cls=httpx.AsyncClient, trust_env=False, timeout=c.DOWNLOAD_TIMEOUT,
    ) as (client, is_pooled):
        req_kwargs = {"timeout": c.DOWNLOAD_TIMEOUT} if is_pooled else {}
        headers, cookies = c.tg_headers(user_id), (c.user_cookie(user_id) if user_id else None)
        if hasattr(client, "stream"):
            async with client.stream("GET", c.build_api_url(request_path), headers=headers, cookies=cookies, **req_kwargs) as resp:
                status_code = resp.status_code
                if status_code == 200:
                    with open(tmp_path, "wb") as out:
                        async for chunk in resp.aiter_bytes(65_536):
                            if not chunk:
                                continue
                            total_written += len(chunk)
                            if total_written > c.MAX_DOWNLOAD_BYTES:
                                break
                            out.write(chunk)
        else:
            resp = await client.get(c.build_api_url(request_path), headers=headers, cookies=cookies, **req_kwargs)
            status_code = resp.status_code
            if status_code == 200 and (total_written := len(resp.content)) <= c.MAX_DOWNLOAD_BYTES:
                with open(tmp_path, "wb") as out:
                    out.write(resp.content)
    return status_code, total_written


async def send_material_file(callback: types.CallbackQuery, mid: int, file_id: int, user_id: int) -> None:
    """Скачивает файл с backend под `DOWNLOAD_SEMAPHORE` с L1/L2 кэшем `telegram_file_id`."""
    if (message := getattr(callback, "message", None)) is None:
        await c.answer_callback(callback)
        return
    if not (material := await views._material(mid, user_id)):
        await c.answer_callback(callback, "Материал не найден", alert=True)
        return
    files = list(material.get("files") or [])
    file_item = next((f for f in files if int(f.get("id") or 0) == int(file_id)), files[0] if files else None)
    if file_item is None:
        await c.answer_callback(callback, "У материала нет файлов", alert=True)
        return
    if str(file_item.get("sanitization_status") or "clean").lower() == "legacy":
        await c.answer_callback(callback, "🔒 Файл на проверке безопасности и временно недоступен для скачивания.", alert=True)
        return

    key, api_path = _file_key(file_item), _file_api_path(file_item)
    filename = c.clean_text(views._file_display_name(file_item, f"material-{int(mid)}.bin"))
    size, fid = int(file_item.get("size") or 0), int(file_item.get("id") or 0)
    title = c.clip_field(c.sanitize_display_text(material.get("title")) or c.clean_text(material.get("title")), 120)
    link = _public_download_link(key, mid, api_path=api_path)

    if not api_path or size > c.MAX_DOWNLOAD_BYTES:
        await c.answer_callback(callback)
        tma = c.webapp_btn("📱 Открыть в приложении", f"/m/{int(mid)}")
        main_btn = c.url_btn("🌐 Скачать на сайте" if api_path else "🌐 Открыть материал", link if api_path else f"{c.PUBLIC_WEB_URL}/m/{int(mid)}")
        body = (
            f"📦 Файл «{c.esc(c.clip_field(filename, 80))}» больше 45 МБ ({c.fmt_size(size)}) — Telegram не примет его в чат.\n"
            f"🔗 Скачать: {c.esc(link)}\n🌐 Страница материала: {c.esc(c.PUBLIC_WEB_URL)}/m/{int(mid)}"
            if api_path else
            f"📦 Файл «{c.esc(c.clip_field(filename, 80))}» сейчас недоступен для скачивания в чат.\n🌐 Страница материала: {c.esc(c.PUBLIC_WEB_URL)}/m/{int(mid)}"
        )
        await message.answer(body, parse_mode="HTML", reply_markup=c.kb([[main_btn, *([tma] if tma else [])]]), disable_web_page_preview=True)
        return

    bot = getattr(callback, "bot", None) or getattr(message, "bot", None)
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    caption = c.clip(f"📄 <b>{c.esc(title)}</b>", 900)

    if (cached_tg_fid := await _get_cached_tg_file_id(file_item)) and bot is not None and chat_id:
        await c.answer_callback(callback, "Отправляю файл…")
        try:
            await bot.send_document(chat_id=chat_id, document=cached_tg_fid, caption=caption, parse_mode="HTML")
            return
        except TelegramBadRequest as exc:
            logging.info("Кэш telegram_file_id для файла #%s протух (%s) — перезаливаем", fid, exc)
            await _save_tg_file_id(fid, None, user_id)
    else:
        await c.answer_callback(callback, "Скачиваю файл…")

    if bot is not None and chat_id:
        try:
            await bot.send_chat_action(chat_id=chat_id, action="upload_document")
        except Exception:  # noqa: BLE001
            pass

    tmp_path: str | None = None
    try:
        request_path = f"/materials/download/{quote(key, safe='/')}" if key else api_path
        fd, tmp_path = tempfile.mkstemp(prefix="mai_dl_", suffix=".bin")
        os.close(fd)
        async with c.DOWNLOAD_SEMAPHORE:
            status_code, total_written = await _stream_to_temp(request_path, user_id, tmp_path)
            if status_code != 200:
                await message.answer(_download_http_error_text(status_code, link), parse_mode="HTML", disable_web_page_preview=True)
                return
            if total_written > c.MAX_DOWNLOAD_BYTES:
                await message.answer(f"📦 Файл оказался больше 45 МБ — скачайте по ссылке: {c.esc(link)}", parse_mode="HTML", disable_web_page_preview=True)
                return
            if bot is None:
                raise RuntimeError("bot is None")
            sent_msg = await bot.send_document(chat_id=chat_id, document=FSInputFile(tmp_path, filename=filename), caption=caption, parse_mode="HTML")
        if (new_tg_fid := getattr(getattr(sent_msg, "document", None), "file_id", None)) and fid > 0:
            await _save_tg_file_id(fid, str(new_tg_fid), user_id)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Скачивание/отправка файла материала #%s не удалась: %s", mid, exc)
        await message.answer(f"❌ Не удалось отправить файл в чат. Скачайте на сайте: {c.esc(link)}", parse_mode="HTML", disable_web_page_preview=True)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


async def vote_material(callback: types.CallbackQuery, mid: int, val: int, user_id: int) -> None:
    if val not in (-1, 1):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    if not (material := await views._material(mid, user_id)):
        await c.answer_callback(callback, "Материал не найден", alert=True)
        return
    next_value = 0 if int(material.get("user_vote") or 0) == val else val
    try:
        resp = await c.api_post(f"/materials/{int(mid)}/vote", user_id=user_id, json={"value": next_value})
    except Exception as exc:  # noqa: BLE001
        logging.warning("Оценка материала #%s недоступна: %s", mid, exc)
        await c.answer_callback(callback, "Сервис оценок недоступен", alert=True)
        return
    if resp.status_code >= 400:
        msg = "Слишком много оценок, попробуйте позже" if resp.status_code == 429 else c.http_error_text(resp)[:190]
        await c.answer_callback(callback, msg, alert=True)
        return
    await c.answer_callback(callback, "👍 Оценка сохранена" if next_value == 1 else ("👎 Оценка сохранена" if next_value == -1 else "Оценка снята"))
    text, keyboard = await views.render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


async def toggle_material_favorite(callback: types.CallbackQuery, mid: int, user_id: int) -> None:
    favorite = views._is_favorite(await views._profile(user_id), mid)
    try:
        if favorite:
            resp, done = await c.api_delete(f"/me/favorites/material/{int(mid)}", user_id=user_id), "💔 Убрано из избранного"
        else:
            resp, done = await c.api_post("/me/favorites", user_id=user_id, json={"entity_type": "material", "entity_id": int(mid)}), "⭐ Добавлено в избранное"
    except Exception as exc:  # noqa: BLE001
        logging.warning("Избранное недоступно: %s", exc)
        await c.answer_callback(callback, "Сервис избранного недоступен", alert=True)
        return
    if resp.status_code >= 400:
        await c.answer_callback(callback, c.http_error_text(resp)[:190], alert=True)
        return
    await c.answer_callback(callback, done)
    text, keyboard = await views.render_material_card(mid, user_id)
    await c.safe_edit(callback, text, keyboard)


async def submit_material_report(callback: types.CallbackQuery, mid: int, code: str, user_id: int) -> None:
    if not (category := c.REPORT_CATEGORY_BY_CODE.get(code)):
        await c.answer_callback(callback, "Неизвестная причина", alert=True)
        return
    payload = {"kind": "material_report", "category": category, "material_id": int(mid), "description": "Жалоба из Telegram-бота", "page_url": f"{c.PUBLIC_WEB_URL}/m/{int(mid)}"}
    try:
        resp = await c.api_post("/reports", user_id=user_id, json=payload)
    except Exception as exc:  # noqa: BLE001
        logging.warning("Жалоба не отправлена: %s", exc)
        await c.answer_callback(callback, "Сервис жалоб недоступен", alert=True)
        return
    if resp.status_code in (200, 201):
        try:
            result = resp.json() or {}
        except Exception:  # noqa: BLE001
            result = {}
        await c.answer_callback(callback, "Жалоба отправлена")
        if (message := getattr(callback, "message", None)) is not None:
            note = c.clip_field(result.get("message") or "Жалоба принята и уходит на автопроверку.", 300)
            await message.answer(f"🚩 {c.esc(note)}", parse_mode="HTML")
        return
    await c.answer_callback(callback, "Вы уже жаловались на этот материал" if resp.status_code == 409 else c.http_error_text(resp)[:190], alert=True)


async def handle_my_group_materials(callback: types.CallbackQuery, state: FSMContext, user_id: int, render_lib=None) -> None:
    group = ((await views._profile(user_id)) or {}).get("group") or {}
    inst_id, course = int(group.get("institute_id") or 0), views._norm_course(group.get("course"))
    if not group or not inst_id:
        await c.answer_callback(callback, "Сначала выберите группу в Кабинете", alert=True)
        await c.safe_edit(callback, "🎓 <b>Материалы моей группы</b>\n\nГруппа ещё не выбрана — укажите её в Личном кабинете.", c.kb([[c.btn("🎓 Выбрать группу", "cb:grp")], c.back_row(), c.menu_row()]))
        return
    await state.update_data(lb_q="", lb_current_cb=views.list_cb(1, inst_id, course, 0, "a", "c"))
    await c.answer_callback(callback)
    text, keyboard = await (render_lib or views.render_library)(1, inst_id, 0, "a", user_id, "", course=course, sort_code="c")
    await c.safe_edit(callback, text, keyboard)


def _unpack_tail(parts: list[str], idx: int) -> tuple[int, int, int, str, str]:
    if len(parts) - idx >= 5:
        return int(parts[idx]), views._norm_course(parts[idx + 1]), int(parts[idx + 2]), parts[idx + 3] or "a", views._norm_sort(parts[idx + 4])
    return int(parts[idx]), 0, int(parts[idx + 1]), parts[idx + 2] if len(parts) > idx + 2 else "a", "c"


def _parse_sel_action(action: str, parts: list[str]) -> tuple[int, int, int, str, str]:
    if action == "si":
        return (int(parts[2]), views._norm_course(parts[3]), int(parts[4]), parts[5], views._norm_sort(parts[6])) if len(parts) >= 7 else (int(parts[2]), 0, int(parts[3]), parts[4] if len(parts) > 4 else "a", "c")
    if action == "ss":
        return (int(parts[3]), views._norm_course(parts[4]), int(parts[2]), parts[5], views._norm_sort(parts[6])) if len(parts) >= 7 else (int(parts[3]), 0, int(parts[2]), parts[4] if len(parts) > 4 else "a", "c")
    if action == "st":
        return (int(parts[3]), views._norm_course(parts[4]), int(parts[5]), parts[2], views._norm_sort(parts[6])) if len(parts) >= 7 else (int(parts[3]), 0, int(parts[4]), parts[2], "c")
    if action == "sc":
        return int(parts[3]), views._norm_course(parts[2]), int(parts[4]), parts[5], views._norm_sort(parts[6])
    return int(parts[3]), views._norm_course(parts[4]), int(parts[5]), parts[6], views._norm_sort(parts[2])


async def handle_lb_data(callback: types.CallbackQuery, state: FSMContext, data: str, *, waiting_state, render_lib=None) -> None:
    parts = data.split(":")
    action, user_id, render_fn = (parts[1] if len(parts) > 1 else ""), c.user_id_from_callback(callback), (render_lib or views.render_library)
    if action == "x":
        await state.clear()
        await state.update_data(lb_current_cb=views.list_cb(1, 0, 0, 0, "a", "c"))
        await c.answer_callback(callback, "Фильтры сброшены")
        text, keyboard = await render_fn(1, 0, 0, "a", user_id, "", course=0, sort_code="c")
        await c.safe_edit(callback, text, keyboard)
        return
    if action == "my":
        await handle_my_group_materials(callback, state, user_id, render_lib=render_fn)
        return
    try:
        query = c.clean_text((await state.get_data()).get("lb_q")).strip()
        if action == "p":
            page, inst_id, course, subj_id, tcode, sort_code = views.parse_list_parts(parts)
        elif action in ("si", "ss", "st", "sc", "so"):
            page, (inst_id, course, subj_id, tcode, sort_code) = 1, _parse_sel_action(action, parts)
        elif action in ("fi", "fs", "fc", "ft", "fo"):
            await c.answer_callback(callback)
            inst_id, course, subj_id, tcode, sort_code = _unpack_tail(parts, 3 if action in ("fi", "fs") else 2)
            fn_map = {"fi": lambda: views.render_filter_institutes(int(parts[2]), inst_id, course, subj_id, tcode, sort_code), "fs": lambda: views.render_filter_subjects(int(parts[2]), inst_id, course, subj_id, tcode, sort_code), "fc": lambda: views.render_filter_courses(inst_id, course, subj_id, tcode, sort_code), "ft": lambda: views.render_filter_types(inst_id, course, subj_id, tcode, sort_code), "fo": lambda: views.render_filter_sorts(inst_id, course, subj_id, tcode, sort_code)}
            text, keyboard = await fn_map[action]()
            await c.safe_edit(callback, text, keyboard)
            return
        elif action == "q":
            inst_id, course, subj_id, tcode, sort_code = _unpack_tail(parts, 2)
            await state.set_state(waiting_state)
            await state.update_data(lb_inst=inst_id, lb_course=course, lb_subj=subj_id, lb_t=tcode, lb_sort=sort_code)
            await c.answer_callback(callback, "Введите запрос")
            if callback.message is not None:
                await c.send_html(callback.message, "🔍 Введите текст для поиска по библиотеке (например, «физика»).", c.cancel_keyboard())
            return
        else:
            await c.answer_callback(callback)
            return
        await state.update_data(lb_current_cb=views.list_cb(page, inst_id, course, subj_id, tcode, sort_code))
        await c.answer_callback(callback)
        text, keyboard = await render_fn(page, inst_id, subj_id, tcode, user_id, query, course=course, sort_code=sort_code)
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректная кнопка", alert=True)
        return
    await c.safe_edit(callback, text, keyboard)
