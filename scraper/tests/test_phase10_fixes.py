"""Фаза 10: регрессионные тесты C-2, H-2, H-7, H-8, M-3 (офлайн, без сети/Telegram).

Запуск: `docker compose exec scraper python -m pytest tests/test_phase10_fixes.py -q`.

Проверяем ровно то, что закрывали в аудите Фазы 10:
* **C-2** — до-ингест одобренного Telegram-элемента идёт как анонимный материал
  (`is_anonymous_source=True`, `source_url=""`, нейтральное описание, чистые
  `title`/`filename`);
* **H-2** — `tg_ready`/`tg_session_ready` учитывают файловую сессию, а не только
  `TG_SESSION_STRING`;
* **H-7** — `--dry-run` обхода расписания не пишет чекпоинт и не помечает группы;
* **H-8** — курсор Telegram-сбора не перескакивает упавшую группу сообщений;
* **M-3** — `_title_hint`, тип `lecture` по «ЛК», снятие `(MD)`, чистка описаний.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

from scraper import material_naming
from scraper.pipeline import staged
from scraper.settings import get_settings
from scraper.tg import harvester


# --- C-2: анонимизация пути модерации ----------------------------------------


def test_staged_ingest_is_anonymous_and_sanitized(monkeypatch, tmp_path) -> None:
    captured: dict = {}

    def fake_ingest(settings, **kwargs):  # noqa: ANN001, ANN003
        captured.update(kwargs)
        return {"material_id": 42}

    monkeypatch.setattr(staged, "ingest_file", fake_ingest)
    target = tmp_path / "payload.bin"
    target.write_bytes(b"data")

    item = {
        "id": 7,
        "title": "Кидаю образец титульника https://t.me/private/1",
        "filename": "ЛР3_Иванов_М8О-211Б-23.pdf",
        "url": "https://t.me/private/1",
        "file_url": "https://t.me/private/1",
        "mime_type": "application/pdf",
        "file_sha256": "a" * 64,
        "ai_classification": {"db_type": "other"},
    }
    result = staged._ingest_item(get_settings(), item, target)

    assert result == {"material_id": 42}
    assert captured["is_anonymous_source"] is True
    assert captured["source_url"] == ""
    assert "t.me" not in captured["description"].lower()
    assert "t.me" not in captured["title"].lower()
    assert "Иванов" not in captured["filename"]
    assert captured["filename"].endswith(".pdf")


# --- H-2: готовность Telegram по файлу сессии --------------------------------


def test_tg_ready_accepts_session_file(tmp_path) -> None:
    session = tmp_path / "tg_user.session"
    session.write_bytes(b"sqlite-ish")
    settings = replace(
        get_settings(),
        tg_enabled=True,
        tg_api_id=12345,
        tg_api_hash="hash",
        tg_session_string="",
        tg_session_file=str(session),
        tg_admin_chat_id=1,
    )
    assert settings.tg_session_ready is True
    assert settings.tg_ready is True
    assert settings.tg_config_problems() == []


def test_tg_ready_false_without_any_session(tmp_path) -> None:
    settings = replace(
        get_settings(),
        tg_enabled=True,
        tg_api_id=12345,
        tg_api_hash="hash",
        tg_session_string="",
        tg_session_file=str(tmp_path / "missing.session"),
        tg_admin_chat_id=1,
    )
    assert settings.tg_session_ready is False
    assert settings.tg_ready is False
    assert any("сесси" in problem for problem in settings.tg_config_problems())


# --- H-7: dry-run не трогает чекпоинт ----------------------------------------


def test_group_first_dry_run_does_not_touch_checkpoint(tmp_path, monkeypatch) -> None:
    from scraper.adapters import mai_schedule_structure as sched

    monkeypatch.setattr(
        sched.repository,
        "schedule_groups",
        lambda institutes=None: [{"code": "М8О-101БВ-25", "number": 8}],
    )
    monkeypatch.setattr(sched, "parse_schedule_page", lambda html: [])

    class FakeClient:
        block_waits = 0
        requests = 1

        def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):  # noqa: ANN002
            return False

        def warm(self, code):  # noqa: ANN001
            return None

        def week(self, code, week):  # noqa: ANN001
            return "<html></html>"

    monkeypatch.setattr(sched, "ScheduleClient", FakeClient)

    checkpoint = tmp_path / "cp.json"
    result = sched.sync_schedule_group_first(
        get_settings(),
        weeks=[1],
        dry_run=True,
        checkpoint=checkpoint,
        log_path=None,
        progress_every=100,
    )
    assert not checkpoint.exists(), "dry-run не должен создавать чекпоинт"
    assert result["completed_groups"] == 0


# --- H-8: курсор не перескакивает упавшую группу -----------------------------


def test_sync_source_keeps_cursor_before_failed_group(monkeypatch) -> None:
    from scraper.tg import collector

    group_a = [SimpleNamespace(message_id=10)]
    group_b = [SimpleNamespace(message_id=20)]
    monkeypatch.setattr(collector, "group_consecutive", lambda messages: [group_a, group_b])
    monkeypatch.setattr(collector.staging, "cleanup", lambda *args, **kwargs: 0)

    updates: list[dict] = []
    monkeypatch.setattr(
        collector.repository,
        "update_tg_source_state",
        lambda *args, **kwargs: updates.append(kwargs),
    )

    class Gateway:
        async def resolve_chat(self, ref):  # noqa: ANN001
            return SimpleNamespace(
                id=7, title="t", broadcast=True, megagroup=False, username="chan"
            )

        async def fetch_history(self, entity, limit=0, min_id=0):  # noqa: ANN001
            return [1, 2]

    class Pipe:
        async def process(self, group):  # noqa: ANN001
            if group[0].message_id == 10:
                raise RuntimeError("boom")
            return SimpleNamespace(status="skipped", reason="")

    source = {"id": 1, "chat_ref": "@chan", "name": "t", "last_message_id": 0}
    stats = asyncio.run(
        collector.sync_source(
            get_settings(), source, gateway=Gateway(), pipeline=Pipe(), limit=10
        )
    )

    assert stats["errors"] == 1
    # Курсор не должен уехать на 20 (вторую группу) — иначе 10-е сообщение потеряно.
    assert all(int(update.get("last_message_id") or 0) == 0 for update in updates)
    assert any("failed_ids" in str(update.get("error") or "") for update in updates)


# --- M-3: заголовки, тип и описания ------------------------------------------


def test_title_hint_rejects_chat_captions_and_broken_tails() -> None:
    post = harvester.TgPost
    assert harvester._title_hint(post(message_id=1, text="Кидаю образец титульника")) == ""
    assert (
        harvester._title_hint(
            post(message_id=2, text="вот заново, забыл кое что туда закинуть, это вся теория")
        )
        == ""
    )
    assert (
        harvester._title_hint(
            post(
                message_id=3,
                text="Алгебраическая сумма комплексов токов (комплексных амплитуд токов) в",
            )
        )
        == ""
    )
    assert (
        harvester._title_hint(post(message_id=4, text="Магнитное поле и его характеристики"))
        == "Магнитное поле и его характеристики"
    )


def test_material_type_lecture_from_lk_marker() -> None:
    post = harvester.TgPost
    assert (
        harvester.material_type_from_caption(
            "other", post(message_id=1, text="ЛК // // 21.10.26 //")
        )
        == "lecture"
    )
    assert (
        harvester.material_type_from_caption(
            "other", post(message_id=2, text="Лекция про магнитное поле")
        )
        == "lecture"
    )
    # Явно распознанный тип не переопределяется.
    assert (
        harvester.material_type_from_caption("exam", post(message_id=3, text="ЛК 3"))
        == "exam"
    )
    assert (
        harvester.material_type_from_caption("other", post(message_id=4, text="Обычный текст"))
        == "other"
    )


def test_md_suffix_stripped_and_description_cleaned() -> None:
    title, _description = material_naming.clean_material_fields(
        title="Лекции Базы данных (MD)",
        description="",
        material_type="lecture",
    )
    assert title == "Лекции Базы данных"

    cleaned = material_naming._clean_description(
        "**Введение в транзакции * : Понятие транзакции и ее роль в СУБД. Далее — примеры."
    )
    assert "*" not in cleaned and "#" not in cleaned
    assert cleaned.startswith("Введение в транзакции")


def test_description_cut_by_sentence_not_mid_word() -> None:
    long_text = ("Первое предложение про теорию вероятностей. " * 12).strip()
    cleaned = material_naming._clean_description(long_text, limit=120)
    assert len(cleaned) <= 120
    assert cleaned.endswith("."), "обрезка должна идти по границе предложения"
