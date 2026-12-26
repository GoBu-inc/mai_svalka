"""Слой 2: жёсткая валидация UGC-файлов (magic bytes, размеры, бомбы).

Правила:
* **не доверяем** расширению и `Content-Type` — формат определяется по
  магическим байтам (`%PDF`, ZIP + состав, JPEG/PNG/WebP);
* один файл ≤ `UGC_MAX_FILE_MB` (25 МБ по умолчанию);
* ZIP-бомбы в DOCX/PPTX: ограничение числа записей, суммы распаковки и
  коэффициента сжатия;
* image-бомбы: `Image.MAX_IMAGE_PIXELS` + минимальная сторона фото;
* имя файла санитизируется (path-traversal, управляющие символы, длина).

Модуль намеренно без ML/AI: его можно проверять отдельным процессом
(`python -m tests.test_ugc_layers`).
"""
from __future__ import annotations

import io
import re
import zipfile

from PIL import Image

#: Предохранитель Pillow от «картинки 60000x60000» (PNG-бомбы).
Image.MAX_IMAGE_PIXELS = 50_000_000

KIND_PDF = "pdf"
KIND_DOCX = "docx"
KIND_PPTX = "pptx"
KIND_TXT = "txt"
KIND_IMAGE = "image"

#: Что вообще принимаем от студентов (расширение → формат).
DOC_EXTENSIONS = {
    ".pdf": KIND_PDF,
    ".docx": KIND_DOCX,
    ".pptx": KIND_PPTX,
    ".txt": KIND_TXT,
    ".md": KIND_TXT,
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

MAX_FILENAME_LEN = 120
#: ZIP-бомба: сколько записей и сколько мегабайт распаковки допускаем.
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024
MAX_ZIP_RATIO = 500

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_ZIP_MAGIC = b"PK\x03\x04"
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class UgcRejected(Exception):
    """Загрузка отклонена слоями 2/3/4: статус, причина и текст для пользователя."""

    def __init__(self, status_code: int, detail: str, *, reason: str = "rejected") -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.reason = reason


def safe_filename(name: str | None, *, fallback: str = "material.bin") -> str:
    """Имя файла без пути и управляющих символов (path-traversal запрещён)."""
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    raw = _CONTROL_RE.sub("", raw)
    raw = raw.replace("..", "_").strip(" .")
    if not raw:
        return fallback
    if len(raw) > MAX_FILENAME_LEN:
        stem, dot, tail = raw.rpartition(".")
        if dot and len(tail) <= 8:
            raw = f"{stem[: MAX_FILENAME_LEN - len(tail) - 1]}.{tail}"
        else:
            raw = raw[:MAX_FILENAME_LEN]
    return raw or fallback


def _zip_names(data_or_fileobj) -> list[str]:
    """Состав ZIP с защитой от бомб (DOCX/PPTX приходят именно так)."""
    stream = (
        io.BytesIO(data_or_fileobj)
        if isinstance(data_or_fileobj, (bytes, bytearray))
        else data_or_fileobj
    )
    try:
        if hasattr(stream, "seek"):
            stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise UgcRejected(
            415,
            "Файл повреждён: архив внутри документа не читается.",
            reason="corrupted",
        ) from exc

    if len(infos) > MAX_ZIP_ENTRIES:
        raise UgcRejected(
            413, "Документ слишком сложный (слишком много частей).", reason="zip_bomb"
        )
    total = sum(max(0, int(info.file_size)) for info in infos)
    if total > MAX_ZIP_UNCOMPRESSED:
        raise UgcRejected(
            413, "Документ после распаковки слишком большой.", reason="zip_bomb"
        )
    for info in infos:
        compressed = max(1, int(info.compress_size))
        if int(info.file_size) / compressed > MAX_ZIP_RATIO:
            raise UgcRejected(413, "Документ похож на ZIP-бомбу.", reason="zip_bomb")
    return [info.filename for info in infos]


def detect_kind_from_head(head: bytes, fileobj, filename: str | None = None) -> str | None:
    """Формат по заголовку (и seekable ZIP без загрузки всего файла в RAM)."""
    if not head:
        return None
    sample = head[:1024]
    if b"%PDF" in sample:
        return KIND_PDF
    if sample.startswith(_JPEG_MAGIC) or sample.startswith(_PNG_MAGIC):
        return KIND_IMAGE
    if sample[:4] == b"RIFF" and sample[8:12] == b"WEBP":
        return KIND_IMAGE
    if sample.startswith(_ZIP_MAGIC):
        joined = "\n".join(_zip_names(fileobj))
        if "word/document.xml" in joined:
            return KIND_DOCX
        if "ppt/presentation.xml" in joined:
            return KIND_PPTX
        return None
    ext = _extension(filename or "")
    if ext in (".txt", ".md"):
        if b"\x00" in sample:
            return None
        # Безопасное декодирование на границе 1024-байтного среза UTF-8 (PEN-005).
        for trim in range(4):
            candidate = sample[:-trim] if trim and len(sample) > trim else sample
            if not candidate:
                break
            try:
                candidate.decode("utf-8")
                return KIND_TXT
            except UnicodeDecodeError as exc:
                if exc.start < len(candidate) - 3:
                    break
        try:
            sample.decode("cp1251")
            return KIND_TXT
        except UnicodeDecodeError:
            return None
    return None


def detect_kind(data: bytes, filename: str | None = None) -> str | None:
    """Формат по магическим байтам; `None` — не поддерживаем.

    Расширение используется только как подсказка для TXT/MD (у текста нет
    магии), всё остальное решают байты.
    """
    if not data:
        return None
    head = data[:1024]
    if b"%PDF" in head:
        return KIND_PDF
    if data.startswith(_JPEG_MAGIC) or data.startswith(_PNG_MAGIC):
        return KIND_IMAGE
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return KIND_IMAGE
    if data.startswith(_ZIP_MAGIC):
        joined = "\n".join(_zip_names(data))
        if "word/document.xml" in joined:
            return KIND_DOCX
        if "ppt/presentation.xml" in joined:
            return KIND_PPTX
        return None
    ext = _extension(filename or "")
    if ext in (".txt", ".md"):
        # Текст: нет NUL в первых килобайтах и содержимое декодируется.
        if b"\x00" in head:
            return None
        for encoding in ("utf-8", "cp1251"):
            try:
                head.decode(encoding)
                return KIND_TXT
            except UnicodeDecodeError:
                continue
        return None
    return None


def probe_image(data: bytes) -> tuple[int, int]:
    """Размер картинки; битая/бомба → `UgcRejected`."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
    except Image.DecompressionBombError as exc:
        raise UgcRejected(
            413, "Изображение слишком большое (image-бомба).", reason="image_bomb"
        ) from exc
    except Exception as exc:  # noqa: BLE001 — битые байты
        raise UgcRejected(415, "Файл не похож на изображение.", reason="corrupted") from exc

    if int(width) * int(height) > Image.MAX_IMAGE_PIXELS:
        raise UgcRejected(413, "Изображение слишком большое.", reason="image_bomb")
    return int(width), int(height)


def name_problem(filename: str | None, kind: str) -> str | None:
    """Проверка расширения против реального формата (несовпадение — 415)."""
    ext = _extension(filename or "")
    if kind == KIND_IMAGE:
        if ext in IMAGE_EXTENSIONS:
            return None
        return f"Фото должно быть JPG, PNG или WebP (получено «{ext or 'без расширения'}»)"
    expected = [item for item, value in DOC_EXTENSIONS.items() if value == kind]
    if kind == KIND_TXT:
        return None if ext in (".txt", ".md", "") else "Текстовый файл должен быть .txt или .md"
    return None if ext in expected else f"Расширение не совпадает с содержимым ({kind})"


__all__ = [
    "DOC_EXTENSIONS",
    "IMAGE_EXTENSIONS",
    "KIND_DOCX",
    "KIND_IMAGE",
    "KIND_PDF",
    "KIND_PPTX",
    "KIND_TXT",
    "UgcRejected",
    "detect_kind",
    "detect_kind_from_head",
    "name_problem",
    "probe_image",
    "safe_filename",
]


def _extension(name: str) -> str:
    lowered = str(name or "").strip().lower()
    dot = lowered.rfind(".")
    return lowered[dot:] if dot != -1 else ""
