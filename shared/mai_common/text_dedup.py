"""Чистый stdlib-модуль текстовой дедупликации (SHA-256 + 64-битный SimHash, W2-04)."""
from __future__ import annotations

import hashlib
import re
import unicodedata

_VISION_TAIL_RE = re.compile(r"\n*\s*\[DeepSeek\s+Vision\].*$", re.IGNORECASE | re.DOTALL)
_FIRST_PAGE_HEADER_RE = re.compile(r"---\s*Страница\s+1\s*---", re.IGNORECASE)
_PAGE_MARKER_RE = re.compile(r"---\s*Страница\s+\d+\s*---", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-zа-я0-9]+", re.IGNORECASE)
_MULTI_SPACE_RE = re.compile(r"\s+")


def strip_material_service_text(content_text: str | None) -> str:
    """Снимает служебный хвост Vision и маркеры страниц перед сравнением текстов."""
    s = unicodedata.normalize("NFKC", str(content_text or ""))
    if not s:
        return ""
    s = _VISION_TAIL_RE.sub("", s)
    m = _FIRST_PAGE_HEADER_RE.search(s)
    if m and m.start() < 600:
        s = s[m.end() :]
    s = _PAGE_MARKER_RE.sub(" ", s)
    s = s.casefold().replace("ё", "е")
    s = _NON_ALNUM_RE.sub(" ", s)
    return _MULTI_SPACE_RE.sub(" ", s).strip()


def normalized_text_sha256(text: str | None) -> str:
    """SHA-256 очищенного текста (без Vision-хвоста, шапок страниц и пунктуации)."""
    cleaned = strip_material_service_text(text)
    return hashlib.sha256(cleaned.encode("utf-8", "ignore")).hexdigest()


def text_simhash64(text: str | None, *, shingle_size: int = 3) -> int:
    """64-битный SimHash по n-граммам слов очищенного текста."""
    cleaned = strip_material_service_text(text)
    if not cleaned:
        return 0
    tokens = cleaned.split()
    if len(tokens) >= shingle_size:
        features = [
            " ".join(tokens[i : i + shingle_size])
            for i in range(len(tokens) - shingle_size + 1)
        ]
    else:
        features = tokens

    weights = [0] * 64
    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8", "ignore"), digest_size=8).digest()
        h = int.from_bytes(digest, "big", signed=False)
        for bit in range(64):
            if (h >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1

    out = 0
    for bit, w in enumerate(weights):
        if w > 0:
            out |= 1 << bit
    return out


def simhash_hamming(left: int, right: int) -> int:
    """Расстояние Хэмминга между двумя 64-битными SimHash."""
    return int((left ^ right) & 0xFFFFFFFFFFFFFFFF).bit_count()


__all__ = [
    "normalized_text_sha256",
    "simhash_hamming",
    "strip_material_service_text",
    "text_simhash64",
]
