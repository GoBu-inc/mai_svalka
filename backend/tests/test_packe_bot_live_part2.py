"""Пакет E (Часть 2/2): FSM-fallback, `fsm_cancel` и UGC-загрузка (0¥ LLM).

Запуск: `docker compose exec -T backend python -m tests.test_packe_bot_live_part2`
"""
from __future__ import annotations

import asyncio
import uuid

import httpx

import app.bot as bot_module
from app.services import tg_upload_flow as flow
from tests.test_packe_bot_live_part1 import (
    Harness,
    QA_TITLE,
    STRANGER_CHAT_ID,
    USER_ID,
    _callback_update,
    _db_count,
    _document_update,
    _llm_budget_snapshot,
    _photo_update,
    _png_bytes,
    _reset_rate_limits,
)


class _UgcInterceptClient(httpx.AsyncClient):
    """Перехватывает `POST /internal/ugc/materials` без записи в живые БД/MinIO/Celery."""

    captured: list[dict] = []
    fail_next = False

    async def request(self, method: str, url: str, **kwargs):  # noqa: ANN003
        target = str(url)
        if str(method).upper() == "POST" and "/internal/ugc/materials" in target:
            if type(self).fail_next:
                type(self).fail_next = False
                return httpx.Response(500, json={"detail": "mocked error"})
            raw_files = kwargs.get("files") or []
            parsed_files: list[tuple[str, int, str]] = []
            for item in raw_files:
                file_tuple = item[1] if isinstance(item, tuple) and len(item) >= 2 else None
                if isinstance(file_tuple, tuple) and len(file_tuple) >= 2:
                    fname = str(file_tuple[0])
                    blob = file_tuple[1]
                    if hasattr(blob, "read"):
                        pos = blob.tell() if hasattr(blob, "tell") else 0
                        data = blob.read()
                        if hasattr(blob, "seek"):
                            blob.seek(pos)
                    else:
                        data = bytes(blob)
                    mime = str(file_tuple[2]) if len(file_tuple) >= 3 else "application/octet-stream"
                    parsed_files.append((fname, len(data), mime))
            type(self).captured.append({"data": dict(kwargs.get("data") or {}), "files": parsed_files})
            return httpx.Response(
                200,
                json={"status": "pending", "material_id": 999_999, "page_count": len(parsed_files)},
            )
        return await super().request(method, url, **kwargs)


async def _scenario_part2() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    uid = 100

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))

    llm_before = await _llm_budget_snapshot()
    await _reset_rate_limits(("rl:ugc:", "rl:search:"))

    with Harness() as h:
        # 1) FSM-fallback на не-текст (LibraryStates) + fsm_cancel.
        context = bot_module.dp.fsm.get_context(h.bot, chat_id=STRANGER_CHAT_ID, user_id=USER_ID)
        await context.set_state(bot_module.library_section.LibraryStates.waiting_query)
        sent = await h.feed(_photo_update(uid, STRANGER_CHAT_ID, "ph-fsm", 100))
        uid += 1
        state_after = await context.get_state()
        fallback = [m for m in sent if m.get("method") == "SendMessage"]
        markup_flat = [row for m in fallback for row in (m.get("markup") or [])]
        add(
            "fsm_non_text_fallback",
            state_after == bot_module.library_section.LibraryStates.waiting_query
            and bool(fallback)
            and "ожидает текстовый ответ" in str(fallback[0].get("text"))
            and any("fsm_cancel" in (row or []) for row in markup_flat),
            str(fallback)[:200],
        )
        sent = await h.feed(_callback_update(uid, STRANGER_CHAT_ID, "fsm_cancel"))
        uid += 1
        state_after = await context.get_state()
        answers = [m for m in sent if m.get("method") == "AnswerCallbackQuery"]
        add(
            "fsm_cancel_callback",
            state_after is None
            and any("Отменено" in str(a.get("text")) for a in answers)
            and any(("главное меню" in t.lower() or "student dump" in t.lower()) for t in Harness.texts(sent)),
            f"state={state_after} answers={answers[:1]}",
        )

        # 2) Файл > 20 МБ -> ссылка на /upload без скачивания.
        sent = await h.feed(
            _document_update(uid, STRANGER_CHAT_ID, "doc-huge", "huge.pdf", 25 * 1024 * 1024)
        )
        uid += 1
        texts = Harness.texts(sent)
        add(
            "ugc_too_big_20mb",
            len(texts) == 1 and "20 МБ" in texts[0] and "/upload" in texts[0],
            str(texts)[:160],
        )

        # 3) UGC-документ с матом в подписи -> живой backend 422 (🧹), запись не создана (0¥).
        payload = ("Конспект по физике для проверки бота PackE. " * 15 + str(uuid.uuid4())).encode()
        h.fake.register("doc-censored", payload)
        sent = await h.feed(
            _document_update(
                uid, STRANGER_CHAT_ID, "doc-censored", "qa-censored.txt", len(payload), caption="сука блядь"
            )
        )
        uid += 1
        texts = Harness.texts(sent)
        censored_rows = await _db_count("select count(*) from materials where title = 'сука блядь'")
        add(
            "ugc_document_censored_rejected",
            any("🧹" in t for t in texts) and censored_rows == 0,
            str(texts)[:200],
        )

        # 4) Изолированная проверка валидных UGC-загрузок (0 мутаций БД/MinIO, 0¥ LLM).
        _UgcInterceptClient.captured.clear()
        _UgcInterceptClient.fail_next = False
        saved_client = bot_module.httpx.AsyncClient
        bot_module.httpx.AsyncClient = _UgcInterceptClient
        try:
            # 4a) Валидный документ -> pending.
            valid_title = f"{QA_TITLE} doc {uuid.uuid4().hex[:6]}"
            h.fake.register("doc-valid", payload)
            sent = await h.feed(
                _document_update(
                    uid, STRANGER_CHAT_ID, "doc-valid", "qa-valid.txt", len(payload), caption=valid_title
                )
            )
            uid += 1
            texts = Harness.texts(sent)
            add(
                "ugc_document_valid_pending",
                len(_UgcInterceptClient.captured) == 1
                and _UgcInterceptClient.captured[0]["files"][0][0] == "qa-valid.txt"
                and any("модерац" in t for t in texts),
                f"captured={_UgcInterceptClient.captured[:1]} texts={texts[:1]}",
            )

            # 4b) Альбом (media_group_id): 2 фото отправляются одним запросом.
            _UgcInterceptClient.captured.clear()
            album_title = f"{QA_TITLE} album {uuid.uuid4().hex[:6]}"
            group = f"qa-album-{uuid.uuid4().hex[:8]}"
            seed = int(uuid.uuid4().int % 100000)
            png1, png2 = _png_bytes(seed), _png_bytes(seed + 1)
            h.fake.register("ph-album-1", png1)
            h.fake.register("ph-album-2", png2)
            await h.feed(
                _photo_update(
                    uid, STRANGER_CHAT_ID, "ph-album-1", len(png1), media_group_id=group, caption=album_title
                )
            )
            uid += 1
            h.fake.sent.clear()
            await bot_module.dp.feed_update(
                h.bot,
                _photo_update(uid, STRANGER_CHAT_ID, "ph-album-2", len(png2), media_group_id=group),
            )
            uid += 1
            loop = asyncio.get_running_loop()
            deadline = loop.time() + flow.MEDIA_GROUP_DEBOUNCE_SECONDS + 5
            album_texts: list[str] = []
            while loop.time() < deadline:
                await asyncio.sleep(0.3)
                album_texts = Harness.texts(h.fake.sent)
                if _UgcInterceptClient.captured and album_texts:
                    break
            add(
                "ugc_album_pending",
                len(_UgcInterceptClient.captured) == 1
                and len(_UgcInterceptClient.captured[0]["files"]) == 2
                and any("модерац" in t for t in album_texts),
                f"captured={_UgcInterceptClient.captured} texts={album_texts[:2]}",
            )

            # 4c) Ошибка при отправке UGC -> честное сообщение пользователю.
            _UgcInterceptClient.captured.clear()
            _UgcInterceptClient.fail_next = True
            h.fake.register("doc-err", payload)
            sent = await h.feed(
                _document_update(uid, STRANGER_CHAT_ID, "doc-err", "qa-err.txt", len(payload), caption="Ошибка тест")
            )
            uid += 1
            err_texts = Harness.texts(sent)
            add(
                "ugc_send_error_handled",
                any(("❌" in t or "ошибк" in t.lower() or "не удалось" in t.lower()) for t in err_texts),
                str(err_texts)[:200],
            )
        finally:
            bot_module.httpx.AsyncClient = saved_client

    await _reset_rate_limits(("rl:ugc:", "rl:search:"))
    leftovers = await _db_count("select count(*) from materials where title like :t", {"t": QA_TITLE + "%"})
    add("qa_materials_zero_leftovers", leftovers == 0, f"leftovers={leftovers}")
    llm_after = await _llm_budget_snapshot()
    add("llm_budget_zero_delta", llm_before == llm_after, f"before={llm_before} after={llm_after}")
    return results


def main() -> int:
    results = asyncio.run(_scenario_part2())
    failed = 0
    for name, ok, detail in results:
        if ok:
            print(f"OK   {name}")
        else:
            failed += 1
            print(f"FAIL {name}: {detail}")
    print(f"ИТОГ (Part 2): {'OK' if not failed else 'FAIL'} ({len(results)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
