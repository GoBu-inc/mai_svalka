"""Маркировка фото-материалов: заголовок, описание, теги, идемпотентность."""
from scraper import material_naming, photo_marking


def test_marker_formats():
    assert photo_marking.photo_marker("photo", 1) == "[Фото]"
    assert photo_marking.photo_marker("photo", 7) == "[Фото, 7 стр.]"
    assert photo_marking.photo_marker("scan", 3) == "[Скан, 3 стр.]"
    assert photo_marking.photo_marker("photo", 40, part=2).endswith(", часть 2]")


def test_mark_title_is_idempotent_and_not_generic():
    once = photo_marking.mark_title("Электротехника: конспект лекции", 4)
    twice = photo_marking.mark_title(once, 4)
    assert once == twice == "Электротехника: конспект лекции [Фото, 4 стр.]"
    assert not material_naming.is_generic_title(once)
    assert photo_marking.is_photo_title(once)


def test_generic_title_gets_fallback_and_marker():
    title = photo_marking.mark_title("scan 04", 2)
    assert "[Фото, 2 стр.]" in title
    assert photo_marking.mark_title("Учебные материалы (PDF)", 1) == "Конспект [Фото]"
    assert photo_marking.mark_title("Учебный материал", 2, kind="scan") == "Документ [Скан, 2 стр.]"
    assert photo_marking.mark_title("Материалы к экзамену", 1).startswith("Материалы к экзамену")


def test_description_is_never_empty_and_mentions_ocr():
    description = photo_marking.ensure_description("", 5)
    assert description and "OCR" in description and "5 стр." in description
    scan = photo_marking.ensure_description("", 2, kind="scan")
    assert "Скан" in scan and "OCR" in scan


def test_photo_tags():
    assert photo_marking.photo_tags(12) == ["photo-material", "photo-pages-12"]
    assert photo_marking.photo_tags(1, kind="scan")[0] == "scan-material"


def test_marker_survives_privacy_sanitize():
    from scraper import privacy

    for pages, kind, expected in ((1, "photo", "[Фото]"), (7, "scan", "[Скан, 7 стр.]")):
        title = photo_marking.mark_title("Конспект по электротехнике", pages, kind=kind)
        assert expected in privacy.sanitize_title(title)
