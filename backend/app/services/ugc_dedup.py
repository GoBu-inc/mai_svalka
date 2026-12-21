"""Слой 3: дедупликация и антимусор ДО сохранения в MinIO.

Три проверки:
1. **sha256/md5** уже есть в `material_files.file_hash` (сервис
   `materials_service.find_duplicate_file` / `find_duplicate_file_with_status`) —
   пайплайн использует его напрямую;
2. **перцептивный dHash** (64 бита, порог Хэмминга 6) — ловит пережатое в
   Telegram/WhatsApp фото, которое sha256 не видит. Отпечатки лежат в
   `material_phashes` (общая БД, в отличие от JSON-индекса `scraper`);
   поиск дубля учитывает строго `moderation_status = 'approved'` (P2-16);
3. **антимусор**: пустые файлы, картинки ниже порога разрешения (слой 2) и
   спам-текст (казино/ставки/«заработок»/бессмысленный флуд).

Модуль без ML: чистые функции + SQL, проверяется отдельным процессом.
"""
from __future__ import annotations

import io
import re

from PIL import Image, ImageOps
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings

DEFAULT_MAX_DISTANCE = 6
DEFAULT_SCAN_LIMIT = 20_000

#: Стоп-слова рекламы/спама. Проверяются по границам слов, регистр не важен.
SPAM_WORDS = (
    "казино",
    "casino",
    "ставки",
    "букмекер",
    "1xbet",
    "vulkan",
    "вулкан",
    "заработок",
    "заработать",
    "крипт",
    "криптовалют",
    "инвестиц",
    "быстрые деньги",
    "подработка",
    "порно",
    "viagra",
    "виагра",
    "похуде",
    "джекпот",
    "лотерея",
    "промокод",
)
_SPAM_RE = re.compile(
    r"(?<![а-яёa-z])(" + "|".join(re.escape(word) for word in SPAM_WORDS) + r")",
    re.IGNORECASE,
)
#: «Бессмысленный флуд»: одна и та же буква/слово много раз подряд.
_FLOOD_RE = re.compile(r"(.)\1{11,}", re.IGNORECASE)
_REPEAT_WORD_RE = re.compile(r"\b(\w{2,12})(?:\s+\1){5,}\b", re.IGNORECASE)


# --- dHash -------------------------------------------------------------------


def dhash_from_image(image: Image.Image, hash_size: int = 8) -> int:
    """64-битный difference hash: сравнение соседних пикселей строки 9×8."""
    prepared = ImageOps.exif_transpose(image)
    if prepared.mode != "L":
        prepared = prepared.convert("L")
    prepared = prepared.resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    try:
        # Pillow ≥12: `getdata()` deprecated, новый API отдаёт плоский список.
        pixels = list(prepared.get_flattened_data())  # type: ignore[attr-defined]
    except AttributeError:
        pixels = list(prepared.getdata())
    value = 0
    bit = 0
    width = hash_size + 1
    for row in range(hash_size):
        offset = row * width
        for column in range(hash_size):
            if pixels[offset + column] > pixels[offset + column + 1]:
                value |= 1 << bit
            bit += 1
    return value


def dhash_from_bytes(data: bytes, hash_size: int = 8) -> int | None:
    """dHash изображения из байтов; `None` — битая картинка."""
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            return dhash_from_image(image, hash_size=hash_size)
    except Exception:  # noqa: BLE001 — битая картинка не должна ронять загрузку
        return None


def dhash_from_pdf_bytes(data: bytes, hash_size: int = 8, dpi: int = 100) -> int | None:
    """dHash первой страницы PDF через PyMuPDF (100 DPI grayscale, с очисткой кэша)."""
    if not data:
        return None
    doc = None
    pix = None
    try:
        import pymupdf  # ленивый импорт — не тянуть fitz на CI без PyMuPDF

        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.page_count <= 0:
            return None
        page = doc.load_page(0)
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        img = Image.frombytes("L", [pix.width, pix.height], pix.samples)
        return dhash_from_image(img, hash_size=hash_size)
    except Exception:  # noqa: BLE001 — битый PDF не должен ронять загрузку/бэкфилл
        return None
    finally:
        pix = None
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        try:
            import pymupdf

            pymupdf.TOOLS.store_shrink(100)
        except Exception:
            pass


def hamming_distance(left: int, right: int) -> int:
    """Число различающихся бит (popcount XOR)."""
    return int((int(left) ^ int(right)).bit_count())


def phash_hex(value: int) -> str:
    """64-битный hash → 16 hex-символов для колонки `material_phashes.phash`."""
    return f"{int(value) & 0xFFFFFFFFFFFFFFFF:016x}"


async def find_phash_duplicate(
    db: AsyncSession,
    value: int | None,
    *,
    max_distance: int | None = None,
    scan_limit: int | None = None,
) -> int | None:
    """`material_id` ближайшего опубликованного (`approved`) перцептивного дубля.

    W1-03 (P2-16): материалы в карантине (`pending`/`rejected`) исключаются,
    чтобы публичный ответ `status="duplicate"` не раскрывал скрытый ID.
    """
    if value is None:
        return None
    distance = max(
        0, int(max_distance if max_distance is not None else settings.ugc_phash_distance)
    )
    limit = max(
        100, int(scan_limit if scan_limit is not None else settings.ugc_phash_scan)
    )
    rows = (
        await db.execute(
            text(
                "SELECT mp.material_id, mp.phash "
                "FROM material_phashes mp "
                "JOIN materials m ON m.id = mp.material_id "
                "WHERE m.moderation_status = 'approved' "
                "ORDER BY mp.material_id DESC LIMIT :lim"
            ),
            {"lim": limit},
        )
    ).all()
    target = int(value) & 0xFFFFFFFFFFFFFFFF
    for material_id, stored in rows:
        try:
            candidate = int(str(stored), 16)
        except (TypeError, ValueError):
            continue
        if hamming_distance(candidate, target) <= distance:
            return int(material_id)
    return None


async def save_phash(db: AsyncSession, material_id: int, value: int | None) -> None:
    """Сохраняет отпечаток материала (идемпотентно, без 500 при гонке)."""
    if value is None or not material_id:
        return
    await db.execute(
        text(
            "INSERT INTO material_phashes (material_id, phash) VALUES (:mid, :ph) "
            "ON CONFLICT (material_id) DO NOTHING"
        ),
        {"mid": int(material_id), "ph": phash_hex(value)},
    )


# --- антимусор ----------------------------------------------------------------


def spam_reason(title: str, description: str = "") -> str | None:
    """Причина отказа, если текст — реклама/флуд; иначе `None`."""
    joined = f"{title or ''} {description or ''}".strip()
    if not joined:
        return None
    if _SPAM_RE.search(joined):
        return "Похоже на рекламу/спам — такие материалы не публикуются."
    if _FLOOD_RE.search(joined) or _REPEAT_WORD_RE.search(joined):
        return "Похоже на бессмысленный флуд — опишите материал нормально."
    return None


def looks_empty(data: bytes, *, min_bytes: int = 256) -> bool:
    """Пустой/почти пустой файл (0 байт, только пробелы) — мусор."""
    if not data or len(data) < min_bytes:
        return True
    return not data.strip(b" \t\r\n\x00")


__all__ = [
    "DEFAULT_MAX_DISTANCE",
    "DEFAULT_SCAN_LIMIT",
    "SPAM_WORDS",
    "dhash_from_bytes",
    "dhash_from_image",
    "find_phash_duplicate",
    "hamming_distance",
    "looks_empty",
    "phash_hex",
    "save_phash",
    "spam_reason",
]
