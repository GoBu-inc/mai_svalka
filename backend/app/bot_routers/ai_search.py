"""🤖 ИИ-поиск по базе знаний: `/ai вопрос`, `ai:ask_pending` и интерактивный режим.

Перед запросом — цензура (`guard_bot_query`, 0 вызовов LLM на запрещённый
вопрос) и троттлинг `ChatThrottle`. Ответ `GET /search/ai` форматируется
безопасным HTML (кликабельные сноски `[k]` в соответствии с кнопками `[1] 📄 ...`,
фильтрация лишних/дублирующихся источников, plain-text fallback для чанков).
"""
from __future__ import annotations

import logging
import os
import re
from urllib.parse import urlparse

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from ..services.throttle import ChatThrottle
from . import common as c
from . import bot_core

router = Router(name="ai_search")

#: Не чаще N вопросов к платному ИИ в минуту на чат (поверх лимитов backend).
AI_RATE_PER_MINUTE = max(1, int(os.getenv("BOT_AI_RATE_PER_MINUTE") or 5))
ai_throttle = ChatThrottle(per_minute=AI_RATE_PER_MINUTE)

_PAGE_SPEC = r"(?:стр\.?|с\.|pp?\.|page)\s*\d+(?:\s*[-–—]\s*\d+)?"
_SINGLE_CITE_RE = re.compile(rf"(\d+)(\s*,\s*{_PAGE_SPEC})?", re.I)
_CITE_GROUP_RE = re.compile(
    rf"(?<!\\)\[\s*(\d+(?:\s*,\s*{_PAGE_SPEC})?(?:\s*[,;]\s*\d+(?:\s*,\s*{_PAGE_SPEC})?)*)\s*\](?!\s*\()",
    re.I,
)
_HTML_PROTECT_RE = re.compile(
    r"(<pre>[\s\S]*?</pre>|<code>[\s\S]*?</code>|<a\s[^>]*>[\s\S]*?</a>)",
    re.I,
)


class AiStates(StatesGroup):
    """Ожидание учебного вопроса для ИИ-поиска."""

    waiting_question = State()


def _prompt_text() -> str:
    return (
        "🤖 <b>ИИ-поиск по базе знаний МАИ</b>\n"
        "Напишите ваш учебный вопрос — отвечу по методичкам и конспектам МАИ.\n"
        "Например: «Как решать задачи на закон Ома?»"
    )


def _material_link(mid: int) -> str | None:
    username = bot_core.get_bot_username()
    if username:
        return f"https://t.me/{username}?start=m_{int(mid)}"
    base = (c.PUBLIC_WEB_URL or "").strip().rstrip("/")
    if base.startswith(("http://", "https://")):
        host = (urlparse(base).hostname or "").lower()
        if host and host not in ("localhost", "127.0.0.1", "0.0.0.0"):
            return f"{base}/m/{int(mid)}"
    return None


def _prepare_sources(
    answer_raw: str, payload: dict
) -> tuple[list[dict], dict[int, dict]]:
    """Дедуплицирует, фильтрует лишние источники и перенумеровывает сноски 1..N."""
    dedup_items: list[dict] = []
    by_mid: dict[int, dict] = {}
    alias_to_item: dict[int, dict] = {}

    for pos, raw_item in enumerate(payload.get("source_items") or [], start=1):
        try:
            mid = int(raw_item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if mid <= 0:
            continue
        try:
            orig_idx = int(raw_item.get("index") or pos)
        except (TypeError, ValueError):
            orig_idx = pos
        if mid in by_mid:
            alias_to_item[orig_idx] = by_mid[mid]
            continue
        raw_title = (
            c.sanitize_display_text(raw_item.get("title"))
            or str(raw_item.get("title") or f"Материал #{mid}")
        )
        entry = {"id": mid, "title": raw_title, "orig_idx": orig_idx}
        dedup_items.append(entry)
        by_mid[mid] = entry
        alias_to_item[orig_idx] = entry

    if not dedup_items:
        return [], {}

    cited_mids: list[int] = []
    for match in _CITE_GROUP_RE.finditer(answer_raw or ""):
        for item_m in _SINGLE_CITE_RE.finditer(match.group(1)):
            idx = int(item_m.group(1))
            target = alias_to_item.get(idx)
            if target is not None and target["id"] not in cited_mids:
                cited_mids.append(target["id"])

    if cited_mids:
        selected = [by_mid[mid] for mid in cited_mids[:6] if mid in by_mid]
    else:
        selected = dedup_items[:6]

    final_sources: list[dict] = []
    orig_to_final: dict[int, dict] = {}
    selected_by_mid: dict[int, dict] = {}
    for num, entry in enumerate(selected, start=1):
        numbered = {"num": num, "id": entry["id"], "title": entry["title"]}
        final_sources.append(numbered)
        selected_by_mid[entry["id"]] = numbered

    for orig_idx, entry in alias_to_item.items():
        mapped = selected_by_mid.get(entry["id"])
        if mapped is not None:
            orig_to_final[orig_idx] = mapped

    return final_sources, orig_to_final


def _linkify_citations_in_html(
    html_text: str, orig_to_final: dict[int, dict], *, has_source_items: bool
) -> str:
    """Перенумеровывает и делает кликабельными сноски `[k]` вне тегов кода/ссылок."""
    if not has_source_items:
        return html_text

    def _replace_group(match: re.Match[str]) -> str:
        rendered: list[str] = []
        for item_m in _SINGLE_CITE_RE.finditer(match.group(1)):
            orig_idx = int(item_m.group(1))
            page_part = item_m.group(2) or ""
            target = orig_to_final.get(orig_idx)
            if target is None:
                continue
            clean_page = re.sub(r"\s*,\s*", ", ", page_part).strip() if page_part else ""
            if clean_page and not clean_page.startswith(","):
                clean_page = ", " + clean_page
            label = f"[{target['num']}{clean_page}]"
            url = _material_link(target["id"])
            if url:
                rendered.append(f'<a href="{c.esc(url)}">{c.esc(label)}</a>')
            else:
                rendered.append(f"<b>{c.esc(label)}</b>")
        return " ".join(rendered)

    parts = _HTML_PROTECT_RE.split(html_text)
    for i in range(0, len(parts), 2):
        parts[i] = _CITE_GROUP_RE.sub(_replace_group, parts[i])
    return "".join(parts)


async def _edit_placeholder(message: types.Message, text: str, reply_markup=None) -> None:
    body = c.clip(text, c.MAX_MESSAGE_CHARS)
    try:
        await message.edit_text(
            body,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        msg_lower = str(exc).lower()
        if "message is not modified" in msg_lower:
            return
        if "can't parse entities" in msg_lower or "parse" in msg_lower:
            try:
                await message.edit_text(
                    c.clip(c.strip_html_tags(body), c.MAX_MESSAGE_CHARS),
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                return
            except Exception:  # noqa: BLE001
                pass
        await c.send_html(message, body, reply_markup)
    except Exception as exc:  # noqa: BLE001
        logging.info("ИИ-поиск: не удалось обновить сообщение: %s", exc)


def _sources_keyboard(
    final_sources: list[dict],
    payload: dict,
    *,
    teacher_id: int | None = None,
) -> object:
    rows: list[list] = []
    for src in final_sources[:6]:
        mid = int(src["id"])
        num = int(src["num"])
        title = c.clip_field(src["title"], 28)
        rows.append([c.btn(f"[{num}] 📄 {title}", f"mt:{mid}")])

    seen_tids: set[int] = set()
    for teacher in (payload.get("teachers") or [])[:3]:
        try:
            tid = int(teacher.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if tid <= 0 or tid in seen_tids:
            continue
        seen_tids.add(tid)
        name = c.clip_field(teacher.get("full_name") or f"Преподаватель #{tid}", 30)
        rows.append([c.btn(f"👨‍🏫 {name}", f"tc:v:{tid}")])

    if teacher_id and teacher_id > 0:
        rows.append([c.btn("💬 Уточнить по преподавателю", f"ai:t:{int(teacher_id)}")])
    rows.append(c.menu_row())
    return c.kb(rows)


async def _deliver_answer(
    placeholder: types.Message,
    payload: dict,
    question: str,
    *,
    teacher_id: int | None = None,
) -> None:
    answer_raw = c.clean_text(payload.get("answer") or "").strip()
    if not answer_raw:
        answer_raw = "Не удалось сформировать ответ — попробуйте переформулировать вопрос."

    final_sources, orig_to_final = _prepare_sources(answer_raw, payload)
    has_source_items = bool(payload.get("source_items"))
    answer_html = c.md_to_tg_html(answer_raw)
    answer_html = _linkify_citations_in_html(
        answer_html, orig_to_final, has_source_items=has_source_items
    )

    header = f"🤖 <b>ИИ-поиск</b>\n❓ {c.esc(c.clip_field(question, 200))}\n\n"
    body = header + answer_html

    if final_sources:
        src_lines: list[str] = []
        for src in final_sources:
            num = int(src["num"])
            title = c.esc(c.clip_field(src["title"], 120))
            url = _material_link(int(src["id"]))
            if url:
                src_lines.append(f'[{num}] <a href="{c.esc(url)}">{title}</a>')
            else:
                src_lines.append(f"[{num}] {title}")
        body += "\n\n📚 <b>Источники:</b>\n" + "\n".join(src_lines)
    else:
        raw_sources = list(dict.fromkeys(str(s).strip() for s in (payload.get("sources") or []) if str(s).strip()))
        if raw_sources:
            listed = "\n".join(
                f"[{idx}] {c.esc(c.clip_field(c.sanitize_display_text(title) or title, 120))}"
                for idx, title in enumerate(raw_sources[:5], start=1)
            )
            body += f"\n\n📚 <b>Источники:</b>\n{listed}"
        elif payload.get("censored"):
            body += "\n\n<i>Запрос отклонён проверкой безопасности.</i>"

    chunks = c.split_html_safe(body, 3600)
    keyboard = _sources_keyboard(final_sources, payload, teacher_id=teacher_id)
    await _edit_placeholder(placeholder, chunks[0], None if len(chunks) > 1 else keyboard)
    for index, chunk in enumerate(chunks[1:], start=1):
        is_last = index == len(chunks) - 1
        try:
            await placeholder.answer(
                chunk,
                parse_mode="HTML",
                reply_markup=keyboard if is_last else None,
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as exc:
            logging.warning("ИИ-поиск: HTML чанк %s отклонён (%s) — шлём plain text", index, exc)
            try:
                await placeholder.answer(
                    c.clip(c.strip_html_tags(chunk), c.MAX_MESSAGE_CHARS),
                    reply_markup=keyboard if is_last else None,
                    disable_web_page_preview=True,
                )
            except Exception as fallback_exc:  # noqa: BLE001
                logging.warning("ИИ-поиск: не удалось отправить часть ответа: %s", fallback_exc)
                return
        except Exception as exc:  # noqa: BLE001
            logging.warning("ИИ-поиск: не удалось отправить часть ответа: %s", exc)
            return


async def _ask_ai(
    message: types.Message,
    state: FSMContext,
    question: str,
    *,
    teacher_id: int | None = None,
    user_id: int | None = None,
) -> None:
    question = c.clean_text(question).strip()[:500]
    if len(question) < 2:
        await state.set_state(AiStates.waiting_question)
        if teacher_id and teacher_id > 0:
            await state.update_data(ai_teacher_id=int(teacher_id))
        await c.send_html(
            message,
            "Слишком короткий вопрос — напишите хотя бы 2 символа (например, «закон Ома»).",
            c.cancel_keyboard(),
        )
        return
    refusal = guard_bot_query(question)
    if refusal:
        await c.send_html(message, f"🚫 {c.esc(refusal)}", c.kb([c.menu_row()]))
        return
    allowed, retry_after = ai_throttle.check(message.chat.id)
    if not allowed:
        await c.send_html(
            message,
            f"⏳ Слишком много вопросов к ИИ подряд. Попробуйте через {retry_after} с.",
            c.kb([c.menu_row()]),
        )
        return
    bot = getattr(message, "bot", None)
    if bot is not None:
        try:
            await bot.send_chat_action(chat_id=message.chat.id, action="typing")
        except Exception:  # noqa: BLE001 — статус не критичен
            pass
    placeholder = await message.answer("⏳ Ищу в базе и формирую ответ...")
    req_params: dict[str, object] = {"q": question}
    if teacher_id and teacher_id > 0:
        req_params["teacher_id"] = int(teacher_id)
    effective_uid = user_id if user_id is not None else c.user_id_from_message(message)
    try:
        response = await c.api_get(
            "/search/ai",
            user_id=effective_uid,
            params=req_params,
            timeout=c.AI_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logging.warning("ИИ-поиск недоступен: %s", exc)
        await _edit_placeholder(
            placeholder,
            "❌ Не удалось связаться с сервером ИИ-поиска. Попробуйте позже.",
            c.kb([c.menu_row()]),
        )
        return
    if response.status_code == 200:
        payload = {}
        try:
            payload = response.json() or {}
        except Exception:  # noqa: BLE001
            payload = {}
        if teacher_id and teacher_id > 0:
            await state.update_data(ai_teacher_id=int(teacher_id))
        await _deliver_answer(placeholder, payload, question, teacher_id=teacher_id)
        return
    if response.status_code == 429:
        wait = c.retry_after_seconds(response)
        minutes = max(1, (wait + 59) // 60)
        detail = c.esc(c.response_detail(response))
        await _edit_placeholder(
            placeholder,
            f"⏳ Лимит запросов к ИИ исчерпан. Попробуйте через {minutes} мин."
            + (f"\n<i>{detail}</i>" if detail else ""),
            c.kb([c.menu_row()]),
        )
        return
    await _edit_placeholder(
        placeholder,
        c.http_error_text(response, subject="ИИ-поиск"),
        c.kb([c.menu_row()]),
    )


async def open_ai(
    message: types.Message, state: FSMContext, question: str = ""
) -> None:
    if question.strip():
        await state.clear()
        await _ask_ai(message, state, question)
        return
    await state.set_state(AiStates.waiting_question)
    await c.send_html(message, _prompt_text(), c.cancel_keyboard())


@router.message(Command("ai"), StateFilter("*"))
async def cmd_ai(message: types.Message, state: FSMContext) -> None:
    raw = c.clean_text(message.text).strip()
    parts = raw.split(maxsplit=1)
    question = parts[1].strip() if len(parts) > 1 else ""
    await state.clear()
    await open_ai(message, state, question)


@router.callback_query(F.data == "ai:open")
async def cb_ai_open(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Открытие ИИ-поиска из инлайн-хаба STUDENT DUMP."""
    await state.clear()
    await state.set_state(AiStates.waiting_question)
    await c.answer_callback(callback)
    message = getattr(callback, "message", None)
    if message is not None:
        await c.send_html(message, _prompt_text(), c.cancel_keyboard())


@router.callback_query(F.data == "ai:ask_pending")
async def cb_ai_ask_pending(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Запуск ИИ-поиска по сохранённому `pending_ai_q` из Smart Omnibox."""
    data = await state.get_data()
    pending_q = c.clean_text(data.get("pending_ai_q")).strip()
    raw_tid = data.get("ai_teacher_id")
    teacher_id = int(raw_tid) if raw_tid else None
    await c.answer_callback(callback)
    await state.clear()
    message = getattr(callback, "message", None)
    if message is None:
        return
    if not pending_q:
        await state.set_state(AiStates.waiting_question)
        if teacher_id and teacher_id > 0:
            await state.update_data(ai_teacher_id=teacher_id)
        await c.send_html(message, _prompt_text(), c.cancel_keyboard())
        return
    await _ask_ai(
        message,
        state,
        pending_q,
        teacher_id=teacher_id,
        user_id=c.user_id_from_callback(callback),
    )


@router.callback_query(F.data.startswith("ai:t:"))
async def cb_ai_teacher(callback: types.CallbackQuery, state: FSMContext) -> None:
    """Быстрый вопрос ИИ по конкретному преподавателю (из карточки /teachers)."""
    parts = str(callback.data or "").split(":")
    try:
        tid = int(parts[2])
    except (IndexError, ValueError):
        await c.answer_callback(callback, "Некорректный преподаватель", alert=True)
        return
    await state.clear()
    await state.set_state(AiStates.waiting_question)
    await state.update_data(ai_teacher_id=tid)
    await c.answer_callback(callback)
    message = getattr(callback, "message", None)
    if message is not None:
        await c.send_html(
            message,
            "🤖 <b>Вопрос ИИ по преподавателю</b>\n"
            "Напишите вопрос — например: «Как лучше подготовиться к сдаче?»",
            c.kb([[c.btn("⬅️ К преподавателю", f"tc:v:{tid}")], c.cancel_row()]),
        )


@router.message(StateFilter(AiStates.waiting_question), F.text, ~F.text.startswith("/"))
async def ai_question_text(message: types.Message, state: FSMContext) -> None:
    if c.is_menu_button(message.text):
        return
    question = c.clean_text(message.text).strip()
    data = await state.get_data()
    raw_tid = data.get("ai_teacher_id")
    teacher_id = int(raw_tid) if raw_tid else None
    await state.clear()
    await _ask_ai(message, state, question, teacher_id=teacher_id)


__all__ = [
    "AI_RATE_PER_MINUTE",
    "AiStates",
    "ai_question_text",
    "ai_throttle",
    "cb_ai_ask_pending",
    "cb_ai_open",
    "cb_ai_teacher",
    "cmd_ai",
    "open_ai",
    "router",
]
