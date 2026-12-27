"""Хеширование (SHA-256 + 64-битный dHash) и типы блокировки `takedown_hashes`."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from PIL import Image

from .. import ugc_dedup

TAKEDOWN_BLOCK_DETAIL = (
    "Материал заблокирован по требованию правообладателя или правилам площадки."
)
TAKEDOWN_BLOCK_CODE = "takedown_blocked"
MAX_DHASH_BYTES = 30 * 1024 * 1024
IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"})
Image.MAX_IMAGE_PIXELS = 50_000_000

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DHASH_RE = re.compile(r"^[0-9a-f]{16}$")
_BMP_MAGIC = b"BM"
_TIFF_MAGIC = (b"II*\x00", b"MM\x00*")
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True, slots=True)
class TakedownMatch:
    matched: bool
    match_type: Literal["sha256", "dhash"] | None = None
    record_id: int | None = None
    reason: str | None = None
    distance: int | None = None


class TakedownBlockedError(Exception):
    """Загружаемый файл совпал с реестром `takedown_hashes` (отдаётся как HTTP 451)."""

    def __init__(
        self,
        match: TakedownMatch,
        *,
        detail: str = TAKEDOWN_BLOCK_DETAIL,
        code: str = TAKEDOWN_BLOCK_CODE,
    ) -> None:
        super().__init__(detail)
        self.match = match
        self.detail = detail
        self.code = code


class PayloadHasher:
    """Нормализация и вычисление SHA-256 и визуального dHash для файлов."""

    @staticmethod
    def compute_file_sha256(data: bytes) -> str:
        """Возвращает 64-символьный SHA-256 hex в нижнем регистре."""
        return hashlib.sha256(data or b"").hexdigest()

    @staticmethod
    def normalize_sha256(value: str | None) -> str | None:
        raw = str(value or "").strip().lower()
        if not raw:
            return None
        if not _SHA256_RE.fullmatch(raw):
            raise ValueError("sha256 должен содержать ровно 64 hex-символа")
        return raw

    @staticmethod
    def normalize_dhash(value: str | None) -> str | None:
        raw = str(value or "").strip().lower()
        if not raw:
            return None
        if not _DHASH_RE.fullmatch(raw):
            raise ValueError("dhash должен содержать ровно 16 hex-символов")
        return raw

    @staticmethod
    def try_norm_sha256(value: str | None) -> str | None:
        raw = str(value or "").strip().lower()
        return raw if _SHA256_RE.fullmatch(raw) else None

    @staticmethod
    def try_norm_dhash(value: str | None) -> str | None:
        raw = str(value or "").strip().lower()
        return raw if _DHASH_RE.fullmatch(raw) else None

    @classmethod
    def hamming_distance_hex64(cls, a: str, b: str) -> int:
        """Расстояние Хэмминга между двумя 64-битными hex-строками."""
        norm_a = cls.normalize_dhash(a)
        norm_b = cls.normalize_dhash(b)
        assert norm_a is not None and norm_b is not None
        return ugc_dedup.hamming_distance(int(norm_a, 16), int(norm_b, 16))

    @staticmethod
    def ext_from_name(filename: str | None) -> str:
        name = str(filename or "").strip().lower()
        if "." not in name:
            return ""
        return name.rsplit(".", 1)[-1].strip()

    @classmethod
    def detect_visual_kind(
        cls,
        filename: str | None,
        mime_type: str | None,
        head_bytes: bytes = b"",
    ) -> Literal["pdf", "image"] | None:
        head = head_bytes[:1024] if head_bytes else b""
        ext = cls.ext_from_name(filename)
        mime = str(mime_type or "").split(";", 1)[0].strip().lower()
        if b"%PDF" in head or ext == "pdf" or mime == "application/pdf":
            return "pdf"
        if (
            head.startswith(_PNG_MAGIC)
            or head.startswith(_JPEG_MAGIC)
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or head.startswith(_BMP_MAGIC)
            or head[:4] in _TIFF_MAGIC
        ):
            return "image"
        if ext in IMAGE_EXTS or mime.startswith("image/"):
            return "image"
        return None

    @classmethod
    def is_visual_candidate(
        cls,
        filename: str | None,
        mime_type: str | None,
        head_bytes: bytes = b"",
    ) -> bool:
        """True для поддерживаемых изображений и PDF (где применим `dhash`)."""
        return cls.detect_visual_kind(filename, mime_type, head_bytes) is not None

    @classmethod
    def compute_visual_dhash(
        cls,
        data: bytes,
        filename: str | None = None,
        mime_type: str | None = None,
    ) -> str | None:
        """64-битный dHash (16 hex lowercase) для изображений и 1-й страницы PDF."""
        if not data or len(data) > MAX_DHASH_BYTES:
            return None
        kind = cls.detect_visual_kind(filename, mime_type, data[:1024])
        if kind is None:
            return None
        try:
            if kind == "pdf":
                val = ugc_dedup.dhash_from_pdf_bytes(data)
            else:
                val = ugc_dedup.dhash_from_bytes(data)
        except Exception:  # noqa: BLE001 — fail-open: не роняем проверку из-за битого файла
            return None
        if val is None:
            return None
        return ugc_dedup.phash_hex(val)


compute_file_sha256 = PayloadHasher.compute_file_sha256
normalize_sha256 = PayloadHasher.normalize_sha256
normalize_dhash = PayloadHasher.normalize_dhash
_try_norm_sha256 = PayloadHasher.try_norm_sha256
_try_norm_dhash = PayloadHasher.try_norm_dhash
hamming_distance_hex64 = PayloadHasher.hamming_distance_hex64
_ext_from_name = PayloadHasher.ext_from_name
_detect_visual_kind = PayloadHasher.detect_visual_kind
is_visual_candidate = PayloadHasher.is_visual_candidate
compute_visual_dhash = PayloadHasher.compute_visual_dhash
