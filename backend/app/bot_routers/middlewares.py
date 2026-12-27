"""Middleware-слой и глобальный обработчик ошибок Telegram-бота (Фаза F.5)."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, types
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.fsm.context import FSMContext
from aiogram.types import ErrorEvent, TelegramObject

from . import common as c

logger = logging.getLogger(__name__)

NAV_RESET_PREFIXES: tuple[str, ...] = (
    "mt:",
    "tr:",
    "lb:",
    "tc:",
    "fr:",
    "cb:",
    "ai:ask_pending",
    "ugcconf:",
)

FSM_INTRA_PREFIXES: tuple[str, ...] = (
    "tr:gq:",
    "lb:q:",
    "tc:wr:",
    "tc:rate:",
    "fr:new",
    "fr:newcat:",
    "fr:r:",
    "cb:grp",
    "cb:gq",
)


class CallbackAnswerMiddleware(BaseMiddleware):
    """Гарантирует ровно один `AnswerCallbackQuery` без мутации frozen `CallbackQuery`."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, types.CallbackQuery):
            return await handler(event, data)

        token, _bucket = c.begin_callback_tracking()
        data["_cb_answered"] = False
        try:
            return await handler(event, data)
        finally:
            try:
                cb_id = getattr(event, "id", None)
                answered = bool(data.get("_cb_answered")) or c.is_callback_answered(cb_id)
                if not answered:
                    with suppress(Exception):
                        await c.answer_callback(event)
            finally:
                c.end_callback_tracking(token)


class AutoResetFsmOnNavMiddleware(BaseMiddleware):
    """Сбрасывает активное FSM-состояние при нажатии межраздельных inline-кнопок.

    При `current_state is None` не очищает `state.data`, сохраняя `pending_ai_q`,
    `pending_photo` и `nav_stack`.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, types.CallbackQuery):
            cb_data = str(getattr(event, "data", None) or "")
            state: FSMContext | None = data.get("state")
            if (
                state is not None
                and cb_data.startswith(NAV_RESET_PREFIXES)
                and not cb_data.startswith(FSM_INTRA_PREFIXES)
            ):
                current_state = await state.get_state()
                if current_state is not None:
                    await state.clear()
        return await handler(event, data)


async def global_error_handler(event: ErrorEvent, state: FSMContext | None = None) -> bool:
    """Единый обработчик ошибок `dp.errors()` без падения polling-цикла."""
    exc = event.exception
    update = event.update

    if isinstance(exc, TelegramRetryAfter):
        delay = min(float(getattr(exc, "retry_after", 1.0) or 1.0), 5.0)
        logger.warning("TelegramRetryAfter: пауза %.2f с", delay)
        await asyncio.sleep(delay)
        return True

    if isinstance(exc, TelegramForbiddenError):
        logger.info("TelegramForbiddenError: пользователь заблокировал бота (%s)", exc)
        if state is not None:
            with suppress(Exception):
                await state.clear()
        return True

    if isinstance(exc, TelegramBadRequest):
        msg_lower = str(exc).lower()
        if "message is not modified" in msg_lower:
            return True
        logger.warning("TelegramBadRequest: %s", exc)
        cq = getattr(update, "callback_query", None)
        if cq is not None:
            with suppress(Exception):
                await c.answer_callback(cq)
            msg = getattr(cq, "message", None)
            if msg is not None and "can't parse entities" in msg_lower:
                with suppress(Exception):
                    await msg.answer("⚠️ Не удалось отформатировать сообщение. Повторите запрос.")
        elif getattr(update, "message", None) is not None and "can't parse entities" in msg_lower:
            with suppress(Exception):
                await update.message.answer(
                    "⚠️ Не удалось отформатировать сообщение. Повторите запрос."
                )
        return True

    logger.exception("Необработанная ошибка бота: %s", exc)
    cq = getattr(update, "callback_query", None)
    if cq is not None:
        with suppress(Exception):
            await c.answer_callback(cq, "⚠️ Временная ошибка, попробуйте позже.")
    return True


__all__ = [
    "AutoResetFsmOnNavMiddleware",
    "CallbackAnswerMiddleware",
    "FSM_INTRA_PREFIXES",
    "NAV_RESET_PREFIXES",
    "global_error_handler",
]
