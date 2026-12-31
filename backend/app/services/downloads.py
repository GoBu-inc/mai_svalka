"""Заголовки скачивания файлов: RFC 6266 + человекочитаемые безопасные имена (W2-02a).

Модуль чистый (никаких FastAPI/SQLAlchemy), чтобы его можно было проверять
отдельным процессом без поднятия приложения и без torch.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.privacy_core import (  # noqa: E402
    REDACTED,
    _ANY_URL_RE,
    _PERSON_FULL_RE,
    _PERSON_INITIALS_RE,
    _mask_group_codes,
    _mask_links_and_contacts,
    is_anonymous_material,
    mask_local_paths,
    mask_secrets,
    sanitize_title,
)
from mai_common.privacy_core.names_dict import (  # noqa: E402
    _is_likely_anthroponym,
    _mask_two_word_and_camel,
    _replace_person_full,
    _replace_person_initials,
)
from mai_common.privacy_core.patterns import (  # noqa: E402
    _GROUP_SHORT_TITLE_RE,
    _KNOWN_LEAKED_SURNAMES_RE,
    _STUDENT_CONTEXT_RE,
)
from mai_common.privacy_core.title_sanitizer import _cleanup_title_punctuation  # noqa: E402
from mai_common.title_quality import clean_glyph_artifacts  # noqa: E402

#: Транслитерация для `filename="..."`: старые клиенты (curl, IE, некоторые
#: мобильные WebView) не понимают `filename*=UTF-8''…` и показывают «кракозябры».
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "і": "i", "ї": "i", "є": "e", "ґ": "g",
}
_FALLBACK = "download.bin"
_SAFE_ASCII = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._- ")

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FS_BAD_RE = re.compile(r'[\\/<>:"|?*]+')
_LEGACY_TITLE_TAG_RE = re.compile(
    r"\s*\[(?:фото|скан)(?:\s*,\s*[^\]]*)?\]\s*$", re.IGNORECASE
)
_LEGACY_FORMAT_TAG_RE = re.compile(
    r"\s*\((?:pdf|docx?|pptx?|xlsx?|md|txt|ipynb|tex|zip|rar|7z|djvu)\)\s*$",
    re.IGNORECASE,
)
_EXT_ALLOWED_RE = re.compile(r"^[a-z0-9]{1,8}$")

_TYPE_LABELS: dict[str, str] = {
    "lecture": "Лекция",
    "lab": "Лабораторная",
    "test": "Контрольная",
    "exam": "Экзамен",
    "report": "Отчёт",
    "homework": "ДЗ",
    "coursework": "Курсовая",
    "other": "Материал",
}

_WINDOWS_RESERVED = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_MIME_TO_EXT: dict[str, str] = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "application/x-ipynb+json": "ipynb",
    "application/x-tex": "tex",
    "text/x-tex": "tex",
    "text/markdown": "md",
    "text/plain": "txt",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
    "application/zip": "zip",
    "text/x-python": "py",
    "text/x-c": "c",
    "text/x-chdr": "h",
    "text/x-csrc": "c",
    "text/x-c++": "cpp",
    "text/x-c++hdr": "hpp",
    "text/x-c++src": "cpp",
    "text/x-java-source": "java",
    "text/javascript": "js",
    "application/javascript": "js",
    "text/jsx": "jsx",
    "text/typescript": "ts",
    "application/typescript": "ts",
    "text/tsx": "tsx",
    "text/x-go": "go",
    "text/x-rust": "rs",
    "text/rust": "rs",
    "application/x-rust": "rs",
    "text/x-kotlin": "kt",
    "text/x-csharp": "cs",
    "text/x-matlab": "m",
    "text/x-sql": "sql",
    "application/sql": "sql",
    "text/x-shellscript": "sh",
    "application/x-sh": "sh",
    "application/x-rar-compressed": "rar",
    "application/vnd.rar": "rar",
    "application/x-7z-compressed": "7z",
}

_ALLOWED_EXTENSIONS = frozenset(
    {
        "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt",
        "ipynb", "tex", "md", "txt", "rst", "markdown",
        "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff",
        "py", "c", "cpp", "cc", "cxx", "h", "hpp", "hh", "hxx",
        "java", "js", "jsx", "ts", "tsx", "go", "rs", "sql", "m", "kt", "cs", "sh",
        "zip", "rar", "7z", "djvu", "bin",
    }
)

_SAME_FAMILY_EXTS = frozenset(
    {
        ("jpg", "jpeg"),
        ("tiff", "tif"),
        ("cpp", "hpp"),
        ("cpp", "hh"),
        ("cpp", "h"),
        ("cpp", "cc"),
        ("cpp", "cxx"),
        ("cpp", "hxx"),
        ("c", "h"),
        ("h", "hpp"),
        ("h", "hh"),
        ("ts", "tsx"),
        ("js", "jsx"),
    }
)


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _strip_legacy_markers(title: str) -> str:
    value = str(title or "").strip()
    for _ in range(3):
        updated = _LEGACY_TITLE_TAG_RE.sub("", value).strip()
        updated = _LEGACY_FORMAT_TAG_RE.sub("", updated).strip()
        if updated == value:
            break
        value = updated
    return value


def _sanitize_fs_component(value: str, *, max_len: int = 100) -> str:
    cleaned = _CTRL_RE.sub(" ", str(value or ""))
    cleaned = cleaned.replace("..", " ")
    cleaned = _FS_BAD_RE.sub(" ", cleaned)
    cleaned = re.sub(r'["\'`]+', "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-\t")
    if len(cleaned) > max_len:
        cut = cleaned[:max_len]
        if " " in cut[max(10, max_len - 25) :]:
            cut = cut.rsplit(" ", 1)[0]
        cleaned = cut.strip(" ._-\t")
    return cleaned


def _resolve_ext(file_record: Any) -> str:
    orig_ext = re.sub(r"[^a-z0-9]", "", str(_attr(file_record, "original_ext") or "").lower())
    mime_raw = str(_attr(file_record, "mime_type") or "").split(";")[0].strip().lower()
    mime_ext = _MIME_TO_EXT.get(mime_raw, "")
    raw_name = str(_attr(file_record, "filename") or "").strip()
    fn_ext = ""
    if "." in raw_name:
        tail = raw_name.rsplit(".", 1)[-1].lower()
        tail = re.sub(r"[^a-z0-9]", "", tail)
        if _EXT_ALLOWED_RE.match(tail) and tail in _ALLOWED_EXTENSIONS:
            fn_ext = tail

    # При явном MIME (не octet-stream) доверяем ему, если расширение конфликтует
    if mime_ext and mime_raw != "application/octet-stream":
        if orig_ext in _ALLOWED_EXTENSIONS and orig_ext == mime_ext:
            return orig_ext
        if fn_ext in _ALLOWED_EXTENSIONS and fn_ext == mime_ext:
            return fn_ext
        if (mime_ext, orig_ext) in _SAME_FAMILY_EXTS:
            return orig_ext
        if (mime_ext, fn_ext) in _SAME_FAMILY_EXTS:
            return fn_ext
        # Для исходного кода/tex/ipynb MIME часто text/plain — не затираем расширение
        if mime_raw == "text/plain" and orig_ext in _ALLOWED_EXTENSIONS:
            return orig_ext
        if mime_raw == "text/plain" and fn_ext in _ALLOWED_EXTENSIONS:
            return fn_ext
        return mime_ext

    if orig_ext and _EXT_ALLOWED_RE.match(orig_ext) and orig_ext in _ALLOWED_EXTENSIONS:
        return orig_ext
    if fn_ext:
        return fn_ext
    return "bin"


_LEADING_PREP_RE = re.compile(
    r"^(?:и|или|а|но|к|по|в|во|с|со|о|об|от|до|на|для|при)\s+",
    re.IGNORECASE,
)


def _safe_teacher_index() -> Any:
    try:
        from .teacher_name_index import get_teacher_name_index  # noqa: PLC0415

        return get_teacher_name_index()
    except Exception:  # noqa: BLE001
        return None


def _strip_explicit_pii_only(raw_title: str, *, teacher_index: Any = None) -> str:
    """Очищает заголовок только от явных ФИО, групп, ссылок, путей и секретов."""
    t_idx = teacher_index if teacher_index is not None else _safe_teacher_index()
    val = _ANY_URL_RE.sub(" ", raw_title)
    val = mask_secrets(mask_local_paths(_mask_links_and_contacts(val)))
    val = _mask_group_codes(val)
    val = _GROUP_SHORT_TITLE_RE.sub(" ", val)
    val = _PERSON_FULL_RE.sub(
        lambda m: (
            " "
            if _replace_person_full(
                m, protected_teachers=t_idx, has_student_ctx=False, full_line=val
            )
            == REDACTED
            else m.group(0)
        ),
        val,
    )
    val = _PERSON_INITIALS_RE.sub(
        lambda m: _replace_person_initials(
            m,
            has_student_ctx=False,
            replacement=" ",
            protected_teachers=t_idx,
            full_line=val,
        ),
        val,
    )
    val = _mask_two_word_and_camel(
        val, protected_teachers=t_idx, has_student_ctx=False
    ).replace(REDACTED, " ")
    return _cleanup_title_punctuation(val)[:200]


def _safe_download_title(raw_title: str) -> str:
    cleaned = clean_glyph_artifacts(raw_title)
    if not cleaned:
        return ""
    sanitized = sanitize_title(cleaned)
    m_first = re.match(r"^\s*([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]{1,30})", cleaned)
    first_word = m_first.group(1) if m_first else ""
    first_dropped = bool(
        first_word
        and sanitized
        and not sanitized.lower().startswith(first_word.lower())
        and not _is_likely_anthroponym(first_word)
        and not _KNOWN_LEAKED_SURNAMES_RE.fullmatch(first_word)
    )
    if sanitized and (
        sanitized[:1].islower() or _LEADING_PREP_RE.match(sanitized) or first_dropped
    ):
        restored = _strip_explicit_pii_only(cleaned)
        if restored and not restored[:1].islower():
            return restored
    return sanitized


def build_public_download_filename(material: Any, file_record: Any) -> tuple[str, str]:
    """Единое безопасное человекочитаемое имя для API, `Content-Disposition` и бота.

    Возвращает `(utf8_filename, ext)`. Для `anonymous-source` никогда не использует
    сырой `file_record.filename`.
    """
    material_id = int(_attr(material, "id", 0) or 0)
    raw_title = _strip_legacy_markers(str(_attr(material, "title") or ""))
    tags = list(_attr(material, "tags") or [])
    anonymous = is_anonymous_material(tags)

    base = _safe_download_title(raw_title) if raw_title else ""
    if base.lower() in ("учебный материал", "без названия", "материал"):
        base = ""

    raw_discipline = _strip_legacy_markers(str(_attr(material, "discipline") or ""))
    discipline = sanitize_title(raw_discipline) if raw_discipline else ""
    if discipline.lower() in ("общее", "другое", "учебный материал"):
        discipline = ""

    if not base and not anonymous:
        raw_fn = str(_attr(file_record, "filename") or "").strip()
        if raw_fn:
            stem = raw_fn.rsplit(".", 1)[0] if "." in raw_fn else raw_fn
            base = sanitize_title(stem)

    if base and len(base) < 12 and discipline:
        if discipline.lower() not in base.lower():
            base = f"{discipline} - {base}"

    if not base:
        m_type = str(_attr(material, "type") or "other").strip().lower()
        type_label = _TYPE_LABELS.get(m_type, "Материал")
        base = f"{discipline} - {type_label}_{material_id}" if discipline else f"{type_label}_{material_id}"

    base = _sanitize_fs_component(base, max_len=100)
    if not base:
        base = f"material_{material_id}" if material_id else "material"

    if base.upper() in _WINDOWS_RESERVED or base.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        base = f"{base}_{material_id}" if material_id else f"{base}_file"

    ext = _resolve_ext(file_record)
    raw_variant = str(_attr(file_record, "variant_label") or "").strip()
    if raw_variant:
        safe_variant = _sanitize_fs_component(_strip_explicit_pii_only(raw_variant), max_len=40)
        if ext and ext != "bin" and safe_variant.lower().endswith(f".{ext}"):
            safe_variant = safe_variant[: -(len(ext) + 1)].strip(" ._-\t")
        if safe_variant and safe_variant.lower() not in base.lower():
            base = f"{_sanitize_fs_component(base, max_len=80)} — {safe_variant}"
    return f"{base}.{ext}", ext


def ascii_fallback_filename(filename: str | None) -> str:
    """ASCII-версия имени для параметра `filename=` (без кавычек и переводов строк)."""
    raw = _CTRL_RE.sub(" ", str(filename or "")).strip()
    if not raw:
        return _FALLBACK

    transliterated = "".join(
        _TRANSLIT.get(char, char) for char in raw.lower()
    )
    cleaned = "".join(
        char if char in _SAFE_ASCII else "_" for char in transliterated
    ).strip(" ._")
    cleaned = " ".join(cleaned.split())

    if not cleaned:
        return _FALLBACK
    # Расширение сохраняем, даже если имя целиком не-ASCII.
    if "." not in cleaned and "." in raw:
        ext = raw.rsplit(".", 1)[-1]
        ext = "".join(char for char in ext.lower() if char in _SAFE_ASCII).strip(" .")
        if ext:
            cleaned = f"{cleaned}.{ext}"
    return cleaned[:150] or _FALLBACK


def content_disposition(filename: str | None, *, inline: bool = True) -> str:
    """`Content-Disposition` с `filename*` (UTF-8, проценты) и ASCII-фолбэком.

    Порядок и формат по RFC 6266/5987: `filename=` читают старые клиенты,
    `filename*=` — все современные браузеры (в т.ч. для кириллицы).
    """
    disposition = "inline" if inline else "attachment"
    safe_name = _CTRL_RE.sub("", str(filename or "")).replace('"', "").strip()
    fallback = ascii_fallback_filename(safe_name)
    encoded = quote(safe_name or fallback, safe="")
    return f'{disposition}; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'
