"""Пакет F2 (Часть 2/2): ИИ-поиск (0¥), Преподаватели, Форум, Кабинет, FSM, Omnibox, HTML.

Запуск: `docker compose exec -T backend python -m tests.test_packf2_bot_parity_part2`
"""
from __future__ import annotations

import asyncio
import uuid

import httpx

import app.bot as bot_module
from app.bot_routers import common as bot_common
from app.bot_routers import library as library_section
from tests.test_packf2_bot_parity_part1 import (
    CHAT_ID,
    EMAIL_RE,
    Harness,
    SMALL_MATERIAL_ID,
    TEACHER_ID,
    THREAD_PREFIX,
    USER2_ID,
    USER_ID,
    _all_texts,
    _baseline,
    _callback_update,
    _callbacks,
    _cleanup,
    _db_scalar,
    _find_callback,
    _first_group_with_subjects,
    _llm_budget_snapshot,
    _message_update,
    _reset_rate_limits,
    _texts,
)


async def _scenario_part2() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))

    counter = {"v": 1}

    def nxt() -> int:
        counter["v"] += 1
        return counter["v"] - 1

    await _reset_rate_limits()
    base = await _baseline()
    llm_before = await _llm_budget_snapshot()
    cleanup_notes: list[str] = []
    group_id, group_code, _group_inst_id = await _first_group_with_subjects()

    try:
        with Harness() as h:
            # === 4. ИИ-поиск (0¥: цензура до LLM + мок /search/ai + 429) ===
            real_api_get = bot_common.api_get
            ai_calls = {"count": 0}

            async def _ai_guard_get(path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT):
                if path == "/search/ai":
                    ai_calls["count"] += 1
                return await real_api_get(path, user_id=user_id, params=params, timeout=timeout)

            bot_common.api_get = _ai_guard_get
            try:
                sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/ai сука блядь"))
            finally:
                bot_common.api_get = real_api_get
            add(
                "ai_prohibited_zero_llm_calls",
                ai_calls["count"] == 0 and any("🚫" in t for t in _all_texts(sent)),
                f"calls={ai_calls['count']}",
            )

            ai_payload = {
                "answer": "Ответ по закону Ома [1]: U = I·R <b> & <script>",
                "sources": ["homework 05 pillow recurs"],
                "source_items": [{"id": SMALL_MATERIAL_ID, "title": "homework 05 pillow recurs"}],
                "teachers": [{"id": TEACHER_ID, "full_name": "Иванов И.И."}],
                "knowledge_articles": [],
                "context_fallback": "global",
            }
            mocked_calls = {"n": 0}

            async def _ai_mock_get(path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT):
                if path == "/search/ai":
                    mocked_calls["n"] += 1
                    return httpx.Response(200, json=ai_payload)
                return await real_api_get(path, user_id=user_id, params=params, timeout=timeout)

            bot_common.api_get = _ai_mock_get
            try:
                sent = await h.feed(
                    _message_update(nxt(), CHAT_ID, USER_ID, "/ai закон ома для участка цепи")
                )
            finally:
                bot_common.api_get = real_api_get
            ai_texts = _all_texts(sent)
            answer_text = next((t for t in ai_texts if "ИИ-поиск" in t and "закон ома" in t.lower()), "")
            add(
                "ai_answer_mocked_with_source_buttons",
                mocked_calls["n"] == 1
                and any("⏳ Ищу в базе" in t for t in _texts(sent))
                and "&lt;b&gt; &amp; &lt;script&gt;" in answer_text
                and f"mt:{SMALL_MATERIAL_ID}" in _callbacks(sent)
                and f"tc:v:{TEACHER_ID}" in _callbacks(sent),
                f"calls={mocked_calls['n']} text={answer_text[:200]}",
            )

            async def _ai_429_get(path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT):
                if path == "/search/ai":
                    return httpx.Response(
                        429, json={"detail": "Слишком много запросов к ИИ."}, headers={"Retry-After": "120"}
                    )
                return await real_api_get(path, user_id=user_id, params=params, timeout=timeout)

            bot_common.api_get = _ai_429_get
            try:
                sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/ai физика"))
            finally:
                bot_common.api_get = real_api_get
            add("ai_429_handled", any("Лимит запросов к ИИ" in t for t in _all_texts(sent)), str(_all_texts(sent)[:2])[:200])

            # === 5. Преподаватели ===========================================
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:v:{TEACHER_ID}"))
            card_texts = _all_texts(sent)
            cbs = _callbacks(sent)
            add(
                "teacher_card",
                any("Кафедра" in t for t in card_texts)
                and f"tc:rv:{TEACHER_ID}:1" in cbs
                and f"tc:wr:{TEACHER_ID}" in cbs,
                f"texts={card_texts[:1]} cbs={cbs[:5]}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rv:{TEACHER_ID}:1"))
            review_texts = _all_texts(sent)
            add(
                "teacher_reviews_no_email",
                any("Отзывы:" in t for t in review_texts)
                and not any(EMAIL_RE.search(t) for t in review_texts),
                str(review_texts[:1])[:220],
            )
            bot_reviews_before = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews where source_url = 'bot:review' and id > :m",
                    {"m": base["max_review_id"]},
                )
                or 0
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:wr:{TEACHER_ID}"))
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rate:{TEACHER_ID}:5"))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "сука блядь отзыв о паре"))
            bot_reviews_after_reject = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews where source_url = 'bot:review' and id > :m",
                    {"m": base["max_review_id"]},
                )
                or 0
            )
            add(
                "teacher_review_profanity_rejected",
                any("🚫" in t for t in _all_texts(sent))
                and bot_reviews_after_reject == bot_reviews_before,
                f"texts={_all_texts(sent)[:1]} count={bot_reviews_after_reject}",
            )
            review_marker = (
                f"QA-PackF2 отзыв {uuid.uuid4().hex[:6]}: понятные объяснения, хорошие лабораторные."
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:wr:{TEACHER_ID}"))
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"tc:rate:{TEACHER_ID}:5"))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, review_marker))
            created_reviews = int(
                await _db_scalar(
                    "select count(*) from teacher_reviews where source_url = 'bot:review' "
                    "and id > :m and raw_text like :t",
                    {"m": base["max_review_id"], "t": "QA-PackF2%"},
                )
                or 0
            )
            add(
                "teacher_review_publish_ok",
                any("Отзыв опубликован" in t for t in _all_texts(sent)) and created_reviews >= 1,
                f"reviews={created_reviews} texts={_all_texts(sent)[:1]}",
            )

            # === 6. Форум (/forum) ==========================================
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/forum"))
            add(
                "forum_threads_list",
                any("Студенческий форум" in t for t in _all_texts(sent))
                and "fr:new" in _callbacks(sent),
                f"cbs={_callbacks(sent)[:5]}",
            )
            thread_title = f"{THREAD_PREFIX} ветка {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, thread_title))
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, "Нормальный вопрос по расписанию и лабораторным.")
            )
            created_cb = _find_callback(sent, "fr:v:")
            thread_id = int(created_cb.split(":")[2]) if created_cb else 0
            posts_count = int(
                await _db_scalar("select count(*) from posts where thread_id = :id", {"id": thread_id})
                or 0
            )
            add(
                "forum_create_thread",
                any("Ветка создана" in t for t in _all_texts(sent))
                and bool(created_cb)
                and posts_count == 1,
                f"tid={thread_id} posts={posts_count}",
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"fr:r:{thread_id}"))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "Спасибо, ответ полезный!"))
            posts_after_reply = int(
                await _db_scalar("select count(*) from posts where thread_id = :id", {"id": thread_id})
                or 0
            )
            add(
                "forum_create_reply",
                any("Ответ опубликован" in t for t in _all_texts(sent)) and posts_after_reply == 2,
                f"posts={posts_after_reply}",
            )
            bad_thread_title = f"{THREAD_PREFIX} мат {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bad_thread_title))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "сука блядь идиоты"))
            bad_created = int(
                await _db_scalar("select count(*) from threads where title = :t", {"t": bad_thread_title})
                or 0
            )
            add(
                "forum_profanity_rejected_422",
                any("🚫" in t for t in _all_texts(sent)) and bad_created == 0,
                f"created={bad_created}",
            )
            short_thread_title = f"{THREAD_PREFIX} ссылка {uuid.uuid4().hex[:6]}"
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "fr:new"))
            await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, short_thread_title))
            sent = await h.feed(
                _message_update(nxt(), CHAT_ID, USER_ID, "Смотри https://bit.ly/abc123 — там конспект.")
            )
            short_created = int(
                await _db_scalar("select count(*) from threads where title = :t", {"t": short_thread_title})
                or 0
            )
            add(
                "forum_shortener_rejected_422",
                any("🚫" in t for t in _all_texts(sent))
                and any("сокращател" in t for t in _all_texts(sent))
                and short_created == 0,
                f"created={short_created}",
            )

            # === 7. Кабинет: группа, 4 типа избранного, изоляция =============
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_CABINET))
            add(
                "cabinet_screen",
                any("Личный кабинет" in t for t in _all_texts(sent))
                and any("не выбрана" in t for t in _all_texts(sent))
                and "cb:grp" in _callbacks(sent)
                and any(cb.startswith("cb:fav:") for cb in _callbacks(sent))
                and "cb:gm" in _callbacks(sent),
                f"cbs={_callbacks(sent)[:6]}",
            )
            # cb:gm без группы переводит в выбор группы.
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:gm"))
            add(
                "cabinet_gm_without_group_prompts_group",
                any(("групп" in t.lower()) for t in _all_texts(sent)),
                str(_all_texts(sent))[:160],
            )
            await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:grp"))
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, group_code))
            setg_cb = _find_callback(sent, f"cb:setg:{group_id}")
            add(
                "cabinet_group_search",
                any("Группы по запросу" in t for t in _all_texts(sent))
                and bool(setg_cb or _find_callback(sent, "cb:setg:")),
                f"setg={setg_cb}",
            )
            chosen_cb = setg_cb or _find_callback(sent, "cb:setg:")
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, chosen_cb))
            profile_resp = await bot_common.api_get("/me/profile", user_id=USER_ID)
            profile = profile_resp.json() if profile_resp.status_code == 200 else {}
            saved_group = (profile.get("group") or {}).get("id")
            add(
                "cabinet_group_saved",
                any("Группа сохранена" in str(m.get("text") or "") for m in sent)
                and any((profile.get("group") or {}).get("code", "") in t for t in _all_texts(sent))
                and saved_group is not None,
                f"saved_group={saved_group}",
            )
            # Избранное: материал + изоляция + 4 вкладки.
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, f"mt:f:{SMALL_MATERIAL_ID}"))
            fav_profile = (await bot_common.api_get("/me/profile", user_id=USER_ID)).json()
            fav_refs = [
                ref for ref in fav_profile.get("favorites") or []
                if ref.get("entity_type") == "material"
                and int(ref.get("entity_id") or 0) == SMALL_MATERIAL_ID
            ]
            user2_profile = (await bot_common.api_get("/me/profile", user_id=USER2_ID)).json()
            user2_refs = [
                ref for ref in user2_profile.get("favorites") or []
                if ref.get("entity_type") == "material"
            ]
            add(
                "cabinet_favorite_add_and_isolation",
                bool(fav_refs)
                and not user2_refs
                and any("Добавлено в избранное" in str(m.get("text") or "") for m in sent),
                f"favs={len(fav_refs)} user2={len(user2_refs)}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:fav:materials:1"))
            fav_texts = _all_texts(sent)
            fav_cbs = _callbacks(sent)
            add(
                "cabinet_favorites_list_and_4_tabs",
                any("избранное" in t.lower() for t in fav_texts)
                and any("homework 05 pillow recurs" in t for t in fav_texts)
                and f"mt:{SMALL_MATERIAL_ID}" in fav_cbs
                and any(cb.startswith("cb:fav:teachers:") for cb in fav_cbs)
                and any(cb.startswith("cb:fav:subjects:") for cb in fav_cbs)
                and any(cb.startswith("cb:fav:groups:") for cb in fav_cbs),
                f"cbs={fav_cbs[:8]}",
            )
            del_cb = _find_callback(sent, "cb:fd:")
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, del_cb or f"cb:fd:{SMALL_MATERIAL_ID}"))
            fav_profile_after = (await bot_common.api_get("/me/profile", user_id=USER_ID)).json()
            fav_left = [
                ref for ref in fav_profile_after.get("favorites") or []
                if ref.get("entity_type") == "material"
            ]
            add(
                "cabinet_favorite_remove",
                not fav_left and any("Убрано из избранного" in str(m.get("text") or "") for m in sent),
                f"left={len(fav_left)}",
            )
            sent = await h.feed(_callback_update(nxt(), CHAT_ID, USER_ID, "cb:gm"))
            add(
                "cabinet_my_group_materials",
                any("Группа" in t for t in _all_texts(sent))
                and any(cb.startswith("tr:sb:") for cb in _callbacks(sent)),
                str(_all_texts(sent)[:1])[:200],
            )

            # === 8. Переключение разделов из FSM + Smart Omnibox (0¥) ========
            context = bot_module.dp.fsm.get_context(h.bot, chat_id=CHAT_ID, user_id=USER_ID)
            await context.set_state(bot_module.ai_section.AiStates.waiting_question)
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_LIBRARY))
            state_after = await context.get_state()
            add(
                "fsm_menu_button_resets_state",
                state_after is None
                and any("Библиотека материалов" in t for t in _all_texts(sent))
                and not any("Слишком короткий вопрос" in t for t in _all_texts(sent)),
                f"state={state_after}",
            )
            await context.set_state(bot_module.ai_section.AiStates.waiting_question)
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, bot_common.BTN_AI))
            state_after = await context.get_state()
            add(
                "fsm_menu_ai_button_opens_prompt",
                state_after == bot_module.ai_section.AiStates.waiting_question
                and any("ИИ-поиск по базе знаний" in t for t in _all_texts(sent)),
                f"state={state_after}",
            )
            await context.set_state(bot_module.teachers_section.TeacherStates.waiting_query)
            sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "/cancel"))
            state_after = await context.get_state()
            add(
                "cancel_command_resets_state",
                state_after is None and any("отменено" in t for t in _all_texts(sent)),
                f"state={state_after}",
            )

            # Smart Omnibox: обычный текст "физика" -> [1..5] карточки mt: (0 вызовов /search/ai).
            real_api_get = bot_common.api_get
            ai_calls = {"n": 0}

            async def _omni_guard_get(path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT):
                if path == "/search/ai":
                    ai_calls["n"] += 1
                return await real_api_get(path, user_id=user_id, params=params, timeout=timeout)

            bot_common.api_get = _omni_guard_get
            try:
                sent = await h.feed(_message_update(nxt(), CHAT_ID, USER_ID, "физика"))
            finally:
                bot_common.api_get = real_api_get
            omni_cbs = _callbacks(sent)
            add(
                "omnibox_text_keeps_quick_card_buttons_zero_llm",
                ai_calls["n"] == 0
                and any(cb.startswith("mt:") for cb in omni_cbs),
                f"ai_calls={ai_calls['n']} cbs={omni_cbs[:6]}",
            )

            # === 9. HTML-безопасность и лимиты callback_data =================
            esc_value = bot_common.esc("a<b>&c")
            long_chunks = bot_common.split_html_safe(bot_common.esc("a & b <c> " * 1500), 3700)
            chunks_ok = bool(long_chunks) and all(len(chunk) <= 3700 for chunk in long_chunks)
            for chunk in long_chunks:
                amp = chunk.rfind("&")
                if amp != -1 and ";" not in chunk[amp:]:
                    chunks_ok = False
            real_api_get2 = bot_common.api_get

            async def _special_get(path, *, user_id=None, params=None, timeout=bot_common.DEFAULT_TIMEOUT):
                if path == "/materials/987654321":
                    return httpx.Response(
                        200,
                        json={
                            "id": 987654321,
                            "title": "Тест <script>& «кавычки»",
                            "description": "A < B & C > D",
                            "discipline": "Физика <&>",
                            "institute": "И1 & Ко",
                            "teacher": "Иванов <И.И.>",
                            "type": "lab",
                            "files": [
                                {
                                    "id": 1,
                                    "filename": "a<b>.pdf",
                                    "size": 1024,
                                    "url": "/api/materials/download/k/a<b>.pdf",
                                }
                            ],
                            "score": 1,
                            "downloads": 2,
                        },
                    )
                if path == "/me/profile":
                    return httpx.Response(200, json={"favorites": []})
                return await real_api_get2(path, user_id=user_id, params=params, timeout=timeout)

            bot_common.api_get = _special_get
            try:
                special_text, special_kb = await library_section.render_material_card(987654321, USER_ID)
            finally:
                bot_common.api_get = real_api_get2

            special_cbs = [
                str(btn.callback_data)
                for row in special_kb.inline_keyboard
                for btn in row
                if btn.callback_data
            ]
            add(
                "html_safety_special_chars",
                esc_value == "a&lt;b&gt;&amp;c"
                and "&lt;script&gt;" in special_text
                and "A &lt; B &amp; C &gt; D" in special_text
                and len(special_text) <= 4000
                and chunks_ok
                and all(len(cb.encode("utf-8")) <= 64 for cb in special_cbs),
                f"len={len(special_text)} chunks={len(long_chunks)}",
            )
            all_cbs = [
                str(cb)
                for item in h.history
                for row in (item.get("markup") or [])
                for cb in (row or [])
                if cb
            ]
            too_long_cb = [cb for cb in all_cbs if len(cb.encode("utf-8")) > 64]
            too_long_texts = [
                len(item.get("text") or "")
                for item in h.history
                if isinstance(item.get("text"), str) and len(item.get("text") or "") > 4096
            ]
            too_long_captions = [
                len(item.get("caption") or "")
                for item in h.history
                if isinstance(item.get("caption"), str) and len(item.get("caption") or "") > 1024
            ]
            add(
                "callback_data_bytes_and_message_limits",
                bool(all_cbs) and not too_long_cb and not too_long_texts and not too_long_captions,
                f"callbacks={len(all_cbs)} max_bytes={max((len(cb.encode('utf-8')) for cb in all_cbs), default=0)}",
            )
    finally:
        cleanup_notes.extend(await _cleanup(base))
        await _reset_rate_limits()
    llm_after = await _llm_budget_snapshot()
    add("llm_budget_zero_delta", llm_before == llm_after, f"before={llm_before} after={llm_after}")
    add("cleanup_no_leftovers", not any(n.startswith("leftovers") for n in cleanup_notes), "; ".join(cleanup_notes))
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
