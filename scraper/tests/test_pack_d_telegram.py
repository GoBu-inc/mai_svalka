"""Пакет D: Telegram — дедуп `file_unique_id`, отсев медиа, склейка контекста."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from scraper.tg import harvester, types


# --- types: file_unique_id / reply_to / fwd_from -------------------------------


def test_message_view_extracts_file_unique_id_and_media_skip() -> None:
    doc = SimpleNamespace(
        id=555,
        file_unique_id="uniq-doc-1",
        size=1024,
        mime_type="application/pdf",
        attributes=[SimpleNamespace(file_name="laba.pdf")],
    )
    message = SimpleNamespace(
        id=10,
        chat_id=-100123,
        message="подпись",
        document=doc,
        reply_to=SimpleNamespace(reply_to_msg_id=7, forum_topic=False),
        fwd_from=SimpleNamespace(from_name="Канал МАИ"),
    )
    view = types.message_view(message)
    assert view.kind == types.KIND_DOCUMENT
    assert view.document.file_unique_id == "uniq-doc-1"
    assert view.file_unique_id == "uniq-doc-1"
    assert view.reply_to_msg_id == 7
    assert view.fwd_from_username == "Канал МАИ"

    photo_message = SimpleNamespace(
        id=11,
        chat_id=-100123,
        message="",
        photo=SimpleNamespace(id=900, file_unique_id="uniq-photo-9"),
    )
    photo_view = types.message_view(photo_message)
    assert photo_view.kind == types.KIND_PHOTO
    assert photo_view.file_unique_id == "uniq-photo-9"

    # Стикер/голосовое/видео отсекаются ДО скачивания.
    for attr in ("sticker", "voice", "video", "video_note", "gif"):
        skipped = types.message_view(SimpleNamespace(id=12, chat_id=-100123, **{attr: object()}))
        assert skipped.kind == types.KIND_OTHER
        assert f"media skipped: {attr}" in skipped.skip_reason


def test_message_view_reply_to_ignores_forum_topic_root() -> None:
    topic_reply = SimpleNamespace(
        id=20,
        chat_id=-100123,
        message="",
        document=None,
        reply_to=SimpleNamespace(reply_to_msg_id=99, reply_to_top_id=None, forum_topic=True),
    )
    assert types.message_view(topic_reply).reply_to_msg_id is None
    inner_reply = SimpleNamespace(
        id=21,
        chat_id=-100123,
        message="ответ в ветке",
        reply_to=SimpleNamespace(reply_to_msg_id=15, reply_to_top_id=99, forum_topic=True),
    )
    assert types.message_view(inner_reply).reply_to_msg_id == 15


# --- harvester: дедуп до скачивания, медиа-метрика, контекст --------------------


def test_deduper_unique_ids_and_checkpoint_roundtrip() -> None:
    deduper = harvester.Deduper()
    assert deduper.unique_seen(-1001, "uniq-1") is False
    deduper.mark_unique(-1001, "uniq-1")
    assert deduper.unique_seen(-1001, "uniq-1") is True
    # глобальный ключ: тот же файл в другом канале тоже считается дублем
    assert deduper.unique_seen(-1002, "uniq-1") is True

    state = harvester.empty_checkpoint()
    harvester.checkpoint_mark(state, "maichan", unique_ids=["uniq-1", "uniq-2"])
    restored = harvester.deduper_from_checkpoint(state)
    assert restored.unique_seen(-5599, "uniq-2") is True


def test_non_doc_media_kind_classification() -> None:
    sticker = harvester.TgPost(1, skip_reason="media skipped: sticker")
    voice = harvester.TgPost(2, skip_reason="media skipped: voice")
    video = harvester.TgPost(3, document_name="clip.mp4", document_mime="video/mp4")
    gif = harvester.TgPost(4, document_name="anim.gif", document_mime="image/gif")
    pdf = harvester.TgPost(5, document_name="laba.pdf")
    assert harvester.non_doc_media_kind(sticker) == "sticker"
    assert harvester.non_doc_media_kind(voice) == "voice"
    assert harvester.non_doc_media_kind(video) == "video"
    assert harvester.non_doc_media_kind(gif) == "gif"
    assert harvester.non_doc_media_kind(pdf) == ""


def test_build_context_glues_reply_and_neighbours_with_time_window() -> None:
    base = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    posts = [
        harvester.TgPost(
            1,
            text="Экзамен по матанализу: билеты и разбор задач",
            sender_id=10,
            date=base,
            topic_id=5,
        ),
        harvester.TgPost(
            2,
            text="IMG_1234.jpg",
            sender_id=10,
            date=base + timedelta(minutes=2),
            topic_id=5,
            reply_to_msg_id=1,
        ),
        harvester.TgPost(
            3,
            text="Соседнее сообщение того же автора",
            sender_id=10,
            date=base + timedelta(minutes=3),
            topic_id=5,
        ),
        harvester.TgPost(
            4,
            text="Сообщение из другой ветки — не берём",
            sender_id=10,
            date=base + timedelta(minutes=3),
            topic_id=77,
        ),
        harvester.TgPost(
            5,
            text="Старое сообщение вне окна ±5 минут — не берём",
            sender_id=10,
            date=base + timedelta(minutes=40),
            topic_id=5,
        ),
    ]
    context = harvester.build_context(posts, 1)
    assert "IMG_1234.jpg" in context
    assert "Экзамен по матанализу" in context  # reply_to_msg_id подтянут
    assert "Соседнее сообщение того же автора" in context
    assert "другой ветки" not in context
    assert "вне окна" not in context
