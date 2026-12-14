"""OCR фото и PDF-сканов в worker — без torch и без БД.

Запуск: `docker compose exec worker python -m tests.test_worker_photo_ocr`

Проверяем то, что раньше терялось:
* изображение (`KIND_IMAGE`) теперь индексируемый формат, а не «other»;
* PDF-скан распознаётся ПОСТРАНИЧНО (не первые 5 страниц) и с разделителями
  `--- Страница N ---`, чтобы текст читался монолитом;
* пустой/нечитаемый лист не бросает исключение (воркер поставит `ready`).
"""
import io

from PIL import Image

from app.services import extractors, image_ocr


def _jpeg(size=(600, 800), color=(200, 200, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _png(size=(600, 800)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def check_detect_image_kind() -> bool:
    ok = True
    if extractors.detect_kind("scan.jpg", None, None) != extractors.KIND_IMAGE:
        print("FAIL detect_kind: .jpg должен быть image")
        ok = False
    if extractors.detect_kind("IMG.PNG", None, None) != extractors.KIND_IMAGE:
        print("FAIL detect_kind: .PNG должен быть image")
        ok = False
    if extractors.detect_kind(None, None, _jpeg()) != extractors.KIND_IMAGE:
        print("FAIL sniff_kind: JPEG по магическим байтам не распознан")
        ok = False
    if extractors.detect_kind(None, None, _png()) != extractors.KIND_IMAGE:
        print("FAIL sniff_kind: PNG по магическим байтам не распознан")
        ok = False
    if extractors.KIND_IMAGE not in extractors.INDEXABLE_KINDS:
        print("FAIL INDEXABLE_KINDS: image не индексируется")
        ok = False
    return ok


def check_image_ocr_separator() -> bool:
    ok = True
    original = image_ocr.ocr_image
    image_ocr.ocr_image = lambda image, lang="rus+eng": "Конспект лекции"
    try:
        text, note = image_ocr.extract_image_text(_jpeg(), lang="rus+eng")
    finally:
        image_ocr.ocr_image = original
    if "--- Страница 1 ---" not in text:
        print("FAIL image OCR: нет разделителя страницы")
        ok = False
    if "Конспект лекции" not in text:
        print("FAIL image OCR: потерян распознанный текст")
        ok = False
    if note is not None:
        print("FAIL image OCR: лишняя пометка")
        ok = False
    return ok


def check_pdf_page_by_page_ocr() -> bool:
    ok = True
    original_pages = image_ocr.extractors.extract_pdf_pages
    original_ocr = image_ocr.ocr_image
    original_convert = image_ocr.convert_from_bytes
    calls: list[int] = []

    image_ocr.extractors.extract_pdf_pages = lambda data: ["", "", ""]
    image_ocr.ocr_image = lambda image, lang="rus+eng": "Билет 1"

    def fake_convert(data, dpi=200, first_page=1, last_page=1):
        calls.append(first_page)
        return [Image.new("RGB", (100, 100), (255, 255, 255))]

    image_ocr.convert_from_bytes = fake_convert
    try:
        text, note = image_ocr.extract_pdf_text(
            b"%PDF-fake", lang="rus+eng", max_pages=1, dpi=150, min_chars=10
        )
    finally:
        image_ocr.extractors.extract_pdf_pages = original_pages
        image_ocr.ocr_image = original_ocr
        image_ocr.convert_from_bytes = original_convert

    if calls != [1]:
        print(f"FAIL pdf OCR: ожидался 1 вызов рендера, получено {calls}")
        ok = False
    if "--- Страница 1 ---" not in text or "Билет 1" not in text:
        print("FAIL pdf OCR: нет текста/разделителя")
        ok = False
    if not note or "1" not in note:
        print("FAIL pdf OCR: нет честной пометки об ограничении страниц")
        ok = False
    return ok


def check_empty_ocr_is_safe() -> bool:
    ok = True
    original = image_ocr.ocr_image
    image_ocr.ocr_image = lambda image, lang="rus+eng": ""
    try:
        text, note = image_ocr.extract_image_text(_jpeg(), lang="rus+eng")
        pdf_text, _ = image_ocr.extract_pdf_text(
            b"%PDF-fake", lang="rus+eng", max_pages=1, dpi=150, min_chars=10
        )
    finally:
        image_ocr.ocr_image = original
    if text or pdf_text:
        print("FAIL empty OCR: ожидалась пустая строка без исключения")
        ok = False
    return ok


def check_real_tesseract_smoke() -> bool:
    """Реальный вызов tesseract: не проверяем качество, только отсутствие падения."""
    try:
        result = image_ocr.ocr_image(Image.new("RGB", (300, 100), (255, 255, 255)), lang="rus+eng")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL tesseract: {type(exc).__name__}: {exc}")
        return False
    if not isinstance(result, str):
        print("FAIL tesseract: ожидалась строка")
        return False
    return True


def check_marker_survives_privacy() -> bool:
    """`[Фото, N стр.]` не должен терять слова «Фото»/«Скан» при очистке."""
    from app.services import privacy

    ok = True
    samples = (
        ("Конспект по электротехнике [Фото]", "[Фото]"),
        ("Билеты по физике [Скан, 7 стр.]", "[Скан, 7 стр.]"),
    )
    for raw, expected in samples:
        cleaned = privacy.sanitize_title(raw)
        if expected not in cleaned:
            print(f"FAIL privacy: {raw!r} → {cleaned!r}")
            ok = False
    return ok


def main() -> int:
    checks = [
        ("image kind", check_detect_image_kind),
        ("marker survives privacy", check_marker_survives_privacy),
        ("image OCR separator", check_image_ocr_separator),
        ("pdf page-by-page OCR", check_pdf_page_by_page_ocr),
        ("empty OCR safe", check_empty_ocr_is_safe),
        ("real tesseract smoke", check_real_tesseract_smoke),
    ]
    ok = True
    for name, check in checks:
        try:
            passed = bool(check())
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            passed = False
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
        ok = ok and passed
    print("ИТОГ:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
