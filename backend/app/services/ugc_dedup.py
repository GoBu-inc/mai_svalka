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
_ASYNC_FILE_PHASHES_EXISTS: bool | None = None


def clear_file_phashes_cache() -> None:
    """Сбрасывает кэш проверки наличия `material_file_phashes` (тесты / пост-M4)."""
    global _ASYNC_FILE_PHASHES_EXISTS
    _ASYNC_FILE_PHASHES_EXISTS = None


async def has_file_phashes_table_async() -> bool:
    """Pre-tx проверка существования `public.material_file_phashes` на отдельном connect()."""
    global _ASYNC_FILE_PHASHES_EXISTS
    if _ASYNC_FILE_PHASHES_EXISTS is not None:
        return _ASYNC_FILE_PHASHES_EXISTS
    try:
        from ..db import engine as async_engine

        async with async_engine.connect() as conn:
            res = (
                await conn.execute(text("SELECT to_regclass('public.material_file_phashes')"))
            ).first()
            if res is not None:
                _ASYNC_FILE_PHASHES_EXISTS = res[0] is not None
                return _ASYNC_FILE_PHASHES_EXISTS
    except Exception:  # noqa: BLE001
        return False
    return False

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


def dhash_bands(value: int) -> tuple[int, int, int, int, int, int, int]:
    """Разбивает 64-битный dHash на 7 полос (6×9 бит + 1×10 бит = 64 бита).

    По принципу Дирихле, если две 64-битные строки отличаются не более чем в 6
    битах (расстояние Хэмминга `<= 6`), хотя бы одна из 7 полос совпадёт точно.
    Каждое значение находится в `0..1023` и помещается в `SMALLINT`.
    """
    v = int(value) & 0xFFFFFFFFFFFFFFFF
    return (
        (v >> 0) & 0x1FF,
        (v >> 9) & 0x1FF,
        (v >> 18) & 0x1FF,
        (v >> 27) & 0x1FF,
        (v >> 36) & 0x1FF,
        (v >> 45) & 0x1FF,
        (v >> 54) & 0x3FF,
    )


def _norm_variant_cmp(value: str | None) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower().replace("ё", "е"))


async def find_phash_duplicate(
    db: AsyncSession,
    value: int | None,
    *,
    max_distance: int | None = None,
    scan_limit: int | None = None,
    series_key: str | None = None,
    variant_label: str | None = None,
) -> int | None:
    """`material_id` ближайшего опубликованного (`approved`) перцептивного дубля.

    W1-03 (P2-16): материалы в карантине (`pending`/`rejected`) исключаются.
    W5-03 (P2-09 / B-6.3): при `distance <= 6` используется точный поиск по
    7 B-tree индексам `b0..b6` (принцип Дирихле) без линейного `LIMIT 20000`.
    M3 (§3.4): при совпадении `series_key` с ДРУГИМ `variant_label` порог
    ужесточается до `distance <= 2`, чтобы похожие чертежи вариантов не слились в дубль.
    """
    if value is None:
        return None
    distance = max(
        0, int(max_distance if max_distance is not None else settings.ugc_phash_distance)
    )
    target = int(value) & 0xFFFFFFFFFFFFFFFF
    sk_clean = str(series_key or "").strip()
    vl_norm = _norm_variant_cmp(variant_label)
    if distance <= 6:
        b0, b1, b2, b3, b4, b5, b6 = dhash_bands(target)
        rows = (
            await db.execute(
                text(
                    "SELECT mp.material_id, mp.phash, m.series_key, "
                    "       ARRAY(SELECT COALESCE(mf.variant_label, '') "
                    "             FROM material_files mf WHERE mf.material_id = m.id) AS variant_labels "
                    "FROM material_phashes mp "
                    "JOIN materials m ON m.id = mp.material_id "
                    "WHERE m.moderation_status = 'approved' "
                    "  AND (mp.b0 = :b0 OR mp.b1 = :b1 OR mp.b2 = :b2 OR mp.b3 = :b3 "
                    "       OR mp.b4 = :b4 OR mp.b5 = :b5 OR mp.b6 = :b6) "
                    "ORDER BY mp.material_id DESC"
                ),
                {
                    "b0": b0,
                    "b1": b1,
                    "b2": b2,
                    "b3": b3,
                    "b4": b4,
                    "b5": b5,
                    "b6": b6,
                },
            )
        ).all()
    else:
        limit = max(
            100, int(scan_limit if scan_limit is not None else settings.ugc_phash_scan)
        )
        rows = (
            await db.execute(
                text(
                    "SELECT mp.material_id, mp.phash, m.series_key, "
                    "       ARRAY(SELECT COALESCE(mf.variant_label, '') "
                    "             FROM material_files mf WHERE mf.material_id = m.id) AS variant_labels "
                    "FROM material_phashes mp "
                    "JOIN materials m ON m.id = mp.material_id "
                    "WHERE m.moderation_status = 'approved' "
                    "ORDER BY mp.material_id DESC LIMIT :lim"
                ),
                {"lim": limit},
            )
        ).all()
    for row in rows:
        material_id = row[0]
        stored = row[1]
        cand_sk = str(row[2] or "").strip() if len(row) > 2 else ""
        cand_vls = (
            [_norm_variant_cmp(v) for v in (row[3] or []) if _norm_variant_cmp(v)]
            if len(row) > 3
            else []
        )
        try:
            candidate = int(str(stored), 16)
        except (TypeError, ValueError):
            continue
        eff_distance = distance
        if (
            sk_clean
            and cand_sk
            and sk_clean == cand_sk
            and vl_norm
            and cand_vls
            and vl_norm not in cand_vls
        ):
            eff_distance = min(distance, 2)
        if hamming_distance(candidate, target) <= eff_distance:
            return int(material_id)
    return None


async def save_phash(
    db: AsyncSession,
    material_id: int,
    value: int | None,
    *,
    file_id: int | None = None,
) -> None:
    """Сохраняет отпечаток и 7 полос `b0..b6` в `material_phashes` и `material_file_phashes`."""
    if value is None or not material_id:
        return
    has_file_phashes = await has_file_phashes_table_async()
    b0, b1, b2, b3, b4, b5, b6 = dhash_bands(value)
    ph_str = phash_hex(value)
    await db.execute(
        text(
            "INSERT INTO material_phashes (material_id, phash, b0, b1, b2, b3, b4, b5, b6) "
            "VALUES (:mid, :ph, :b0, :b1, :b2, :b3, :b4, :b5, :b6) "
            "ON CONFLICT (material_id) DO NOTHING"
        ),
        {
            "mid": int(material_id),
            "ph": ph_str,
            "b0": b0,
            "b1": b1,
            "b2": b2,
            "b3": b3,
            "b4": b4,
            "b5": b5,
            "b6": b6,
        },
    )
    if has_file_phashes:
        target_fid = int(file_id) if file_id is not None else None
        if target_fid is None:
            row = (
                await db.execute(
                    text(
                        "SELECT id FROM material_files WHERE material_id = :mid "
                        "ORDER BY sort_order ASC, id ASC LIMIT 1"
                    ),
                    {"mid": int(material_id)},
                )
            ).first()
            if row and row[0] is not None:
                target_fid = int(row[0])
        if target_fid is not None:
            await db.execute(
                text(
                    "INSERT INTO material_file_phashes "
                    "(file_id, material_id, phash, b0, b1, b2, b3, b4, b5, b6) "
                    "VALUES (:fid, :mid, :ph, :b0, :b1, :b2, :b3, :b4, :b5, :b6) "
                    "ON CONFLICT (file_id) DO NOTHING"
                ),
                {
                    "fid": target_fid,
                    "mid": int(material_id),
                    "ph": ph_str,
                    "b0": b0,
                    "b1": b1,
                    "b2": b2,
                    "b3": b3,
                    "b4": b4,
                    "b5": b5,
                    "b6": b6,
                },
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
    "clear_file_phashes_cache",
    "dhash_bands",
    "dhash_from_bytes",
    "dhash_from_image",
    "find_phash_duplicate",
    "hamming_distance",
    "has_file_phashes_table_async",
    "looks_empty",
    "phash_hex",
    "save_phash",
    "spam_reason",
]
