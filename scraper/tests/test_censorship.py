"""Пакет C (Фаза 25): тесты лёгкой цензуры scraper (без ML/БД/сети).

Проверяем ту же логику, что в backend (`scraper/scraper/censorship.py`),
а также предфильтр Telegram-сообщений до скачивания/ингеста и цензуру отзывов.
"""
from __future__ import annotations

import pathlib
import sys
from datetime import date

import pytest

from scraper import censorship as censor
from scraper.adapters.base import ReviewItem
from scraper.tg import harvester

SCRAPER_DIR = pathlib.Path(__file__).resolve().parents[1]


def test_hard_block_categories() -> None:
    cases = {
        "nsfw": ["порно 18+", "интим услуги, нюдсы"],
        "drugs": ["купить мефедрон", "закладки 24/7 доставка"],
        "gambling_spam": ["казино 1xbet промокод", "ставки на спорт букмекер"],
        "extremism": ["терроризм и экстремизм", "джихад"],
        "threats_doxxing": ["убью тебя", "режь вены", "деанон и докс"],
    }
    for expected, texts in cases.items():
        for text in texts:
            result = censor.check_text(text)
            assert result.action == censor.ACTION_REJECT, (text, result.as_dict())
            assert censor.hard_block_subcategory(result) == expected, (
                text,
                censor.hard_block_subcategory(result),
            )


def test_profanity_obfuscation_and_mask() -> None:
    for text in ("хуй", "х.у.й", "х у й", "xyй", "6лядь", "бллляяя", "cyка", "пuздец", "fuck you"):
        result = censor.check_text(text)
        assert result.action == censor.ACTION_REJECT, (text, result.as_dict())
        assert censor.PROFANITY_CATEGORY in result.categories
    assert censor.censor_mask("Написал хуйню, но лекция полезная") == (
        "Написал [***], но лекция полезная"
    )
    soft = censor.check_text("бллляяя, но препод объясняет отлично", mask_profanity=True)
    assert soft.action == censor.ACTION_MASK
    assert soft.cleaned_text == "[***], но препод объясняет отлично"


BENIGN_PHRASES = [
    "употреблять",
    "оскорбление",
    "колебания",
    "подстраховка",
    "команда",
    "требуется",
    "используется",
    "хлеб",
    "ребёнок",
    "учебник",
    "скипидар",
    "мандарин",
    "заштриховать",
    "перестраховаться",
    "интеграл",
    "бляшка",
    "оскорблять",
    "истреблять",
    "сукно",
    "мудрец",
    "педикюр",
    "Херсон",
    "анализ",
    "аналогия",
    "наркоз",
    "закладка книги",
    "секстант",
    "вебинар",
    "себя",
    "потребуется",
    "похудел",
    "убить время",
    "ставка дисконтирования",
    "бетон и железобетон",
    "дифференциальное уравнение",
    "теорема Пифагора",
    "18 + 5 = 23",
]


def test_no_false_positives() -> None:
    assert len(BENIGN_PHRASES) >= 25
    bad = [
        (phrase, censor.check_text(phrase).as_dict())
        for phrase in BENIGN_PHRASES
        if not censor.check_text(phrase).allowed
    ]
    assert not bad, bad


def test_spam_links_pending() -> None:
    for text in ("https://bit.ly/abc", "https://t.me/+Invite", "site.ru/x?ref=42"):
        result = censor.check_text(text)
        assert result.action == censor.ACTION_PENDING, (text, result.as_dict())
    assert censor.check_text("https://mai.ru/study").action == censor.ACTION_ALLOW


def _post(text: str = "", *, document_name: str = "", topic_title: str = ""):
    return harvester.TgPost(
        message_id=101,
        text=text,
        kind="document" if document_name else "text",
        document_name=document_name,
        document_size=1024,
        document_id=555,
        document_mime="application/pdf",
        topic_title=topic_title,
    )


def test_harvester_censor_post_prefilter() -> None:
    assert harvester.censor_post(_post("казино 1xbet")) == ("gambling_spam", "казино")
    blocked = harvester.censor_post(_post("", document_name="порно_18_сборник.pdf"))
    assert blocked is not None and blocked[0] == "nsfw", blocked
    assert harvester.censor_post(_post("Конспект лекции по физике", document_name="лекция.pdf")) is None
    assert harvester.censor_post(_post("")) is None
    # Альбом: блокируется, если запрещён хотя бы один элемент юнита.
    unit = [_post("Конспект"), _post("", document_name="xxx_порно.jpg")]
    assert harvester.censor_unit(unit) is not None


def test_harvester_marks_censored_queue(monkeypatch) -> None:
    captured: list[dict] = []

    def fake_insert(payload):
        captured.append(dict(payload))
        return 1

    monkeypatch.setattr(harvester.repository, "insert_queue_item", fake_insert)
    post = _post("", document_name="casino.pdf")
    harvester._mark_censored_queue(
        source_id=5,
        handle="@test",
        chat_id=-100123,
        post=post,
        category="gambling_spam",
        fragment="casino",
        sha256="a" * 64,
        md5="b" * 32,
        filename="casino.pdf",
        mime="application/pdf",
        size=2048,
    )
    assert captured, "очередь не помечена"
    item = captured[0]
    assert item["moderation_status"] == "rejected"
    assert item["moderation_note"] == "censored:gambling_spam"
    assert item["ai_classification"]["censored"] == "gambling_spam"
    assert item["payload_json"]["censored"] is True
    assert item["payload_json"]["tg_message_id"] == 101
    assert item["file_sha256"] == "a" * 64


def test_save_reviews_censors_and_masks(monkeypatch) -> None:
    from scraper.pipeline import reviews

    captured: list[dict] = []

    def fake_upsert(payload):
        captured.append(dict(payload))
        return True

    monkeypatch.setattr(reviews.repository, "department_ids_by_code", lambda: {})
    monkeypatch.setattr(reviews, "find_or_create_teacher", lambda **kwargs: 7)
    monkeypatch.setattr(reviews.repository, "upsert_review", fake_upsert)
    monkeypatch.setattr(reviews.repository, "refresh_review_stats", lambda tid: (1, "h"))
    items = [
        ReviewItem(
            teacher_name="Иванов И.И.",
            text="Отличный препод, но бллять много задаёт",
            rating=5.0,
            review_date=date(2026, 1, 1),
            url="https://site/1",
        ),
        ReviewItem(
            teacher_name="Петров П.П.",
            text="казино 1xbet заходите все скорее",
            rating=1.0,
            url="https://site/2",
        ),
        ReviewItem(
            teacher_name="Сидоров С.С.",
            text="Нормальный преподаватель, лекции полезные",
            rating=4.0,
            url="https://site/3",
        ),
        ReviewItem(
            teacher_name="Кузнецов К.К.",
            text="Ссылка на конспекты https://bit.ly/abc тут",
            rating=4.0,
            url="https://site/4",
        ),
    ]
    saved = reviews.save_reviews(items, source_id=1, department_map={})
    assert saved == 2, captured
    texts = [item["raw_text"] for item in captured]
    assert any("[***]" in text and "бллять" not in text for text in texts)
    assert all("казино" not in text for text in texts)
    assert all("bit.ly" not in text for text in texts)
    assert any("лекции полезные" in text for text in texts)
    # review_hash считается по уже очищенному тексту (идемпотентность).
    assert all(item["review_hash"] for item in captured)


def test_harvester_censor_before_download_and_ingest() -> None:
    tg_dir = SCRAPER_DIR / "scraper" / "tg"
    sync_src = (tg_dir / "harvester_sync.py").read_text(encoding="utf-8")
    media_src = (tg_dir / "harvester_media.py").read_text(encoding="utf-8")
    pub_src = (tg_dir / "harvester_publish.py").read_text(encoding="utf-8")
    pub_file_src = (tg_dir / "harvester_publish_file.py").read_text(encoding="utf-8")

    loop = sync_src[sync_src.index("async def sync_tg_channels(") :]
    assert "censor_unit(unit)" in loop
    censor_pos = loop.index("censor_unit(unit)")
    assert censor_pos < loop.index("_download_photo_unit_to_tmp(")
    assert censor_pos < loop.index("_download_document_to_tmp(")

    document = media_src[
        media_src.index("async def _process_document(") : media_src.index("async def _process_guide(")
    ]
    assert document.index("censor_post(post)") < document.index("gateway.download_document(")

    publish = pub_src[pub_src.index("def _publish(") :]
    assert "check_parts(post.text, title_value, filename)" in publish
    assert publish.index("check_parts(") < publish.index("ingest_file(")

    publish_file = pub_file_src[pub_file_src.index("def _publish_file(") :]
    assert "check_parts(post.text, title_value, filename)" in publish_file
    assert publish_file.index("check_parts(") < publish_file.index("ingest_file(")


def test_repository_filters_approved_reviews() -> None:
    repo_dir = SCRAPER_DIR / "scraper" / "repository"
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(repo_dir.glob("*.py"))
    )
    assert source.count("moderation_status = 'approved'") >= 3
    teachers_src = (repo_dir / "teachers_repo.py").read_text(encoding="utf-8")
    text_fn = teachers_src[teachers_src.index("def teacher_reviews_text(") : teachers_src.index(
        "def teachers_needing_profile("
    )]
    assert "moderation_status = 'approved'" in text_fn


def test_censorship_no_backend_or_ml_imports() -> None:
    import scraper.censorship  # noqa: F401
    import scraper.pipeline.reviews  # noqa: F401

    assert not any(name.startswith("app.") for name in sys.modules)
    forbidden = {"torch", "sentence_transformers", "transformers", "cross_encoder"}
    loaded = {name.split(".")[0] for name in sys.modules}
    assert not (forbidden & loaded)

