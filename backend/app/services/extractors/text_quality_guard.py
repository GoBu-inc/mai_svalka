"""Очистка извлечённого текста и анти-мусорный валидатор (защита от CJK/PUA-дампов)."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common import title_quality as _core_title_quality  # noqa: E402
from .types import KIND_CODE

# PostgreSQL не принимает NUL (0x00) в текстовых параметрах, а реальные PDF МАИ
# содержат такие байты после извлечения текста. Остальные управляющие символы C0
# (кроме \t и \n) тоже вырезаем.
_CONTROL_CHARS = {code: None for code in range(0x20) if code not in (0x09, 0x0A)}

_CHINESE_COURSE_RE = re.compile(r"(?:китайск|chinese|\bhsk\b)", re.IGNORECASE)
_JUNK_BOILERPLATE_GITLAB_RE = re.compile(
    r"add\s+your\s+files[\s\S]{0,400}get\s+started\s+with\s+gitlab",
    re.IGNORECASE,
)
_OSS_LICENSE_RE = re.compile(
    r"(?:permission\s+is\s+hereby\s+granted,\s*free\s+of\s+charge"
    r"|apache\s+license,\s*version\s+2\.0"
    r"|bsd\s+3-clause"
    r"|end\s+user\s+license\s+agreement"
    r"|\bmit\s+license\b)",
    re.IGNORECASE,
)
_EDU_MARKER_RE = re.compile(
    r"(?:лабораторн|лекци|конспект|теорем|задач|уравнен)",
    re.IGNORECASE,
)
_UNBROKEN_RE = re.compile(r"\S{10001,}")


def _fallback_clean_glyph_artifacts(text: str | None) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    raw = raw.replace("/guillemotleft.cyr", "«").replace("/guillemotright.cyr", "»")
    raw = raw.replace("\\linebreak", " ")
    raw = re.sub(r"\\fancyhead(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", raw)
    raw = re.sub(r"\\textit\{([^{}]*)\}", r"\1", raw)
    return raw


def _is_corrupt_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xE000 <= code <= 0xF8FF
        or 0xD800 <= code <= 0xDFFF
        or code == 0xFFFD
    )


def _sample_text(text: str) -> str:
    chunk = 65_536
    if len(text) <= chunk * 3:
        return text
    mid = max(0, (len(text) - chunk) // 2)
    return text[:chunk] + "\n" + text[mid : mid + chunk] + "\n" + text[-chunk:]


def _fallback_is_junk_text_content(
    text: str | None,
    *,
    discipline: str = "",
    title: str = "",
    filename: str = "",
) -> tuple[bool, str]:
    raw = str(text or "")
    if not raw:
        return False, ""
    sample = _sample_text(raw)
    meta = f"{discipline} {title} {filename}"
    if len(sample) >= 500 and not _CHINESE_COURSE_RE.search(meta):
        bad = sum(1 for ch in sample if _is_corrupt_char(ch))
        if bad / len(sample) > 0.15:
            return True, "cjk_corrupt_binary"
    is_nb = filename.lower().endswith(".ipynb")
    if not is_nb:
        for m in _UNBROKEN_RE.finditer(sample):
            frag = m.group(0)
            if "data:image/" not in frag and ";base64," not in frag:
                return True, "giant_unbroken_line"
    if _JUNK_BOILERPLATE_GITLAB_RE.search(sample):
        return True, "junk_boilerplate"
    if _OSS_LICENSE_RE.search(sample) and not _EDU_MARKER_RE.search(sample):
        return True, "junk_boilerplate"
    return False, ""


def clean_extracted_text(text: str, *, kind: str | None = None) -> str:
    """Убирает NUL/C0, Type1/LaTeX-артефакты, склеенные слова «ОдинДва» и лишние пробелы.

    Для `kind == KIND_CODE` сохраняет отступы и переводы строк без схлопывания:
    удаляются только NUL/C0-символы (кроме `\\t` и `\\n`) и хвостовые пробелы в строках.
    """
    if not text:
        return ""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    text = text.translate(_CONTROL_CHARS)
    if kind == KIND_CODE:
        return "\n".join(line.rstrip(" ") for line in text.split("\n"))
    cleaner = getattr(
        _core_title_quality, "clean_glyph_artifacts", _fallback_clean_glyph_artifacts
    )
    text = text.replace("\u00a0", " ").replace("\u00ad", "")
    text = cleaner(text)
    # «ФизикаМеханика» → «Физика Механика» (частый артефакт PDF-извлечения).
    text = re.sub(r"([а-я])([А-Я])", r"\1 \2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def validate_extracted_text(
    text: str,
    *,
    discipline: str = "",
    title: str = "",
    filename: str = "",
) -> tuple[bool, str]:
    """Проверяет извлечённый текст на мусор/битую кодировку (`True` = мусор)."""
    checker = getattr(
        _core_title_quality, "is_junk_text_content", _fallback_is_junk_text_content
    )
    return checker(text, discipline=discipline, title=title, filename=filename)
