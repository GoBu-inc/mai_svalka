"""Перцептивная дедупликация фотографий (dHash на Pillow, без ML).

Зачем: один и тот же конспект пересылают в 3 чата, пережимают в Telegram
(quality 80 vs 100), скачивают из GitHub и с сайта. `sha256` такие дубли не
ловит, а dHash ловит: у слегка пережатой копии отличается 0–6 бит из 64.

Индекс хранится в JSON (по умолчанию `/app/.state/image_hashes.json`):
* общий для трёх источников — фото, найденное в Telegram, не повторится из GitHub;
* запись атомарная (`tmp` + `os.replace`), лимит записей не даёт файлу расти;
* в памяти — список int: 20 000 сравнений XOR — доли миллисекунды.
"""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

from PIL import Image, ImageOps

DEFAULT_INDEX_PATH = os.getenv("SCRAPER_IMAGE_HASHES", "/app/.state/image_hashes.json")
DEFAULT_MAX_DISTANCE = 6
DEFAULT_MAX_ENTRIES = 20_000


def dhash_from_image(image: Image.Image, hash_size: int = 8) -> int:
    """64-битный difference hash: сравнение соседних пикселей строки 9×8."""
    prepared = ImageOps.exif_transpose(image)
    if prepared.mode != "L":
        prepared = prepared.convert("L")
    prepared = prepared.resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    try:
        # Pillow ≥12: getdata() помечен deprecated, новый API возвращает плоский список.
        pixels = list(prepared.get_flattened_data())  # type: ignore[attr-defined]
    except AttributeError:
        pixels = list(prepared.getdata())
    value = 0
    bit = 0
    width = hash_size + 1
    for row in range(hash_size):
        offset = row * width
        for column in range(hash_size):
            left = pixels[offset + column]
            right = pixels[offset + column + 1]
            if left > right:
                value |= 1 << bit
            bit += 1
    return value


def dhash_from_bytes(data: bytes, hash_size: int = 8) -> int | None:
    """dHash изображения из байтов; None — битый/не изображение."""
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            return dhash_from_image(image, hash_size=hash_size)
    except Exception:  # noqa: BLE001 — битая картинка не должна ронять сбор
        return None


def hamming_distance(left: int, right: int) -> int:
    """Число различающихся бит (popcount XOR)."""
    return int((int(left) ^ int(right)).bit_count())


class PerceptualIndex:
    """Набор dHash'ей с порогом Хэмминга и персистентностью в JSON."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_distance: int = DEFAULT_MAX_DISTANCE,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.path = Path(path) if path else None
        self.max_distance = max(0, int(max_distance))
        self.max_entries = max(100, int(max_entries))
        self._hashes: list[int] = []
        self._dirty = False
        self._load()

    # --- загрузка/сохранение -------------------------------------------------
    def _load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        values = raw.get("hashes") if isinstance(raw, dict) else raw
        if not isinstance(values, list):
            return
        loaded: list[int] = []
        for item in values[-self.max_entries :]:
            try:
                loaded.append(int(str(item), 16))
            except ValueError:
                continue
        self._hashes = loaded

    def save(self, *, force: bool = False) -> None:
        """Атомарная запись индекса (только если были изменения)."""
        if self.path is None or (not self._dirty and not force):
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "hashes": [f"{value:016x}" for value in self._hashes[-self.max_entries :]],
        }
        tmp = Path(f"{self.path}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            self._dirty = False
        except OSError:
            return

    # --- проверка/добавление -------------------------------------------------
    def find(self, value: int | None) -> int | None:
        """Индекс ближайшего дубля (≤ порога) или None."""
        if value is None:
            return None
        target = int(value)
        for index, candidate in enumerate(self._hashes):
            if hamming_distance(candidate, target) <= self.max_distance:
                return index
        return None

    def is_duplicate(self, value: int | None) -> bool:
        return self.find(value) is not None

    def add(self, value: int | None) -> bool:
        """Добавляет hash; False — уже был дубль (не добавлен)."""
        if value is None or self.is_duplicate(value):
            return False
        self._hashes.append(int(value))
        if len(self._hashes) > self.max_entries:
            self._hashes = self._hashes[-self.max_entries :]
        self._dirty = True
        return True

    def add_if_new(self, data: bytes) -> bool:
        """dHash из байтов + добавление; False — дубль/битая картинка."""
        return self.add(dhash_from_bytes(data))

    def __len__(self) -> int:
        return len(self._hashes)


__all__ = [
    "DEFAULT_INDEX_PATH",
    "DEFAULT_MAX_DISTANCE",
    "PerceptualIndex",
    "dhash_from_bytes",
    "dhash_from_image",
    "hamming_distance",
]
