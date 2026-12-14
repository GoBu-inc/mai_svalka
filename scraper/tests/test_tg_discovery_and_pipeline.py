"""Фаза 9A: разведка каналов МАИ и промышленный сбор материалов (офлайн-тесты).

Сеть, БД и Telethon не используются: проверяются чистые правила антишума,
привязка к справочникам, обезличивание, дедупликация, FloodWait-политика и
атомарный чекпоинт.
"""
from types import SimpleNamespace

from scraper.classify_index import GroupIndex, SubjectIndex, TeacherIndex
from scraper.settings import get_settings
from scraper.tg import discover, harvester
from scraper.tg.discover import (
    ChannelCandidate,
    PostSummary,
    channel_evidence,
    evaluate_channel,
    extract_mentions,
    floodwait_step,
    is_noise_channel,
    load_channels_config,
    merge_candidate,
    normalize_handle,
    render_table,
    run_discover,
    score_posts,
)
from scraper.tg.harvester import (
    Deduper,
    TgPost,
    anonymize_text,
    binding_from_context,
    build_context,
    checkpoint_last_id,
    checkpoint_mark,
    deduper_from_checkpoint,
    empty_checkpoint,
    load_checkpoint,
    save_checkpoint,
    select_post,
    strip_identities,
)


class FloodWaitError(Exception):
    """Фейковый аналог telethon.errors.FloodWaitError (определяется по имени)."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"flood {seconds}")
        self.seconds = seconds


def _ctx():
    """Контекст привязки без БД: те же индексы, что в Фазе 8."""
    subjects = [
        {
            "id": 4,
            "canonical_name": "Теория вероятностей",
            "aliases": ["тервер", "теория вероятностей и математическая статистика"],
        },
        {"id": 12, "canonical_name": "Сопромат", "aliases": ["сопромат", "сопротивление материалов"]},
    ]
    return SimpleNamespace(
        subject_index=SubjectIndex(subjects),
        subject_map={item["canonical_name"]: item["id"] for item in subjects},
        teacher_index=TeacherIndex(
            [
                {
                    "id": 77,
                    "surname": "Лунева",
                    "normalized_name": "Лунева С.Ю.",
                    "institute_number": 8,
                }
            ]
        ),
        group_index=GroupIndex(
            [{"code": "М8О-202БВ-25", "course": 2, "institute_id": 8, "number": 8}]
        ),
        institute_map={8: 8},
        subject_institute_map={},
    )


def _settings_stub():
    return SimpleNamespace(max_processing_materials=1, tg_staging_dir="/tmp")


# --- 1. Фильтр каналов: МАИ vs «май»/news/мемы -------------------------------


def test_channel_evidence_accepts_mai_and_rejects_noise() -> None:
    assert channel_evidence("МАИ конспекты", "mai_study", "лекции и билеты МАИ") == "strong"
    assert channel_evidence("M8O-211B-25", "student_m8o", "") == "strong"
    # «мая» (месяц) и японское имя Mai — не МАИ.
    assert channel_evidence("1 мая — праздник", "calendar", "") == "none"
    assert channel_evidence("Mai-chan", "maichan", "Mai is a cute character") == "none"
    assert channel_evidence("MailGen", "mailgen", "mail bot") == "none"


def test_noise_channel_by_blocklist_and_keywords() -> None:
    assert is_noise_channel("Московские новости", "moscow_news", "", keywords=["новости"])
    assert is_noise_channel("Мемы", "memes", "", keywords=["мем"])
    assert is_noise_channel("МАИ", "mai_study", "", blocked=["mai_study"])
    assert not is_noise_channel("МАИ конспекты", "mai_study", "лекции", keywords=["новости"])


def test_handle_normalization_and_mentions() -> None:
    assert normalize_handle("@Mai_Study") == "mai_study"
    assert normalize_handle("https://t.me/Mai_Study") == "mai_study"
    assert normalize_handle("t.me/+AbCdEf") == ""  # инвайт запрещён
    assert normalize_handle("joinchat") == ""
    assert extract_mentions(
        "канал @mai_labs, ещё t.me/mai_notes и t.me/+secret", "@mai_labs"
    ) == ["mai_notes", "mai_labs"]


def test_channel_config_defaults(tmp_path) -> None:
    config = load_channels_config(tmp_path / "missing.yaml")
    assert config["seeds"] == [] and config["approved"] == []
    assert config["queries"][:2] == ["МАИ", "М8О"]
    assert "новости" in config["blocked_keywords"]

    custom = tmp_path / "tg.yaml"
    custom.write_text(
        "seeds: ['t.me/Seed_One', 't.me/+secret']\n"
        "approved: ['@ok_chan']\n"
        "blocked: ['@news_chan']\n"
        "queries: ['МАИ билеты']\n",
        encoding="utf-8",
    )
    loaded = load_channels_config(custom)
    assert loaded["seeds"] == ["seed_one"]
    assert loaded["approved"] == ["ok_chan"] and loaded["blocked"] == ["news_chan"]
    assert loaded["queries"] == ["МАИ билеты"]


def test_score_posts_and_verdicts() -> None:
    edu_text = (
        "Билеты к экзамену по теории вероятностей: вопрос 1 — формула полной "
        "вероятности, теорема Байеса, разбор задач и доказательство."
    )
    posts = [
        PostSummary(text=edu_text),
        PostSummary(document_name="лекции.pdf"),
        PostSummary(document_name="билеты.docx"),
        PostSummary(document_name="мем.png"),
        PostSummary(text="подпишись на канал, промокод и скидки"),
    ]
    metrics = score_posts(posts)
    assert metrics["messages_scanned"] == 5
    assert metrics["files"] == 2  # .png не учебный формат
    assert 0 < metrics["edu_ratio"] <= 0.4

    good = evaluate_channel(
        handle="mai_study",
        title="МАИ конспекты",
        subscribers=500,
        posts=[
            PostSummary(document_name="лекции.pdf"),
            PostSummary(document_name="билеты.pdf"),
            PostSummary(document_name="методичка.docx"),
            PostSummary(text=edu_text),
        ],
        title_about_evidence="strong",
        source="search:МАИ",
    )
    assert good.verdict == "approve" and good.files == 3 and good.score > 0
    assert good.sources == ["search:МАИ"]

    noise = evaluate_channel(
        handle="memes",
        title="Мемы",
        subscribers=10_000,
        posts=[PostSummary(text="мем")],
        title_about_evidence="strong",
        noise=True,
    )
    assert noise.verdict == "noise"
    reject = evaluate_channel(
        handle="mai_chan",
        title="Mai-chan",
        subscribers=100,
        posts=[PostSummary(text="anime")],
        title_about_evidence="none",
    )
    assert reject.verdict == "reject"


def test_candidate_merge_keeps_best_and_sources(tmp_path) -> None:
    store = discover.empty_store()
    first = ChannelCandidate(
        handle="mai_study", title="МАИ", files=1, score=1.0, verdict="review", sources=["a"]
    )
    second = ChannelCandidate(
        handle="mai_study",
        title="МАИ конспекты",
        files=5,
        score=9.0,
        verdict="approve",
        sources=["b"],
    )
    merge_candidate(store, first)
    merge_candidate(store, second)
    merged = store["candidates"]["mai_study"]
    assert merged["files"] == 5 and merged["verdict"] == "approve"
    assert merged["sources"] == ["a", "b"]

    target = discover.save_candidates(store, tmp_path / "tg_candidates.json")
    assert target.is_file() and not (tmp_path / "tg_candidates.json.tmp").exists()
    reloaded = discover.load_candidates(target)
    assert reloaded["candidates"]["mai_study"]["score"] == 9.0
    table = render_table(reloaded)
    assert "@mai_study" in table and "вердикт" in table


def test_floodwait_policy_waits_or_stops() -> None:
    import asyncio

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    assert asyncio.run(floodwait_step(FloodWaitError(10), sleep=fake_sleep)) == "waited"
    assert sleeps == [13.0], "ожидалось строго e.seconds + 3"
    assert asyncio.run(floodwait_step(FloodWaitError(500), sleep=fake_sleep)) == "stop"
    assert asyncio.run(floodwait_step(ValueError("x"), sleep=fake_sleep)) == "none"


def test_discover_without_session_reports_problems() -> None:
    import asyncio
    from dataclasses import replace

    settings = replace(
        get_settings(),
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="",
        tg_session_file="/tmp/does-not-exist-tg.session",
    )
    report = asyncio.run(run_discover(settings, dry_run=True, limit_queries=1))
    assert report["ready"] is False
    assert any("сесси" in problem for problem in report["problems"])
    assert report["table"] == ""


# --- 2. Антишум сообщений: флуд vs учебный документ/гайд ---------------------


def test_select_post_filters_flood_and_accepts_documents() -> None:
    doc = TgPost(message_id=10, document_name="Лекции по терверу.pdf", document_size=4096)
    assert select_post(doc) == (True, "", "document")

    bad_ext = TgPost(message_id=11, document_name="setup.exe", document_size=4096)
    assert select_post(bad_ext) == (False, "extension_not_allowed:.exe", "")

    tiny = TgPost(message_id=12, document_name="scan.pdf", document_size=100)
    assert select_post(tiny) == (False, "tiny_file", "")

    huge = TgPost(message_id=13, document_name="huge.pdf", document_size=120 * 1024 * 1024)
    assert select_post(huge) == (False, "file_too_large", "")

    voice = TgPost(message_id=14, skip_reason="media skipped: voice")
    assert select_post(voice)[0] is False and "voice" in select_post(voice)[1]

    synced = TgPost(message_id=15, document_name="Лекции.pdf", document_size=4096)
    assert select_post(synced, last_msg_id=15) == (False, "already_synced", "")


def test_select_post_accepts_only_long_educational_guides() -> None:
    short = TgPost(message_id=20, text="Продам билеты, дёшево")
    assert select_post(short) == (False, "short_text", "")

    ad = TgPost(message_id=21, text="Реклама: промокод и скидки на подписку. " * 60)
    assert select_post(ad) == (False, "advertisement", "")

    chatter = TgPost(message_id=22, text="Всем привет, как дела у вас сегодня? " * 60)
    assert select_post(chatter) == (False, "not_educational_text", "")

    guide = TgPost(
        message_id=23,
        text=(
            "Экзаменационные билеты по теории вероятностей.\n"
            "Билет 1: формула полной вероятности, теорема Байеса, разбор задач.\n"
        )
        * 12,
    )
    take, reason, kind = select_post(guide)
    assert take is True and reason == "" and kind == "guide"


def test_context_uses_same_author_and_group_only() -> None:
    posts = [
        TgPost(message_id=1, text="Предыдущее объявление", sender_id=5),
        TgPost(message_id=2, text="Лекции по сопромату, 2 курс", sender_id=7),
        TgPost(message_id=3, text="Файл без подписи", sender_id=7),
        TgPost(message_id=4, text="Сообщение другого автора", sender_id=9),
    ]
    context = build_context(posts, 2)
    assert "Лекции по сопромату" in context
    assert "другого автора" not in context  # другой sender_id
    assert "объявление" not in context  # за пределами ±2? нет — но чужой автор
    assert build_context([], 0) == ""


def test_binding_from_context_resolves_tree_and_teacher() -> None:
    ctx = _ctx()
    binding = binding_from_context(
        ctx,
        text=(
            "М8О-202БВ-25: Теория вероятностей, лабораторная работа.\n"
            "Проверил: Лунева С.Ю."
        ),
        handle="mai_study",
        filename="Лабораторная работа 3.pdf",
    )
    assert binding["institute_number"] == 8
    assert binding["course"] == 2
    assert binding["subject_id"] == 4
    assert binding["teacher_id"] == 77
    assert binding["material_type"] == "lab"

    lectures = binding_from_context(
        ctx, text="Сопромат: конспект лекций", filename="Лекции.pdf"
    )
    assert lectures["subject_id"] == 12 and lectures["material_type"] == "lecture"


# --- 3. Анонимность: ники, ссылки, ФИО отправителя ---------------------------


def test_anonymize_text_removes_nicks_links_and_forwarder() -> None:
    raw = (
        "Переслано от Иван Петров\n"
        "Конспект по матанализу @ivan_petrov, зеркало https://t.me/ivan_petrov\n"
        "Проверил: Петров Иван Сергеевич"
    )
    cleaned = anonymize_text(raw, "mai_study")
    lowered = cleaned.lower()
    assert "ivan_petrov" not in lowered and "t.me" not in lowered
    assert "переслано" not in lowered
    head = lowered.split("проверил")[0]
    assert "иван" not in head and "петров" not in head
    assert "конспект по матанализу" in lowered

    # Собственный канал тоже вычищается.
    assert "mai_study" not in strip_identities("см. @mai_study и t.me/mai_study", "mai_study")


# --- 4. Дедупликация и атомарный чекпоинт -----------------------------------


def test_deduper_tracks_messages_documents_and_hashes() -> None:
    deduper = Deduper()
    assert not deduper.message_seen(-1001, 5)
    deduper.mark_message(-1001, 5)
    assert deduper.message_seen(-1001, 5)
    assert not deduper.message_seen(-1002, 5)  # другой канал — не дубль

    assert not deduper.document_seen(-1001, 999)
    deduper.mark_document(-1001, 999)
    assert deduper.document_seen(-1001, 999)
    assert not deduper.document_seen(-1001, 0)  # без document_id не считаем

    deduper.mark_hash("a" * 64)
    assert deduper.hash_seen("a" * 64) and not deduper.hash_seen("b" * 64)


def test_checkpoint_roundtrip_merges_and_is_atomic(tmp_path) -> None:
    state = empty_checkpoint()
    checkpoint_mark(
        state,
        "@Mai_Study",
        last_msg_id=100,
        ingested=1,
        document_ids=[555],
        hashes=["a" * 64],
    )
    checkpoint_mark(state, "mai_study", last_msg_id=90, ingested=2, document_ids=[556])
    path = save_checkpoint(state, tmp_path / "tg_sync_checkpoint.json")
    assert path.is_file() and not (tmp_path / "tg_sync_checkpoint.json.tmp").exists()

    loaded = load_checkpoint(path)
    assert checkpoint_last_id(loaded, "@mai_study") == 100
    assert checkpoint_last_id(loaded, "unknown") == 0
    assert loaded["channels"]["mai_study"]["ingested"] == 3
    assert loaded["channels"]["mai_study"]["documents"] == [555, 556]

    deduper = deduper_from_checkpoint(loaded)
    assert deduper.document_seen("mai_study", 555)
    assert deduper.hash_seen("a" * 64)

    # Битый файл не роняет прогон: пустое состояние.
    broken = tmp_path / "broken.json"
    broken.write_text("{ not json", encoding="utf-8")
    assert load_checkpoint(broken)["channels"] == {}


# --- 5. Публикация: обезличенные поля + привязка к БД ------------------------


def test_publish_anonymizes_fields_and_links_to_db(monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setattr(harvester.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(harvester.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(
        harvester.repository,
        "insert_queue_item",
        lambda payload: captured.update({"queue": payload}) or 7,
    )
    monkeypatch.setattr(harvester.repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(harvester, "wait_for_worker_slot", lambda settings: None)
    monkeypatch.setattr(
        harvester,
        "ingest_file",
        lambda settings, **kwargs: captured.update({"ingest": kwargs}) or {"material_id": 42},
    )

    stats = harvester.SyncStats()
    body = "\n".join(
        f"Вопрос {number}: формула полной вероятности, теорема Байеса, разбор задач."
        for number in range(1, 40)
    )
    post = TgPost(
        message_id=7,
        text="Теория вероятностей: лекции @ivan_petrov https://t.me/ivan_petrov",
    )
    outcome = harvester._publish(
        _ctx(),
        _settings_stub(),
        handle="mai_study",
        chat_id=-1001,
        post=post,
        context_text="М8О-202БВ-25, лабораторная работа",
        data=body.encode("utf-8"),
        filename="Лекции.md",
        source_id=3,
        stats=stats,
    )

    assert outcome == "ingested" and stats.files_ingested == 1
    title = captured["ingest"]["title"]
    description = captured["ingest"]["description"]
    for value in (title, description):
        lowered = value.lower()
        assert "@" not in value and "t.me" not in lowered and "ivan" not in lowered
        assert "м8о" not in lowered
    assert "лекции" in title.lower() or "вероятност" in title.lower()
    assert captured["ingest"]["source_url"] == ""
    assert captured["ingest"]["is_anonymous_source"] is True
    assert captured["ingest"]["subject_id"] == 4
    assert captured["ingest"]["institute_id"] == 8
    assert captured["queue"]["payload_json"]["source"] == "tg_mai"
    assert captured["queue"]["moderation_status"] == "approved"


def test_sync_without_session_returns_problems() -> None:
    import asyncio
    from dataclasses import replace

    settings = replace(
        get_settings(),
        tg_api_id=1,
        tg_api_hash="h",
        tg_session_string="",
        tg_session_file="/tmp/does-not-exist-harvester.session",
    )
    report = asyncio.run(
        harvester.sync_tg_channels(settings, channels=["@mai_study"], dry_run=True)
    )
    assert report["ready"] is False
    assert any("сесси" in problem for problem in report["problems"])
    assert report["stats"] == {}


def test_channel_refs_accept_public_handles_and_numeric_ids() -> None:
    """Приватные учебные чаты МАИ задаются числовым id из `tg-list-chats`.

    Проверка на синтетическом id: реальные `chat_id` приватных чатов в Git не коммитятся.
    """
    assert harvester.normalize_channel_ref("@mai_study") == "mai_study"
    assert harvester.normalize_channel_ref("https://t.me/mai_study") == "mai_study"
    assert harvester.normalize_channel_ref("-1001234567890") == "-1001234567890"
    assert harvester.normalize_channel_ref(" t.me/+AbCdEf ") == ""
    assert harvester.normalize_channel_ref("просто текст") == ""
    assert harvester.channel_ref_target("-1001234567890") == "-1001234567890"
    assert harvester.channel_ref_target("mai_study") == "@mai_study"


def test_title_hint_skips_service_captions() -> None:
    """Подпись без темы (`ЛК // 21.10.26`, `Тема 1.pdf`) не становится заголовком."""
    post = harvester.TgPost
    assert harvester._title_hint(post(message_id=1, text="ЛК // // 21.10.26 //")) == ""
    assert harvester._title_hint(post(message_id=2, text="Тема 1.pdf")) == ""
    assert (
        harvester._title_hint(
            post(message_id=3, text="Тема 1.pdf\nМагнитное поле и его характеристики")
        )
        == "Магнитное поле и его характеристики"
    )
    assert (
        harvester._title_hint(post(message_id=4, text="Магнитное поле и его характеристики ЛК"))
        == "Магнитное поле и его характеристики ЛК"
    )


def test_private_chat_source_name_has_no_numeric_id(monkeypatch) -> None:
    """`web_sources.name` приватного чата — только название: id в публичную подпись нельзя."""
    captured: dict = {}
    monkeypatch.setattr(harvester.repository, "list_sources", lambda: [])

    def fake_upsert(payload):
        captured.update(payload)
        return 42

    monkeypatch.setattr(harvester.repository, "upsert_source", fake_upsert)

    source_id = harvester.ensure_tg_source(
        "-1001234567890", "экзамены", chat_id=-1001234567890
    )
    assert source_id == 42
    assert captured["name"] == "TG: экзамены"
    assert "-100" not in captured["name"]
    assert captured["base_url"] == ""
    assert captured["chat_ref"] == "-1001234567890"
    assert captured["is_active"] is False

    public_id = harvester.ensure_tg_source("mai_konspekty_pmi", "МАИ | Конспекты")
    assert public_id == 42
    assert captured["name"] == "TG: @mai_konspekty_pmi"
    assert captured["base_url"] == "https://t.me/mai_konspekty_pmi"

