"""Лёгкие утилиты для учебных изображений и фото-конспектов (без ML).

Модуль используется всеми тремя источниками (`sync-tg-mai`, `sync-github-mai`,
`harvest-materials`), поэтому здесь только Pillow: нормализация страницы,
проверка разрешения, EXIF-поворот, естественная сортировка имён и dHash.

Никаких torch/onnx/easyocr — `scraper` обязан оставаться лёгким (512 MiB).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from PIL import Image, ImageOps

#: Расширения изображений-материалов (без svg/gif/ico: это иконки/анимация).
IMAGE_EXT: tuple[str, ...] = (
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
)

#: MIME по расширению — для ingest и проверки Content-Type.
IMAGE_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}

#: Минимальное разрешение «учебной» фотографии: мелкие превью/аватарки/иконки
#: (обычно 32–200 px по короткой стороне) отсекаются.
MIN_IMAGE_SIDE = 350
#: Слишком вытянутые картинки — это баннеры/разделители, а не страница конспекта.
MAX_ASPECT_RATIO = 6.0
#: Верхний предел пикселей на страницу: защита RAM при декодировании.
MAX_IMAGE_PIXELS = 40_000_000

_NATURAL_RE = re.compile(r"(\d+)")
_UNINFORMATIVE_NAME_RE = re.compile(
    r"^(?:img|image|dsc|dscn|photo|picture|scan|scanned|p|pic)[\s_\-.]*\d{1,6}$",
    re.IGNORECASE,
)


def image_extension(name: str | None) -> str:
    """Расширение изображения в нижнем регистре (с точкой) или пустая строка."""
    base = str(name or "").strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." not in base:
        return ""
    ext = "." + base.rsplit(".", 1)[-1].lower()
    return ext if ext in IMAGE_EXT else ""


def is_image_name(name: str | None) -> bool:
    """Имя файла похоже на изображение (по расширению)."""
    return bool(image_extension(name))


def mime_for_image(name: str) -> str:
    """MIME изображения по расширению (по умолчанию `image/jpeg`)."""
    return IMAGE_MIME.get(image_extension(name), "image/jpeg")


def sniff_image_ext(data: bytes | None) -> str:
    """Расширение изображения по магическим байтам ("" — не изображение)."""
    if not data:
        return ""
    head = bytes(data[:16])
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"BM"):
        return ".bmp"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return ".tif"
    return ""


def _exif_datetime(image: Image.Image) -> datetime | None:
    """Дата съёмки из EXIF (`DateTimeOriginal`, запасной `DateTime`)."""
    try:
        exif = image.getexif()
    except Exception:  # noqa: BLE001 — битый EXIF не должен ломать сбор
        return None
    if not exif:
        return None
    for tag in (36867, 306):  # DateTimeOriginal, DateTime
        raw = exif.get(tag)
        if not raw:
            continue
        try:
            return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


@dataclass(slots=True)
class ImageInfo:
    """Метаданные страницы: размер после EXIF-поворота, дата съёмки, формат."""

    width: int
    height: int
    fmt: str = ""
    exif_date: datetime | None = None

    @property
    def short_side(self) -> int:
        return min(self.width, self.height)

    @property
    def long_side(self) -> int:
        return max(self.width, self.height)

    @property
    def aspect(self) -> float:
        if not self.short_side:
            return 0.0
        return self.long_side / self.short_side


def probe_image(data: bytes | None) -> ImageInfo | None:
    """Размер/EXIF/формат изображения; None — не изображение или битый файл."""
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            info = ImageInfo(
                width=int(image.width),
                height=int(image.height),
                fmt=str(image.format or ""),
            )
            info.exif_date = _exif_datetime(image)
            try:
                prepared = ImageOps.exif_transpose(image)
            except Exception:  # noqa: BLE001 — битая ориентация
                prepared = image
            if prepared is not image:
                info.width, info.height = int(prepared.width), int(prepared.height)
            return info
    except Exception:  # noqa: BLE001 — битый/неизображение
        return None


def image_problem(
    data: bytes | None,
    *,
    min_side: int = MIN_IMAGE_SIDE,
    max_aspect: float = MAX_ASPECT_RATIO,
) -> tuple[ImageInfo | None, str]:
    """`(инфо, причина отказа)`: пустая причина — изображение годится как страница.

    Слишком маленькие картинки (аватарки, иконки, превью) и вытянутые полоски
    (баннеры/разделители вёрстки) отбрасываются. Рукописные конспекты, схемы и
    билеты имеют нормальные пропорции и проходят.
    """
    info = probe_image(data)
    if info is None:
        return None, "not_an_image"
    if info.short_side < max(1, int(min_side)):
        return info, f"tiny_image:{info.width}x{info.height}"
    if max_aspect > 0 and info.aspect > max_aspect:
        return info, f"banner_aspect:{info.aspect:.1f}"
    if info.width * info.height > MAX_IMAGE_PIXELS:
        return info, "image_too_large"
    return info, ""


def normalize_image(
    data: bytes,
    *,
    max_side: int = 1600,
    quality: int = 80,
) -> bytes:
    """EXIF-поворот, RGB и даунскейл → JPEG (одна страница за раз, экономия RAM)."""
    with Image.open(io.BytesIO(data)) as image:
        prepared = ImageOps.exif_transpose(image)
        if prepared.mode not in ("RGB", "L"):
            prepared = prepared.convert("RGB")
        if max_side and max(prepared.size) > max_side:
            prepared.thumbnail((max_side, max_side))
        output = io.BytesIO()
        prepared.save(output, format="JPEG", quality=quality, optimize=False, progressive=False)
        return output.getvalue()


def natural_key(value: str) -> tuple[Any, ...]:
    """Ключ естественной сортировки: `1.jpg, 2.jpg, 10.jpg` (а не 1,10,2)."""
    parts = _NATURAL_RE.split(str(value or "").lower())
    key: list[Any] = []
    for index, part in enumerate(parts):
        if not part:
            continue
        if index % 2:
            key.append((0, int(part), ""))
        else:
            key.append((1, 0, part))
    return tuple(key)


def uninformative_name(path: str) -> bool:
    """Имя вида `IMG_1234.jpg`/`scan 01.png`: порядок лучше брать по EXIF."""
    stem = str(path or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in stem:
        stem = stem[: stem.rfind(".")]
    return bool(_UNINFORMATIVE_NAME_RE.match(stem.strip())) or stem.strip().isdigit()


def order_image_items(
    items: Iterable[tuple[str, datetime | None]],
    *,
    prefer_exif: bool = True,
) -> list[str]:
    """Порядок страниц: EXIF-даты для безымянных фото, иначе естественные имена.

    Линейную последовательность (альбом, подряд идущие сообщения) источники
    передают уже отсортированной; функция сохраняет её без рискованных
    перестановок, если имена осмысленные или дат нет.
    """
    rows = [(str(path), date) for path, date in items]
    if not rows:
        return []
    if prefer_exif:
        dated = [(path, date) for path, date in rows if isinstance(date, datetime)]
        names_uninformative = all(uninformative_name(path) for path, _ in rows)
        if len(dated) == len(rows) and names_uninformative:
            dated.sort(key=lambda row: (row[1], natural_key(row[0])))
            return [path for path, _ in dated]
    return [path for path, _ in sorted(rows, key=lambda row: natural_key(row[0]))]


__all__ = [
    "IMAGE_EXT",
    "IMAGE_MIME",
    "MAX_ASPECT_RATIO",
    "MAX_IMAGE_PIXELS",
    "MIN_IMAGE_SIDE",
    "ImageInfo",
    "image_extension",
    "image_problem",
    "is_image_name",
    "mime_for_image",
    "natural_key",
    "normalize_image",
    "order_image_items",
    "probe_image",
    "sniff_image_ext",
    "uninformative_name",
]
