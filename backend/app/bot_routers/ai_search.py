"""🤖 ИИ-поиск по базе знаний: `/ai вопрос` и интерактивный режим.

Перед запросом — цензура (`guard_bot_query`, 0 вызовов LLM на запрещённый
вопрос) и троттлинг `ChatThrottle`. Ответ `GET /search/ai` форматируется
безопасным HTML (разбивка на части ≤ 4000 символов) и дополняется кнопками
материалов-источников (`mt:<id>` → карточка+скачивание) и преподавателей.
"""
from __future__ import annotations

import logging
import os

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.search_guard import guard_bot_query
from ..services.throttle import ChatThrottle
from . import common as c

router = Router(name="ai_search")

#: Не чаще N вопросов к платному ИИ в минуту на чат (поверх лимитов backend).
AI_RATE_PER_MINUTE = max(1, int(os.getenv("BOT_AI_RATE_PER_MINUTE") or 5))
ai_throttle = ChatThrottle(per_minute=AI_RATE_PER_MINUTE)


class AiStates(StatesGroup):
    """Ожидание учебного вопроса для ИИ-поиска."""

    waiting_question = State()


def _prompt_text() -> str:
    return (
        "🤖 <b>ИИ-поиск по базе знаний МАИ</b>\n"
        "Напишите ваш учебный вопрос — отвечу по методичкам и конспектам МАИ.\n"
        "Например: «Как решать задачи на закон Ома?»"
    )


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
        if "message is not modified" in str(exc).lower():
            return
        await c.send_html(message, body, reply_markup)
    except Exception as exc:  # noqa: BLE001
        logging.info("ИИ-поиск: не удалось обновить сообщение: %s", exc)


def _sources_keyboard(payload: dict) -> object:
    rows: list[list] = []
    seen: set[int] = set()
    for item in (payload.get("source_items") or [])[:6]:
        try:
            mid = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if mid <= 0 or mid in seen:
            continue
        seen.add(mid)
        title = c.clip_field(item.get("title") or f"Материал #{mid}", 30)
        rows.append([c.btn(f"📄 {title}", f"mt:{mid}")])
    for teacher in (payload.get("teachers") or [])[:3]:
        try:
            tid = int(teacher.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if tid <= 0:
            continue
        name = c.clip_field(teacher.get("full_name") or f"Преподаватель #{tid}", 30)
        rows.append([c.btn(f"👨‍🏫 {name}", f"tc:v:{tid}")])
    rows.append(c.menu_row())
    return c.kb(rows)


async def _deliver_answer(
    placeholder: types.Message, payload: dict, question: str
) -> None:
    answer = c.clean_text(payload.get("answer") or "").strip()
    if not answer:
        answer = "Не удалось сформировать ответ — попробуйте переформулировать вопрос."
    header = f"🤖 <b>ИИ-поиск</b>\n❓ {c.esc(c.clip_field(question, 200))}\n\n"
    body = header + c.md_to_tg_html(answer)
    sources = [str(s) for s in (payload.get("sources") or []) if str(s).strip()]
    if sources:
        listed = "\n".join(f"• {c.esc(c.clip_field(title, 120))}" for title in sources[:5])
        body += f"\n\n📚 <b>Источники:</b>\n{listed}"
    elif payload.get("censored"):
        body += "\n\n<i>Запрос отклонён проверкой безопасности.</i>"
    chunks = c.split_html_safe(body, 3600)
    keyboard = _sources_keyboard(payload)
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
        except Exception as exc:  # noqa: BLE001
            logging.warning("ИИ-поиск: не удалось отправить часть ответа: %s", exc)
            return


async def _ask_ai(
    message: types.Message,
    state: FSMContext,
    question: str,
    *,
    teacher_id: int | None = None,
) -> None:
    question = c.clean_text(question).strip()[:500]
    if len(question) < 2:
        await state.set_state(AiStates.waiting_question)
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
    try:
        response = await c.api_get(
            "/search/ai",
            user_id=c.user_id_from_message(message),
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
        await _deliver_answer(placeholder, payload, question)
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
    "cmd_ai",
    "open_ai",
    "router",
]
