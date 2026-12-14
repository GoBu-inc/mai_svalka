"""Тесты 5 слоёв защиты UGC — без БД, сети и torch.

Запуск: `docker compose exec backend python -m tests.test_ugc_layers`

Проверяем:
* слой 1 — скользящее окно лимитера (429 при 6-й загрузке, суточная квота);
* слой 2 — magic bytes вместо расширения, ZIP/image-бомбы, min сторона фото;
* слой 2/3 — очистка EXIF (GPS/модель телефона), детерминированный PDF, маркеры;
* слой 3 — dHash/Хэмминг, антимусор (пустые файлы, спам-слова);
* слой 4 — санитайзер ПДн сохраняет ФИО преподавателя и `[Фото…]`.
"""
import asyncio
import hashlib
import io
import zipfile

from PIL import Image

from app.services import ugc_dedup, ugc_photos, ugc_validation
from app.services.privacy import mask_contacts
from app.services.ugc_limits import SlidingWindowLimiter


class _BrokenRedis:
    """Redis, который всегда падает: лимитер обязан уйти в память процесса."""

    def pipeline(self):
        raise RuntimeError("redis down")

    def __getattr__(self, name):  # noqa: ANN001
        raise RuntimeError("redis down")


def _jpeg(size=(800, 1000), color=(180, 190, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _png(size=(400, 400)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _exif_jpeg() -> bytes:
    """JPEG с «личными» EXIF-полями (производитель/модель телефона)."""
    image = Image.new("RGB", (600, 800), (120, 120, 120))
    exif = Image.Exif()
    exif[0x010F] = "SecretPhoneMaker"
    exif[0x0110] = "SecretModel"
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def check_rate_limit_window() -> bool:
    """Слой 1: 3-я загрузка в окне (лимит 2) отклоняется с Retry-After."""
    limiter = SlidingWindowLimiter(
        per_window=2,
        window_seconds=600,
        per_day=10,
        client=_BrokenRedis(),
        namespace="test",
    )

    async def scenario():
        idents = ["user:abc"]
        return (
            await limiter.check(idents),
            await limiter.check(idents),
            await limiter.check(idents),
        )

    first, second, third = asyncio.run(scenario())
    return (
        first.allowed
        and second.allowed
        and not third.allowed
        and third.retry_after > 0
        and third.reason == "window"
    )


def check_rate_limit_day() -> bool:
    """Слой 1: суточная квота (2/сутки) срабатывает раньше окна."""
    limiter = SlidingWindowLimiter(
        per_window=100,
        window_seconds=600,
        per_day=2,
        client=_BrokenRedis(),
        namespace="test-day",
    )

    async def scenario():
        idents = ["tg:xyz"]
        return [await limiter.check(idents) for _ in range(3)]

    results = asyncio.run(scenario())
    return (
        results[0].allowed
        and results[1].allowed
        and not results[2].allowed
        and results[2].reason == "day"
    )



def check_magic_bytes() -> bool:
    """Слой 2: формат по байтам, а не по расширению/Content-Type."""
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n" + b"0" * 200
    ok = True
    if ugc_validation.detect_kind(pdf, "lab.docx") != ugc_validation.KIND_PDF:
        print("FAIL magic: %PDF с именем .docx должен определяться как PDF")
        ok = False
    if ugc_validation.name_problem("lab.docx", ugc_validation.KIND_PDF) is None:
        print("FAIL magic: расширение .docx не поймано при реальном PDF")
        ok = False
    docx = _zip({"word/document.xml": b"<w:document/>"})
    if ugc_validation.detect_kind(docx, "report.docx") != ugc_validation.KIND_DOCX:
        print("FAIL magic: DOCX (ZIP + word/document.xml) не распознан")
        ok = False
    pptx = _zip({"ppt/presentation.xml": b"<p:presentation/>"})
    if ugc_validation.detect_kind(pptx, "slides.pptx") != ugc_validation.KIND_PPTX:
        print("FAIL magic: PPTX (ZIP + ppt/presentation.xml) не распознан")
        ok = False
    if ugc_validation.detect_kind(b"MZ\x90\x00" + b"\x00" * 200, "virus.pdf") is not None:
        print("FAIL magic: exe-файл с именем .pdf прошёл как документ")
        ok = False
    if ugc_validation.detect_kind(_jpeg(), "photo.jpg") != ugc_validation.KIND_IMAGE:
        print("FAIL magic: JPEG не распознан как image")
        ok = False
    text = "обычный текст лекции\nвторая строка"
    if ugc_validation.detect_kind(text.encode("utf-8"), "notes.md") != ugc_validation.KIND_TXT:
        print("FAIL magic: .md-текст не распознан")
        ok = False
    return ok


def check_zip_bomb() -> bool:
    """Слой 2: ZIP с 2000+ записями отклоняется как бомба (413)."""
    payload = _zip({f"part{i}.bin": b"0" for i in range(ugc_validation.MAX_ZIP_ENTRIES + 5)})
    try:
        ugc_validation.detect_kind(payload, "bomb.docx")
    except ugc_validation.UgcRejected as exc:
        return exc.status_code == 413
    print("FAIL zip_bomb: бомба не отклонена")
    return False


def check_image_bounds() -> bool:
    """Слой 2: min сторона фото и битые байты."""
    width, height = ugc_validation.probe_image(_png((100, 100)))
    if min(width, height) >= 350:
        print("FAIL image: 100x100 должно быть меньше порога 350 px")
        return False
    try:
        ugc_validation.probe_image(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    except ugc_validation.UgcRejected as exc:
        return exc.status_code == 415
    print("FAIL image: битый PNG принят")
    return False


def check_photo_pipeline() -> bool:
    """Слой 2/3: EXIF вычищен, PDF детерминирован, маркеры на месте."""
    source = _exif_jpeg()
    if b"SecretPhoneMaker" not in source:
        print("FAIL exif: тестовый JPEG не содержит EXIF (тест бессмысленный)")
        return False

    page = ugc_photos.normalize_page(source)
    if b"SecretPhoneMaker" in page or b"SecretModel" in page:
        print("FAIL exif: модель телефона осталась в JPEG после нормализации")
        return False

    first = ugc_photos.build_pdf([source, source], title="Конспект")
    second = ugc_photos.build_pdf([source, source], title="Конспект")
    if hashlib.sha256(first).hexdigest() != hashlib.sha256(second).hexdigest():
        print("FAIL pdf: sha256 двух сборок одного набора фото различается")
        return False
    if ugc_photos.page_count(first) != 2:
        print("FAIL pdf: ожидалось 2 страницы")
        return False
    if not ugc_photos.photo_title("Конспект", 2).endswith("[Фото, 2 стр.]"):
        print("FAIL marker: нет маркера [Фото, 2 стр.]")
        return False
    if ugc_photos.photo_title("Конспект [Фото, 3 стр.]", 2).count("[Фото") != 1:
        print("FAIL marker: маркер продублирован")
        return False
    if "photo-material" not in ugc_photos.photo_tags(2):
        print("FAIL marker: нет тега photo-material")
        return False
    return True


def check_pii_filter() -> bool:
    """Слой 4: контакты скрыты, ФИО преподавателя и маркер фото сохранены."""
    text = "Конспект от Иванов И.И. [Фото, 2 стр.]"
    contacts = "звони +7 999 123-45-67, почта student@mai.ru, t.me/hacker, @spammer"
    masked = mask_contacts(f"{text} {contacts}")
    checks = [
        ("[скрыто]" in masked, "контакты не замаскированы"),
        ("999" not in masked, "телефон остался в тексте"),
        ("student@" not in masked, "e-mail остался в тексте"),
        ("hacker" not in masked, "t.me-ссылка осталась"),
        ("@spammer" not in masked, "@ник остался"),
        ("Иванов И.И." in masked, "ФИО преподавателя/автора затёрто зря"),
        ("[Фото, 2 стр.]" in masked, "маркер [Фото…] затёрт"),
    ]
    ok = True
    for passed, message in checks:
        if not passed:
            print(f"FAIL pii: {message}")
            ok = False
    return ok


def check_dedup_helpers() -> bool:
    """Слой 3: dHash стабилен, Хэмминг 0 у копии, спам ловится."""
    data = _jpeg((400, 500), (10, 200, 30))
    first = ugc_dedup.dhash_from_bytes(data)
    second = ugc_dedup.dhash_from_bytes(data)
    if first is None or first != second:
        print("FAIL dhash: отпечаток одного и того же фото различается")
        return False
    if ugc_dedup.hamming_distance(first, second) != 0:
        print("FAIL dhash: расстояние копии не 0")
        return False
    if not ugc_dedup.looks_empty(b"   \n\t"):
        print("FAIL trash: пустой файл не отброшен")
        return False
    if ugc_dedup.spam_reason("Казино 1xbet промокод", "") is None:
        print("FAIL spam: реклама казино не поймана")
        return False
    if ugc_dedup.spam_reason("Лабораторная работа 3", "Отчёт по физике") is not None:
        print("FAIL spam: нормальный учебный заголовок помечен как спам")
        return False
    if len(ugc_dedup.phash_hex(first)) != 16:
        print("FAIL dhash: hex-представление не 16 символов")
        return False
    return True


def main() -> int:
    results = {
        "rate_limit_window": check_rate_limit_window(),
        "rate_limit_day": check_rate_limit_day(),
        "magic_bytes": check_magic_bytes(),
        "zip_bomb": check_zip_bomb(),
        "image_bounds": check_image_bounds(),
        "photo_pipeline": check_photo_pipeline(),
        "pii_filter": check_pii_filter(),
        "dedup_helpers": check_dedup_helpers(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
