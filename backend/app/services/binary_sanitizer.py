"""Необратимое обезличивание бинарников и генерация WebP-превью (W2-02a, Проект B2).

Модуль живёт строго в `backend`/`worker` (НЕ в `scraper`), не импортирует
`torch` / `sentence_transformers` и безопасно импортируется в лёгком CI:
`pymupdf` (`fitz`) и `pytesseract` загружаются лениво внутри функций.
"""
from __future__ import annotations

import base64
import difflib
import gc
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageOps

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.privacy_core import (  # noqa: E402
    CODE_AT_TOKENS,
    OFFICIAL_DOMAINS,
    REDACTED,
    _ANY_URL_RE,
    _EMAIL_RE,
    _GROUP_ANY_RE,
    _GROUP_SHORT_DETECT_RE,
    _NICK_RE,
    _PHONE_RE,
    _STUDENT_ID_RE,
    _TELEGRAM_RE,
    is_official_domain,
    residual_pii as _core_residual_pii,
    sanitize_text as _core_sanitize_text,
    sanitize_title as _core_sanitize_title,
)

logger = logging.getLogger(__name__)

# --- Лимиты памяти, времени и безопасности ------------------------------------
TEMPFILE_THRESHOLD_BYTES = 10 * 1024 * 1024
MAX_REDACT_PDF_PAGES = 200
MAX_OCR_REDACT_PAGES = 25
OCR_DPI = 200
OCR_MAX_SIDE = 2200
OCR_REDACT_PADDING_PX = 6
SUBPROCESS_TIMEOUT = 60

ZIP_MAX_ENTRIES = 5000
ZIP_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
ZIP_MAX_RATIO = 100

PREVIEW_MAX_PAGES = 3
PREVIEW_DPI = 120
PREVIEW_MAX_WIDTH = 1200
PREVIEW_WEBP_QUALITY = 78

Image.MAX_IMAGE_PIXELS = 50_000_000

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF"

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"})
_CODE_EXTS = frozenset(
    {".py", ".c", ".cpp", ".h", ".hpp", ".java", ".js", ".ts", ".go", ".rs", ".sql", ".m"}
)
_LEGACY_OLE_EXTS = frozenset({".doc", ".ppt", ".xls"})
_MACRO_EXTS = frozenset({".docm", ".xlsm", ".pptm"})
_UNSUPPORTED_BINARY_EXTS = frozenset({".rar", ".7z", ".djvu", ".tar", ".gz", ".tgz", ".bz2", ".xz"})
_TEXT_EXTS = frozenset({".md", ".markdown", ".txt", ".rst"})

_EXT_TO_MIME: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ipynb": "application/x-ipynb+json",
    "tex": "application/x-tex",
    "md": "text/markdown",
    "txt": "text/plain",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "py": "text/x-python",
    "c": "text/x-c",
    "cpp": "text/x-c++",
    "h": "text/x-c",
    "hpp": "text/x-c++",
    "java": "text/x-java-source",
    "js": "text/javascript",
    "ts": "text/typescript",
    "go": "text/x-go",
    "rs": "text/x-rust",
    "sql": "text/x-sql",
    "m": "text/plain",
}

# Локальные пути ОС (Windows/macOS/Linux/WSL/file://)
_LOCAL_PATH_RE = re.compile(
    r"(?:file:///+(?:[A-Za-z]:[/\\])?(?:Users|home|mnt/[a-z]/Users)[/\\][^\s\"'<>)\],;]*"
    r"|[A-Za-z]:[/\\]Users[/\\][^\s\"'<>)\],;]*"
    r"|/mnt/[a-z]/Users/[^\s\"'<>)\],;]*"
    r"|/Users/[^\s\"'<>)\],;]*"
    r"|/home/[^\s\"'<>)\],;]*)",
    re.IGNORECASE,
)

# Дополнительные маркеры студенческих шапок и LaTeX-метаданных
_TEX_AUTHOR_RE = re.compile(r"\\(?:author|thanks)\s*\{(?:[^{}]|\{[^{}]*\})*\}", re.IGNORECASE)
_CODE_HEADER_RE = re.compile(
    r"(?im)^([ \t]*(?:#|//|/\*|\*|%|--)\s*)"
    r"(?:author|created\s+by|выполнил(?:а|и)?|студент(?:ка|ы)?|группа|гр\.|имя|фио|контакты?)"
    r"\s*[:\-–—].*$"
)
_CODE_AT_RE = re.compile(r"(?<![\w@.])@([A-Za-z][A-Za-z0-9_]*)\b")
_FENCED_CODE_RE = re.compile(r"(```[\s\S]*?```)")
_XXE_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_PDF_SCRIPT_TOKEN_RE = re.compile(rb"/(?:JS|JavaScript|AA|OpenAction|EmbeddedFiles)\b")

# OCR-подмены для шифров групп (0↔О, 3↔З, B↔В, 6↔Б)
_OCR_GROUP_FUZZY_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])"
    r"[МMТT][0-9ОOоЗ3]{1,2}[ОOо0ВBвЗ3][-–—]\d{2,3}(?:\.\d{1,2})?"
    r"\.?[А-ЯЁA-Zа-яё0-9]{0,4}(?:[-–—]\d{2,4})?"
    r"(?![0-9A-Za-zА-Яа-яЁё])"
)

# OOXML namespaces
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_X_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_EP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

for _prefix, _uri in (
    ("w", _W_NS),
    ("a", _A_NS),
    ("p", _P_NS),
    ("m", _M_NS),
    ("r", _R_NS),
    ("cp", _CP_NS),
    ("dc", _DC_NS),
    ("dcterms", _DCTERMS_NS),
    ("vt", "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"),
    ("xsi", "http://www.w3.org/2001/XMLSchema-instance"),
    ("wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"),
    ("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"),
):
    try:
        ET.register_namespace(_prefix, _uri)
    except ValueError:
        pass

_OMML_TAGS = frozenset({f"{{{_M_NS}}}oMath", f"{{{_M_NS}}}oMathPara"})

_DROP_OOXML_EXACT = frozenset(
    {
        "docProps/custom.xml",
        "word/people.xml",
        "ppt/commentAuthors.xml",
    }
)
_DROP_OOXML_PREFIXES = (
    "customXml/",
    "xl/threadedComments/",
    "xl/persons/",
    "ppt/comments/",
    "ppt/notesSlides/",
)
_DROP_OOXML_PATTERNS = (
    re.compile(r"^word/comments[^/]*\.xml$", re.IGNORECASE),
    re.compile(r"^xl/comments[^/]*\.xml$", re.IGNORECASE),
)

# Расширенный набор безопасных декораторов/директив кода (сверх CODE_AT_TOKENS)
_EXTRA_CODE_AT_TOKENS = frozenset(
    {
        "dataclass",
        "property",
        "staticmethod",
        "classmethod",
        "abstractmethod",
        "override",
        "overload",
        "lru_cache",
        "pytest",
        "fixture",
        "mark",
        "router",
        "app",
        "celery_app",
        "validator",
        "field_validator",
        "model_validator",
        "cached_property",
        "contextmanager",
        "asynccontextmanager",
        "wraps",
        "total_ordering",
        "final",
        "runtime_checkable",
        "SuppressWarnings",
        "Override",
        "Deprecated",
        "Component",
        "Service",
        "Repository",
        "Controller",
        "Autowired",
        "Test",
        "Bean",
    }
)
_ALL_CODE_AT_LOWER = frozenset(
    {t.lower() for t in CODE_AT_TOKENS} | {t.lower() for t in _EXTRA_CODE_AT_TOKENS}
)


@dataclass(slots=True)
class SanitizeResult:
    """Единый контракт результата `BinarySanitizer`."""

    ok: bool
    status: str  # clean | failed | manual_review | skipped_official
    clean_bytes: bytes | None
    ext: str
    mime_type: str
    note: str = ""
    residual_pii: list[str] = field(default_factory=list)
    redactions_count: int = 0
    pages_count: int | None = None


def _import_pymupdf():
    """Ленивый импорт PyMuPDF (`pymupdf` → fallback `fitz`)."""
    try:
        import pymupdf  # noqa: PLC0415

        return pymupdf
    except ImportError:
        import fitz  # noqa: PLC0415

        return fitz


def _import_pytesseract():
    """Ленивый импорт `pytesseract`."""
    import pytesseract  # noqa: PLC0415

    return pytesseract


def _ext_of(filename: str | None, original_ext: str | None = None) -> str:
    raw = str(original_ext or "").strip().lower()
    if raw:
        if not raw.startswith("."):
            raw = f".{raw}"
        return raw
    name = str(filename or "").strip().lower()
    dot = name.rfind(".")
    if dot != -1:
        return name[dot:]
    return ""


def _clean_ext(ext: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "", str(ext or "").lower())
    return cleaned[:16] or "bin"


def _mime_for(ext: str, fallback: str = "application/octet-stream") -> str:
    key = _clean_ext(ext)
    return _EXT_TO_MIME.get(key, fallback or "application/octet-stream")


def _mask_local_paths(text: str) -> tuple[str, int]:
    count = 0

    def _repl(_m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return REDACTED

    return _LOCAL_PATH_RE.sub(_repl, text), count


def _strip_code_at_false_positives(text: str) -> str:
    """Временно заменяет `@param`/`@dataclass` и т.п., чтобы `_NICK_RE` не считал их ПДн."""

    def _repl(match: re.Match[str]) -> str:
        token = match.group(1)
        if token.lower() in _ALL_CODE_AT_LOWER:
            return f"__AT_TOK_{token}__"
        return match.group(0)

    return _CODE_AT_RE.sub(_repl, text)


def _restore_code_at_tokens(text: str) -> str:
    return re.sub(r"__AT_TOK_([A-Za-z][A-Za-z0-9_]*)__", r"@\1", text)


def _sanitize_text_strict(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    preserve_code_at: bool = False,
) -> str:
    if not text:
        return ""
    work, _ = _mask_local_paths(text)
    if preserve_code_at:
        work = _strip_code_at_false_positives(work)
    cleaned = _core_sanitize_text(
        work,
        owner_login=owner_login,
        repo_name=repo_name,
        strict=True,
    )
    if preserve_code_at:
        cleaned = _restore_code_at_tokens(cleaned)
    return cleaned


def _detect_residual_pii(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    preserve_code_at: bool = False,
    check_ocr_fuzzy: bool = False,
) -> list[str]:
    if not text:
        return []
    work = _strip_code_at_false_positives(text) if preserve_code_at else text
    issues = list(_core_residual_pii(work))
    if _LOCAL_PATH_RE.search(work) and "local_path" not in issues:
        issues.append("local_path")
    if owner_login and len(owner_login.strip()) >= 3:
        pat = re.compile(re.escape(owner_login.strip()), re.IGNORECASE)
        if pat.search(work) and "owner_login" not in issues:
            issues.append("owner_login")
    if repo_name and len(repo_name.strip()) >= 4:
        pat = re.compile(re.escape(repo_name.strip()), re.IGNORECASE)
        if pat.search(work) and "repo_name" not in issues:
            issues.append("repo_name")
    if check_ocr_fuzzy:
        for match in _OCR_GROUP_FUZZY_RE.finditer(work):
            if _looks_like_group_code(match.group(0)) and "group_ocr" not in issues:
                issues.append("group_ocr")
                break
    return issues


def _looks_like_group_code(token: str) -> bool:
    t = str(token or "").strip()
    if not t:
        return False
    if _GROUP_ANY_RE.search(t) or _GROUP_SHORT_DETECT_RE.search(t):
        return True
    # Нормализация OCR-подмен: O→0, З→3, В→B, Б→6 в числовых сегментах
    norm = (
        t.upper()
        .replace("O", "О")
        .replace("0", "О")
        .replace("З", "3")
        .replace("Б", "6")
        .replace("В", "B")
    )
    if re.search(r"^[МMТT][1-9О0]{1,2}[ОOB][-–—]\d{2,3}", norm):
        return True
    return False


def _is_official_url(url: str) -> bool:
    low = str(url or "").lower()
    if low.startswith("#") or low.startswith("mailto:"):
        if low.startswith("mailto:"):
            domain = low.split("@", 1)[-1].split("?", 1)[0]
            return is_official_domain(domain)
        return True
    m = re.match(r"https?://([^/:\s?]+)", low)
    if not m:
        return False
    host = m.group(1)
    return any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS)


# --- Ветка изображений (EXIF/IPTC/XMP/ICC + OCR redaction) -------------------


def _clean_image_pixels(image: Image.Image) -> Image.Image:
    """Копирует пиксели в чистый RGB-холст без EXIF/IPTC/XMP/ICC/thumbnails."""
    try:
        transposed = ImageOps.exif_transpose(image)
    except Exception:  # noqa: BLE001
        transposed = image
    if transposed.mode != "RGB":
        transposed = transposed.convert("RGB")
    clean = Image.new("RGB", transposed.size)
    clean.paste(transposed)
    return clean


def _save_clean_image(image: Image.Image, ext: str) -> tuple[bytes, str, str]:
    clean_ext = _clean_ext(ext)
    buf = io.BytesIO()
    if clean_ext in ("jpg", "jpeg"):
        image.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue(), "jpeg", "image/jpeg"
    if clean_ext == "webp":
        image.save(buf, format="WEBP", quality=88, method=4)
        return buf.getvalue(), "webp", "image/webp"
    # PNG / BMP / TIFF → чистый PNG без pnginfo/tEXt/iTXt/eXIf
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "png", "image/png"


def _ocr_group_lines(ocr_data: dict[str, list[Any]]) -> list[list[dict[str, Any]]]:
    n = len(ocr_data.get("text") or [])
    grouped: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for i in range(n):
        word = str(ocr_data["text"][i] or "").strip()
        if not word:
            continue
        try:
            conf = float(ocr_data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < 0:
            continue
        key = (
            int(ocr_data["block_num"][i]),
            int(ocr_data["par_num"][i]),
            int(ocr_data["line_num"][i]),
        )
        grouped.setdefault(key, []).append(
            {
                "text": word,
                "left": int(ocr_data["left"][i]),
                "top": int(ocr_data["top"][i]),
                "width": int(ocr_data["width"][i]),
                "height": int(ocr_data["height"][i]),
            }
        )
    return list(grouped.values())


def _find_changed_token_indices(
    orig_tokens: list[str],
    sanitized_text: str,
    *,
    ocr_fuzzy: bool = False,
) -> list[int]:
    if not orig_tokens:
        return []
    new_tokens = sanitized_text.split()
    bad_indices: set[int] = set()
    if orig_tokens != new_tokens:
        matcher = difflib.SequenceMatcher(None, orig_tokens, new_tokens)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if tag in ("replace", "delete"):
                for idx in range(i1, i2):
                    bad_indices.add(idx)
            # Если текст заменён на пустую строку/плейсхолдер — гарантируем захват
            if j1 == j2 and i1 == i2:
                continue
    # Точечная страховка по отдельным токенам (контакты/пути/OCR-шифры)
    for idx, tok in enumerate(orig_tokens):
        if (
            _EMAIL_RE.search(tok)
            or _TELEGRAM_RE.search(tok)
            or _LOCAL_PATH_RE.search(tok)
            or _ANY_URL_RE.search(tok)
            or _PHONE_RE.search(tok)
            or _NICK_RE.search(tok)
            or _STUDENT_ID_RE.search(tok)
            or (ocr_fuzzy and _OCR_GROUP_FUZZY_RE.search(tok) and _looks_like_group_code(tok))
        ):
            bad_indices.add(idx)
    return sorted(bad_indices)


def _redact_pil_image(
    image: Image.Image,
    *,
    anonymous: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> tuple[Image.Image, int, list[str]]:
    """Чистит метаданные и (для `anonymous=True`) физически закрашивает ПДн по OCR."""
    clean = _clean_image_pixels(image)
    if not anonymous:
        return clean, 0, []

    pytesseract = _import_pytesseract()
    redactions = 0
    residual: list[str] = []
    draw = ImageDraw.Draw(clean)

    for attempt in range(2):
        w, h = clean.size
        longest = max(w, h)
        scale = 1.0
        ocr_img = clean.convert("L")
        if longest > OCR_MAX_SIDE:
            scale = OCR_MAX_SIDE / float(longest)
            ocr_img = ocr_img.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))),
                Image.LANCZOS,
            )
        ocr_data = pytesseract.image_to_data(
            ocr_img,
            lang="rus+eng",
            output_type=pytesseract.Output.DICT,
            timeout=SUBPROCESS_TIMEOUT,
        )
        lines = _ocr_group_lines(ocr_data)
        full_lines: list[str] = []
        rects_to_draw: list[tuple[int, int, int, int]] = []
        for words in lines:
            orig_tokens = [item["text"] for item in words]
            line_text = " ".join(orig_tokens)
            full_lines.append(line_text)
            sanitized = _sanitize_text_strict(
                line_text, owner_login=owner_login, repo_name=repo_name
            )
            bad = _find_changed_token_indices(orig_tokens, sanitized, ocr_fuzzy=True)
            if not bad:
                continue
            # Склеиваем смежные индексы в один прямоугольник
            runs: list[list[int]] = []
            for idx in bad:
                if runs and idx == runs[-1][-1] + 1:
                    runs[-1].append(idx)
                else:
                    runs.append([idx])
            inv = 1.0 / scale
            for run in runs:
                x0 = min(words[i]["left"] for i in run) * inv - OCR_REDACT_PADDING_PX
                y0 = min(words[i]["top"] for i in run) * inv - OCR_REDACT_PADDING_PX
                x1 = max(words[i]["left"] + words[i]["width"] for i in run) * inv + OCR_REDACT_PADDING_PX
                y1 = max(words[i]["top"] + words[i]["height"] for i in run) * inv + OCR_REDACT_PADDING_PX
                rects_to_draw.append(
                    (
                        max(0, int(x0)),
                        max(0, int(y0)),
                        min(w, int(x1)),
                        min(h, int(y1)),
                    )
                )

        if not rects_to_draw:
            residual = _detect_residual_pii(
                "\n".join(full_lines),
                owner_login=owner_login,
                repo_name=repo_name,
                check_ocr_fuzzy=True,
            )
            break

        for rect in rects_to_draw:
            draw.rectangle(rect, fill=(20, 20, 20))
            redactions += 1

        if attempt == 1:
            # Контрольный OCR после второй закраски
            check_img = clean.convert("L")
            if max(check_img.size) > OCR_MAX_SIDE:
                s = OCR_MAX_SIDE / float(max(check_img.size))
                check_img = check_img.resize(
                    (max(1, int(check_img.size[0] * s)), max(1, int(check_img.size[1] * s))),
                    Image.LANCZOS,
                )
            check_text = pytesseract.image_to_string(
                check_img, lang="rus+eng", timeout=SUBPROCESS_TIMEOUT
            )
            residual = _detect_residual_pii(
                check_text,
                owner_login=owner_login,
                repo_name=repo_name,
                check_ocr_fuzzy=True,
            )

    return clean, redactions, residual


def _sanitize_image_bytes(
    data: bytes,
    ext: str,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    try:
        with Image.open(io.BytesIO(data)) as raw_img:
            raw_img.load()
            clean_img, redactions, residual = _redact_pil_image(
                raw_img,
                anonymous=anonymous and not official_source,
                owner_login=owner_login,
                repo_name=repo_name,
            )
    except Exception as exc:  # noqa: BLE001
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note=f"image_error:{type(exc).__name__}",
        )

    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(ext),
            mime_type=_mime_for(ext),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
            pages_count=1,
        )

    out_bytes, out_ext, out_mime = _save_clean_image(clean_img, ext)
    status = "skipped_official" if official_source and not anonymous else "clean"
    return SanitizeResult(
        ok=True,
        status=status,
        clean_bytes=out_bytes,
        ext=out_ext,
        mime_type=out_mime,
        note="",
        residual_pii=[],
        redactions_count=redactions,
        pages_count=1,
    )


# --- Ветка PDF (текстовый + скан fallback + pdftotext verify) ----------------


def _remove_dict_keys(doc: Any, xref: int, keys: tuple[str, ...]) -> None:
    """Физически удаляет ключи из PDF-словаря `xref` (без следов `/Key null`)."""
    try:
        obj = str(doc.xref_object(xref, compressed=False) or "")
    except Exception:  # noqa: BLE001
        return
    if not obj.strip().startswith("<<"):
        return
    updated = obj
    for key in keys:
        # Удаляем пары `/Key null`, `/Key N 0 R`, `/Key (...)`, `/Key <<...>>`, `/Key /Name`
        updated = re.sub(
            rf"/{re.escape(key)}\s+(?:\d+\s+\d+\s+R|null|/[A-Za-z0-9._+\-]+|\[[^\]]*\]|\((?:\\.|[^\\)])*\)|<<[^>]*>>)",
            "",
            updated,
        )
    if updated != obj:
        try:
            doc.update_object(xref, updated)
        except Exception:  # noqa: BLE001
            pass


def _strip_pdf_scripts_and_actions(doc: Any, fitz: Any) -> None:
    """Физически удаляет `/JS`, `/JavaScript`, `/AA`, `/OpenAction` и встроенные файлы."""
    try:
        for name in list(doc.embfile_names()):
            doc.embfile_del(name)
    except Exception:  # noqa: BLE001
        pass

    catalog_xref = doc.pdf_catalog()
    # Чистим /Names -> /EmbeddedFiles и /JavaScript (если отдельный xref)
    try:
        names_kind, names_val = doc.xref_get_key(catalog_xref, "Names")
        if names_kind == "xref":
            names_xref = int(names_val.split()[0])
            _remove_dict_keys(doc, names_xref, ("EmbeddedFiles", "JavaScript"))
        elif names_kind == "dict":
            _remove_dict_keys(doc, catalog_xref, ("Names",))
    except Exception:  # noqa: BLE001
        pass

    _remove_dict_keys(
        doc,
        catalog_xref,
        ("OpenAction", "AA", "JS", "JavaScript"),
    )
    # Если остался /PageMode /UseAttachments после удаления вложений — сбрасываем
    try:
        pm_kind, pm_val = doc.xref_get_key(catalog_xref, "PageMode")
        if pm_kind == "name" and "Attach" in str(pm_val):
            _remove_dict_keys(doc, catalog_xref, ("PageMode",))
    except Exception:  # noqa: BLE001
        pass

    for page in doc:
        try:
            annots = list(page.annots() or [])
            for annot in annots:
                page.delete_annot(annot)
        except Exception:  # noqa: BLE001
            pass
        try:
            widgets = list(page.widgets() or [])
            for widget in widgets:
                page.delete_widget(widget)
        except Exception:  # noqa: BLE001
            pass
        _remove_dict_keys(doc, page.xref, ("AA",))


def _strip_pdf_metadata(doc: Any, *, title: str = "") -> None:
    clean_title = _core_sanitize_title(title) if title else ""
    try:
        doc.set_metadata(
            {
                "title": clean_title,
                "author": "",
                "subject": "",
                "keywords": "",
                "creator": "",
                "producer": "",
                "creationDate": "",
                "modDate": "",
            }
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        doc.del_xml_metadata()
    except Exception:  # noqa: BLE001
        pass


def _pdf_text_via_pdftotext(pdf_path: str) -> str | None:
    bin_path = shutil.which("pdftotext")
    if not bin_path:
        return None
    try:
        proc = subprocess.run(
            [bin_path, "-enc", "UTF-8", "-nopgbrk", pdf_path, "-"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        logger.debug("binary_sanitizer: pdftotext недоступен/упал: %s", exc)
    return None


def _pdf_verify_text(
    clean_bytes: bytes,
    *,
    fitz: Any,
    owner_login: str = "",
    repo_name: str = "",
) -> tuple[list[str], list[int]]:
    """Пост-верификация PDF через `fitz` и `pdftotext`. Возвращает `(issues, bad_pages)`."""
    issues: list[str] = []
    bad_pages: list[int] = []
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(clean_bytes)
        tmp_path = tmp.name
    try:
        doc = fitz.open(tmp_path)
        try:
            for idx, page in enumerate(doc):
                p_text = page.get_text("text") or ""
                p_issues = _detect_residual_pii(
                    p_text, owner_login=owner_login, repo_name=repo_name
                )
                if p_issues:
                    bad_pages.append(idx)
                    for item in p_issues:
                        if item not in issues:
                            issues.append(item)
        finally:
            doc.close()

        pt_text = _pdf_text_via_pdftotext(tmp_path)
        if pt_text:
            pt_issues = _detect_residual_pii(
                pt_text, owner_login=owner_login, repo_name=repo_name
            )
            for item in pt_issues:
                if item not in issues:
                    issues.append(item)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    return issues, bad_pages


def _rasterize_and_ocr_pdf_pages(
    src_path: str,
    *,
    fitz: Any,
    page_indices: set[int] | None,
    anonymous: bool,
    official_source: bool,
    title: str = "",
    owner_login: str = "",
    repo_name: str = "",
) -> tuple[bytes | None, int, list[str], int]:
    """Рендерит указанные (или все) страницы PDF в 200 DPI grayscale, делает OCR-redaction."""
    doc = fitz.open(src_path)
    out_doc = fitz.open()
    redactions = 0
    residual: list[str] = []
    total_pages = int(doc.page_count)
    try:
        target_pages = (
            range(total_pages) if page_indices is None else sorted(page_indices)
        )
        if page_indices is None and total_pages > MAX_OCR_REDACT_PAGES and anonymous and not official_source:
            return None, total_pages, ["scan_too_many_pages"], 0
        for pno in range(total_pages):
            page = doc[pno]
            if page_indices is not None and pno not in page_indices:
                out_doc.insert_pdf(doc, from_page=pno, to_page=pno)
                continue
            zoom = OCR_DPI / 72.0
            mat = fitz.Matrix(zoom, zoom)
            pix = page.get_pixmap(matrix=mat, colorspace=fitz.csGRAY, alpha=False)
            try:
                pil_img = Image.frombytes("L", [pix.width, pix.height], pix.samples)
                if max(pil_img.size) > OCR_MAX_SIDE:
                    s = OCR_MAX_SIDE / float(max(pil_img.size))
                    pil_img = pil_img.resize(
                        (max(1, int(pil_img.size[0] * s)), max(1, int(pil_img.size[1] * s))),
                        Image.LANCZOS,
                    )
                clean_img, page_redactions, page_residual = _redact_pil_image(
                    pil_img,
                    anonymous=anonymous and not official_source,
                    owner_login=owner_login,
                    repo_name=repo_name,
                )
                redactions += page_redactions
                for item in page_residual:
                    if item not in residual:
                        residual.append(item)
                img_buf = io.BytesIO()
                clean_img.save(img_buf, format="JPEG", quality=85, optimize=True)
                rect = page.rect
                new_page = out_doc.new_page(width=rect.width, height=rect.height)
                new_page.insert_image(rect, stream=img_buf.getvalue())
            finally:
                del pix
            if (pno + 1) % 5 == 0:
                fitz.TOOLS.store_shrink(100)
                gc.collect()
        _strip_pdf_metadata(out_doc, title=title)
        out_bytes = out_doc.tobytes(garbage=4, deflate=True, clean=True)
        return out_bytes, total_pages, residual, redactions
    finally:
        out_doc.close()
        doc.close()


def _sanitize_pdf_bytes(
    data: bytes,
    *,
    title: str = "",
    anonymous: bool = True,
    official_source: bool = False,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    fitz = _import_pymupdf()
    use_tmp = len(data) > TEMPFILE_THRESHOLD_BYTES
    src_tmp_path: str | None = None
    out_tmp_path: str | None = None
    try:
        if use_tmp:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                tf.write(data)
                src_tmp_path = tf.name
            doc = fitz.open(src_tmp_path)
        else:
            doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        if src_tmp_path:
            try:
                os.unlink(src_tmp_path)
            except OSError:
                pass
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext="pdf",
            mime_type="application/pdf",
            note=f"pdf_open_error:{type(exc).__name__}",
        )

    redactions = 0
    pages_count = 0
    try:
        if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
            return SanitizeResult(
                ok=False,
                status="failed",
                clean_bytes=None,
                ext="pdf",
                mime_type="application/pdf",
                note="encrypted",
            )
        pages_count = int(doc.page_count)
        if pages_count > MAX_REDACT_PDF_PAGES and anonymous and not official_source:
            return SanitizeResult(
                ok=False,
                status="manual_review",
                clean_bytes=None,
                ext="pdf",
                mime_type="application/pdf",
                note="too_many_pages",
                pages_count=pages_count,
            )

        # Проверка: скан-PDF без текстового слоя?
        all_text_len = 0
        for pno, page in enumerate(doc):
            all_text_len += len(re.findall(r"[0-9A-Za-zА-Яа-яЁё]", page.get_text("text") or ""))
            if all_text_len >= 50:
                break
            if (pno + 1) % 10 == 0:
                fitz.TOOLS.store_shrink(100)

        is_scan = all_text_len < 50
        if is_scan and anonymous and not official_source:
            doc.close()
            if src_tmp_path is None:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(data)
                    src_tmp_path = tf.name
            scan_bytes, total_pages, residual, scan_redactions = _rasterize_and_ocr_pdf_pages(
                src_tmp_path,
                fitz=fitz,
                page_indices=None,
                anonymous=True,
                official_source=False,
                title=title,
                owner_login=owner_login,
                repo_name=repo_name,
            )
            if residual == ["scan_too_many_pages"]:
                return SanitizeResult(
                    ok=False,
                    status="manual_review",
                    clean_bytes=None,
                    ext="pdf",
                    mime_type="application/pdf",
                    note="scan_too_many_pages",
                    pages_count=total_pages,
                )
            if residual or scan_bytes is None:
                return SanitizeResult(
                    ok=False,
                    status="failed",
                    clean_bytes=None,
                    ext="pdf",
                    mime_type="application/pdf",
                    note="residual_pii",
                    residual_pii=residual,
                    redactions_count=scan_redactions,
                    pages_count=total_pages,
                )
            return SanitizeResult(
                ok=True,
                status="clean",
                clean_bytes=scan_bytes,
                ext="pdf",
                mime_type="application/pdf",
                note="scan_ocr_redacted",
                redactions_count=scan_redactions,
                pages_count=total_pages,
            )

        # Текстовая редакция (только для anonymous и не official_source)
        if anonymous and not official_source:
            for pno, page in enumerate(doc):
                words = page.get_text("words") or []
                grouped: dict[tuple[int, int], list[tuple]] = {}
                for w in words:
                    grouped.setdefault((int(w[5]), int(w[6])), []).append(w)
                page_had_redact = False
                for line_words in grouped.values():
                    line_words.sort(key=lambda item: (int(item[7]), float(item[0])))
                    orig_tokens = [str(w[4]) for w in line_words]
                    line_text = " ".join(orig_tokens)
                    sanitized_line = _sanitize_text_strict(
                        line_text, owner_login=owner_login, repo_name=repo_name
                    )
                    bad_indices = _find_changed_token_indices(
                        orig_tokens, sanitized_line, ocr_fuzzy=False
                    )
                    if not bad_indices:
                        continue
                    # Склеиваем смежные bbox на строке
                    runs: list[list[int]] = []
                    for idx in bad_indices:
                        if runs and idx == runs[-1][-1] + 1:
                            runs[-1].append(idx)
                        else:
                            runs.append([idx])
                    for run in runs:
                        x0 = min(float(line_words[i][0]) for i in run) - 1.0
                        y0 = min(float(line_words[i][1]) for i in run) - 0.5
                        x1 = max(float(line_words[i][2]) for i in run) + 1.0
                        y1 = max(float(line_words[i][3]) for i in run) + 0.5
                        rect = fitz.Rect(x0, y0, x1, y1)
                        page.add_redact_annot(rect, text="", fill=(0.08, 0.08, 0.08))
                        redactions += 1
                        page_had_redact = True
                if page_had_redact:
                    page.apply_redactions(
                        images=fitz.PDF_REDACT_IMAGE_PIXELS,
                        graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                    )
                if (pno + 1) % 5 == 0:
                    fitz.TOOLS.store_shrink(100)
                    gc.collect()

        _strip_pdf_scripts_and_actions(doc, fitz)
        _strip_pdf_metadata(doc, title=title)

        if use_tmp:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf_out:
                out_tmp_path = tf_out.name
            doc.save(out_tmp_path, garbage=4, deflate=True, clean=True, incremental=False)
            with open(out_tmp_path, "rb") as fh:
                clean_bytes = fh.read()
        else:
            clean_bytes = doc.tobytes(garbage=4, deflate=True, clean=True)
    except Exception as exc:  # noqa: BLE001
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext="pdf",
            mime_type="application/pdf",
            note=f"redact_error:{type(exc).__name__}",
            pages_count=pages_count or None,
        )
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
        for p in (src_tmp_path, out_tmp_path):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass

    if official_source and not anonymous:
        return SanitizeResult(
            ok=True,
            status="skipped_official",
            clean_bytes=clean_bytes,
            ext="pdf",
            mime_type="application/pdf",
            note="",
            redactions_count=0,
            pages_count=pages_count,
        )

    # Пост-верификация готовых байтов через fitz и pdftotext
    residual, bad_pages = _pdf_verify_text(
        clean_bytes, fitz=fitz, owner_login=owner_login, repo_name=repo_name
    )
    if residual:
        # Попытка растрировать проблемные страницы через OCR-ветку
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf_retry:
            tf_retry.write(clean_bytes)
            retry_path = tf_retry.name
        try:
            target = set(bad_pages) if bad_pages else None
            ocr_bytes, _tp, ocr_res, ocr_red = _rasterize_and_ocr_pdf_pages(
                retry_path,
                fitz=fitz,
                page_indices=target,
                anonymous=True,
                official_source=False,
                title=title,
                owner_login=owner_login,
                repo_name=repo_name,
            )
            redactions += ocr_red
            if ocr_bytes is not None and not ocr_res:
                final_res, _ = _pdf_verify_text(
                    ocr_bytes, fitz=fitz, owner_login=owner_login, repo_name=repo_name
                )
                if not final_res:
                    return SanitizeResult(
                        ok=True,
                        status="clean",
                        clean_bytes=ocr_bytes,
                        ext="pdf",
                        mime_type="application/pdf",
                        note="ocr_fallback_clean",
                        redactions_count=redactions,
                        pages_count=pages_count,
                    )
                residual = final_res
            else:
                residual = ocr_res or residual
        finally:
            try:
                os.unlink(retry_path)
            except OSError:
                pass
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext="pdf",
            mime_type="application/pdf",
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
            pages_count=pages_count,
        )

    return SanitizeResult(
        ok=True,
        status="clean",
        clean_bytes=clean_bytes,
        ext="pdf",
        mime_type="application/pdf",
        note="",
        residual_pii=[],
        redactions_count=redactions,
        pages_count=pages_count,
    )


# --- Ветка OOXML (DOCX / XLSX / PPTX) ----------------------------------------


def _check_zip_safety(infos: list[zipfile.ZipInfo]) -> str | None:
    if len(infos) > ZIP_MAX_ENTRIES:
        return "zip_bomb_entries"
    total_size = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            return "zip_path_traversal"
        low = name.lower()
        if "vbaproject.bin" in low or low.endswith(".bin") and "/embeddings/" in low:
            return "macro_or_embedded"
        if "/embeddings/" in low and not low.endswith("/"):
            return "macro_or_embedded"
        size = max(0, int(info.file_size))
        total_size += size
        if total_size > ZIP_MAX_UNCOMPRESSED_BYTES:
            return "zip_bomb_size"
        comp = max(1, int(info.compress_size))
        if size > 1024 and (size / comp) > ZIP_MAX_RATIO:
            return "zip_bomb_ratio"
    return None


def _should_drop_ooxml_part(name: str) -> bool:
    norm = name.replace("\\", "/").lstrip("/")
    if norm in _DROP_OOXML_EXACT:
        return True
    if any(norm.startswith(prefix) for prefix in _DROP_OOXML_PREFIXES):
        return True
    if any(pat.match(norm) for pat in _DROP_OOXML_PATTERNS):
        return True
    return False


def _clean_core_xml(*, title: str = "") -> bytes:
    clean_title = _core_sanitize_title(title) if title else "Учебный материал"
    root = ET.Element(f"{{{_CP_NS}}}coreProperties")
    t_el = ET.SubElement(root, f"{{{_DC_NS}}}title")
    t_el.text = clean_title
    ET.SubElement(root, f"{{{_DC_NS}}}creator").text = ""
    ET.SubElement(root, f"{{{_CP_NS}}}lastModifiedBy").text = ""
    ET.SubElement(root, f"{{{_DC_NS}}}description").text = ""
    ET.SubElement(root, f"{{{_DC_NS}}}subject").text = ""
    ET.SubElement(root, f"{{{_CP_NS}}}keywords").text = ""
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _clean_app_xml(xml_bytes: bytes) -> bytes:
    root = ET.fromstring(xml_bytes)
    strip_local = {"Company", "Manager", "Template", "HyperlinkBase"}
    for el in root.iter():
        local = el.tag.split("}")[-1] if "}" in el.tag else el.tag
        if local in strip_local:
            el.text = ""
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _clean_content_types(xml_bytes: bytes, dropped: set[str]) -> bytes:
    root = ET.fromstring(xml_bytes)
    dropped_norm = {d.replace("\\", "/").lstrip("/").lower() for d in dropped}
    for child in list(root):
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local == "Override":
            part = (child.attrib.get("PartName") or "").replace("\\", "/").lstrip("/").lower()
            if part in dropped_norm:
                root.remove(child)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _resolve_rel_target(rels_path: str, target: str) -> str:
    t = target.replace("\\", "/")
    if t.startswith("/"):
        return t.lstrip("/")
    base = rels_path.replace("\\", "/")
    if base == "_rels/.rels":
        parent = ""
    else:
        # e.g. word/_rels/document.xml.rels -> word
        parent = base.split("/_rels/", 1)[0]
    joined = f"{parent}/{t}" if parent else t
    parts: list[str] = []
    for p in joined.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if parts:
                parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


def _clean_rels_xml(
    rels_path: str,
    xml_bytes: bytes,
    dropped: set[str],
    *,
    anonymous: bool,
) -> tuple[bytes, int]:
    root = ET.fromstring(xml_bytes)
    dropped_norm = {d.replace("\\", "/").lstrip("/").lower() for d in dropped}
    redactions = 0
    for child in list(root):
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local != "Relationship":
            continue
        target = child.attrib.get("Target") or ""
        mode = (child.attrib.get("TargetMode") or "").lower()
        rel_type = (child.attrib.get("Type") or "").lower()
        if any(k in rel_type for k in ("custom-properties", "comments", "people", "notesSlide", "customXml")):
            root.remove(child)
            redactions += 1
            continue
        if mode == "external":
            if _LOCAL_PATH_RE.search(target) or (
                anonymous and not _is_official_url(target)
            ):
                child.attrib["Target"] = ""
                redactions += 1
            continue
        if _LOCAL_PATH_RE.search(target):
            child.attrib["Target"] = ""
            redactions += 1
            continue
        resolved = _resolve_rel_target(rels_path, target).lower()
        if resolved in dropped_norm:
            root.remove(child)
            redactions += 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), redactions


def _strip_docx_revisions(root: ET.Element) -> int:
    """Удаляет `<w:del>`, `<w:moveFrom>`, маркеры комментариев; разворачивает `<w:ins>`."""
    w_del = f"{{{_W_NS}}}del"
    w_move_from = f"{{{_W_NS}}}moveFrom"
    w_ins = f"{{{_W_NS}}}ins"
    w_comment_tags = frozenset(
        {
            f"{{{_W_NS}}}commentRangeStart",
            f"{{{_W_NS}}}commentRangeEnd",
            f"{{{_W_NS}}}commentReference",
        }
    )
    removed = 0

    def _walk(parent: ET.Element) -> None:
        nonlocal removed
        idx = 0
        while idx < len(parent):
            child = parent[idx]
            if child.tag in (w_del, w_move_from) or child.tag in w_comment_tags:
                parent.remove(child)
                removed += 1
                continue
            if child.tag == w_ins:
                # Разворачиваем <w:ins>, удаляя обёртку с w:author / w:date
                grand = list(child)
                parent.remove(child)
                for offset, item in enumerate(grand):
                    parent.insert(idx + offset, item)
                removed += 1
                continue
            # Удаляем атрибуты автора/даты на любых узлах правок
            for attr in list(child.attrib):
                local = attr.split("}")[-1] if "}" in attr else attr
                if local in ("author", "initials", "date"):
                    del child.attrib[attr]
            _walk(child)
            idx += 1

    _walk(root)
    return removed


def _collect_text_segments(elem: ET.Element, target_tag: str) -> list[list[ET.Element]]:
    """Собирает смежные `<w:t>`/`<a:t>` сегментами, НЕ заходя внутрь `<m:oMath>`."""
    segments: list[list[ET.Element]] = []
    current: list[ET.Element] = []

    def _visit(node: ET.Element) -> None:
        nonlocal current
        if node.tag in _OMML_TAGS:
            if current:
                segments.append(current)
                current = []
            return
        if node.tag == target_tag:
            current.append(node)
            return
        for child in node:
            _visit(child)

    _visit(elem)
    if current:
        segments.append(current)
    return segments


def _sanitize_ooxml_text_container(
    container: ET.Element,
    text_tag: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
) -> int:
    """Склеивает run'ы внутри абзаца (в обход `<m:oMath>`) и редактирует ПДн."""
    redactions = 0
    for seg in _collect_text_segments(container, text_tag):
        joined = "".join(node.text or "" for node in seg)
        if not joined.strip():
            continue
        cleaned = _sanitize_text_strict(
            joined, owner_login=owner_login, repo_name=repo_name
        )
        if cleaned != joined:
            seg[0].text = cleaned
            seg[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            for extra in seg[1:]:
                extra.text = ""
            redactions += 1
    return redactions


def _extract_all_ooxml_text(zip_bytes: bytes, ext: str) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in zf.namelist():
            norm = name.replace("\\", "/")
            if not norm.lower().endswith(".xml"):
                continue
            if norm.lower().startswith("docprops/") or norm == "[Content_Types].xml":
                continue
            if norm.lower().endswith("/settings.xml") or norm.lower().endswith("/styles.xml"):
                continue
            raw = zf.read(name)
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                continue
            if ext == "docx":
                t_tag = f"{{{_W_NS}}}t"
                p_tag = f"{{{_W_NS}}}p"
                for p in root.iter(p_tag):
                    for seg in _collect_text_segments(p, t_tag):
                        s = "".join(n.text or "" for n in seg)
                        if s.strip():
                            parts.append(s)
            elif ext == "pptx":
                t_tag = f"{{{_A_NS}}}t"
                p_tag = f"{{{_A_NS}}}p"
                for p in root.iter(p_tag):
                    for seg in _collect_text_segments(p, t_tag):
                        s = "".join(n.text or "" for n in seg)
                        if s.strip():
                            parts.append(s)
            elif ext == "xlsx":
                t_tag = f"{{{_X_NS}}}t"
                if norm.lower() == "xl/sharedstrings.xml":
                    for si in root.iter(f"{{{_X_NS}}}si"):
                        s = "".join(n.text or "" for n in si.iter(t_tag))
                        if s.strip():
                            parts.append(s)
                elif norm.lower().startswith("xl/worksheets/"):
                    for is_el in root.iter(f"{{{_X_NS}}}is"):
                        s = "".join(n.text or "" for n in is_el.iter(t_tag))
                        if s.strip():
                            parts.append(s)
                elif norm.lower() == "xl/workbook.xml":
                    for sheet in root.iter(f"{{{_X_NS}}}sheet"):
                        if sheet.attrib.get("name"):
                            parts.append(sheet.attrib["name"])
    return "\n".join(parts)


def _sanitize_ooxml_bytes(
    data: bytes,
    ext: str,
    *,
    title: str = "",
    anonymous: bool = True,
    official_source: bool = False,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    clean_ext = _clean_ext(ext)
    if clean_ext in ("docm", "xlsm", "pptm"):
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            note="macro_or_embedded",
        )
    try:
        src = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            note="corrupted_zip",
        )

    redactions = 0
    try:
        infos = src.infolist()
        safety_err = _check_zip_safety(infos)
        if safety_err:
            status = "manual_review" if safety_err == "macro_or_embedded" else "failed"
            return SanitizeResult(
                ok=False,
                status=status,
                clean_bytes=None,
                ext=clean_ext,
                mime_type=_mime_for(clean_ext),
                note=safety_err,
            )

        # Предварительная XXE-проверка и сбор списка удаляемых частей
        dropped: set[str] = set()
        raw_parts: dict[str, bytes] = {}
        for info in infos:
            norm = info.filename.replace("\\", "/")
            payload = src.read(info.filename)
            if norm.lower().endswith((".xml", ".rels")) and _XXE_RE.search(payload):
                return SanitizeResult(
                    ok=False,
                    status="failed",
                    clean_bytes=None,
                    ext=clean_ext,
                    mime_type=_mime_for(clean_ext),
                    note="xxe_blocked",
                )
            if _should_drop_ooxml_part(norm):
                dropped.add(norm)
                redactions += 1
                continue
            raw_parts[norm] = payload
    finally:
        src.close()

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for norm, payload in raw_parts.items():
            low = norm.lower()
            if low == "docprops/core.xml":
                payload = _clean_core_xml(title=title)
            elif low == "docprops/app.xml":
                try:
                    payload = _clean_app_xml(payload)
                except ET.ParseError:
                    pass
            elif norm == "[Content_Types].xml":
                payload = _clean_content_types(payload, dropped)
            elif low.endswith(".rels"):
                payload, r_cnt = _clean_rels_xml(
                    norm, payload, dropped, anonymous=anonymous and not official_source
                )
                redactions += r_cnt
            elif low == "word/settings.xml":
                try:
                    root = ET.fromstring(payload)
                    for tr in list(root.findall(f"{{{_W_NS}}}trackRevisions")):
                        root.remove(tr)
                        redactions += 1
                    payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                except ET.ParseError:
                    pass
            elif anonymous and not official_source and "/media/" in low:
                media_ext = _ext_of(norm)
                if media_ext in _IMAGE_EXTS:
                    res = _sanitize_image_bytes(
                        payload,
                        media_ext,
                        anonymous=True,
                        official_source=False,
                        owner_login=owner_login,
                        repo_name=repo_name,
                    )
                    if not res.ok or res.clean_bytes is None:
                        return SanitizeResult(
                            ok=False,
                            status=res.status,
                            clean_bytes=None,
                            ext=clean_ext,
                            mime_type=_mime_for(clean_ext),
                            note=f"media:{res.note}",
                            residual_pii=res.residual_pii,
                        )
                    payload = res.clean_bytes
                    redactions += res.redactions_count
            elif anonymous and not official_source and low.endswith(".xml"):
                try:
                    root = ET.fromstring(payload)
                    changed = False
                    if clean_ext == "docx" and (
                        low == "word/document.xml"
                        or re.match(r"^word/(?:header|footer|footnotes|endnotes)[^/]*\.xml$", low)
                    ):
                        rev_cnt = _strip_docx_revisions(root)
                        if rev_cnt:
                            redactions += rev_cnt
                            changed = True
                        t_tag = f"{{{_W_NS}}}t"
                        for p in root.iter(f"{{{_W_NS}}}p"):
                            r = _sanitize_ooxml_text_container(
                                p, t_tag, owner_login=owner_login, repo_name=repo_name
                            )
                            if r:
                                redactions += r
                                changed = True
                    elif clean_ext == "pptx" and (
                        re.match(r"^ppt/(?:slides/slide|slideLayouts/slideLayout|slideMasters/slideMaster)[^/]*\.xml$", low)
                    ):
                        t_tag = f"{{{_A_NS}}}t"
                        for p in root.iter(f"{{{_A_NS}}}p"):
                            r = _sanitize_ooxml_text_container(
                                p, t_tag, owner_login=owner_login, repo_name=repo_name
                            )
                            if r:
                                redactions += r
                                changed = True
                    elif clean_ext == "xlsx":
                        t_tag = f"{{{_X_NS}}}t"
                        if low == "xl/sharedstrings.xml":
                            for si in root.iter(f"{{{_X_NS}}}si"):
                                r = _sanitize_ooxml_text_container(
                                    si, t_tag, owner_login=owner_login, repo_name=repo_name
                                )
                                if r:
                                    redactions += r
                                    changed = True
                        elif low.startswith("xl/worksheets/"):
                            for is_el in root.iter(f"{{{_X_NS}}}is"):
                                r = _sanitize_ooxml_text_container(
                                    is_el, t_tag, owner_login=owner_login, repo_name=repo_name
                                )
                                if r:
                                    redactions += r
                                    changed = True
                        elif low == "xl/workbook.xml":
                            for sheet in root.iter(f"{{{_X_NS}}}sheet"):
                                s_name = sheet.attrib.get("name") or ""
                                s_clean = _sanitize_text_strict(
                                    s_name, owner_login=owner_login, repo_name=repo_name
                                )
                                if s_clean != s_name:
                                    sheet.attrib["name"] = s_clean
                                    redactions += 1
                                    changed = True
                    if changed:
                        payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                except ET.ParseError:
                    return SanitizeResult(
                        ok=False,
                        status="failed",
                        clean_bytes=None,
                        ext=clean_ext,
                        mime_type=_mime_for(clean_ext),
                        note="invalid_xml",
                    )

            dst.writestr(norm, payload)

    clean_bytes = out_buf.getvalue()

    # Пост-проверка целостности ZIP
    try:
        with zipfile.ZipFile(io.BytesIO(clean_bytes)) as zcheck:
            bad_entry = zcheck.testzip()
            if bad_entry is not None:
                return SanitizeResult(
                    ok=False,
                    status="failed",
                    clean_bytes=None,
                    ext=clean_ext,
                    mime_type=_mime_for(clean_ext),
                    note=f"corrupted_output:{bad_entry}",
                )
    except (zipfile.BadZipFile, OSError):
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            note="corrupted_output",
        )

    if official_source and not anonymous:
        return SanitizeResult(
            ok=True,
            status="skipped_official",
            clean_bytes=clean_bytes,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            redactions_count=redactions,
        )

    # Повторное извлечение всего текста ZIP → residual_pii == []
    extracted = _extract_all_ooxml_text(clean_bytes, clean_ext)
    residual = _detect_residual_pii(
        extracted, owner_login=owner_login, repo_name=repo_name
    )
    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
        )

    return SanitizeResult(
        ok=True,
        status="clean",
        clean_bytes=clean_bytes,
        ext=clean_ext,
        mime_type=_mime_for(clean_ext),
        redactions_count=redactions,
    )


# --- Ветки IPYNB, исходного кода, TeX и MD/TXT -------------------------------


def _sanitize_code_text(
    text: str,
    *,
    owner_login: str = "",
    repo_name: str = "",
    is_tex: bool = False,
) -> tuple[str, int]:
    redactions = 0
    work = text

    def _hdr_repl(m: re.Match[str]) -> str:
        nonlocal redactions
        redactions += 1
        return f"{m.group(1)}{REDACTED}"

    work = _CODE_HEADER_RE.sub(_hdr_repl, work)
    if is_tex:
        def _tex_repl(_m: re.Match[str]) -> str:
            nonlocal redactions
            redactions += 1
            return f"\\author{{{REDACTED}}}"

        work = _TEX_AUTHOR_RE.sub(_tex_repl, work)
    cleaned = _sanitize_text_strict(
        work,
        owner_login=owner_login,
        repo_name=repo_name,
        preserve_code_at=True,
    )
    if cleaned != work:
        redactions += 1
    return cleaned, redactions


def _sanitize_ipynb_bytes(
    data: bytes,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    try:
        nb = json.loads(data.decode("utf-8-sig"))
    except Exception:  # noqa: BLE001
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext="ipynb",
            mime_type=_mime_for("ipynb"),
            note="invalid_ipynb",
        )
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext="ipynb",
            mime_type=_mime_for("ipynb"),
            note="invalid_ipynb",
        )

    redactions = 0
    meta = nb.get("metadata")
    if isinstance(meta, dict):
        for key in ("authors", "colab", "widgets"):
            if key in meta:
                del meta[key]
                redactions += 1
        ks = meta.get("kernelspec")
        if isinstance(ks, dict):
            for k, v in list(ks.items()):
                if isinstance(v, str) and _LOCAL_PATH_RE.search(v):
                    ks[k] = _mask_local_paths(v)[0]
                    redactions += 1

    text_check_parts: list[str] = []
    for cell in nb["cells"]:
        if not isinstance(cell, dict):
            continue
        cell_type = str(cell.get("cell_type") or "")
        if cell_type == "code":
            if cell.get("execution_count") is not None:
                cell["execution_count"] = None
                redactions += 1
        src = cell.get("source")
        is_list = isinstance(src, list)
        src_text = "".join(str(x) for x in src) if is_list else str(src or "")
        if anonymous and not official_source:
            if cell_type == "markdown":
                cleaned_src = _sanitize_text_strict(
                    src_text, owner_login=owner_login, repo_name=repo_name
                )
            else:
                cleaned_src, c_red = _sanitize_code_text(
                    src_text, owner_login=owner_login, repo_name=repo_name
                )
                redactions += c_red
            if cleaned_src != src_text:
                redactions += 1
                cell["source"] = cleaned_src.splitlines(keepends=True) if is_list else cleaned_src
            text_check_parts.append(cleaned_src)

        if cell_type == "code" and isinstance(cell.get("outputs"), list) and anonymous and not official_source:
            new_outputs: list[dict[str, Any]] = []
            for out in cell["outputs"]:
                if not isinstance(out, dict):
                    continue
                out_type = str(out.get("output_type") or "")
                if out_type == "error":
                    # traceback почти всегда содержит локальные пути
                    redactions += 1
                    continue
                if out_type == "stream":
                    raw_t = out.get("text")
                    txt = "".join(str(x) for x in raw_t) if isinstance(raw_t, list) else str(raw_t or "")
                    if _detect_residual_pii(txt, owner_login=owner_login, repo_name=repo_name, preserve_code_at=True):
                        redactions += 1
                        continue
                    new_outputs.append(out)
                    text_check_parts.append(txt)
                    continue
                data_obj = out.get("data")
                if isinstance(data_obj, dict):
                    cleaned_data: dict[str, Any] = {}
                    drop_output = False
                    for mime_k, val in data_obj.items():
                        if mime_k in ("image/png", "image/jpeg"):
                            b64 = "".join(val) if isinstance(val, list) else str(val or "")
                            try:
                                img_raw = base64.b64decode(b64)
                            except Exception:  # noqa: BLE001
                                drop_output = True
                                break
                            img_ext = "png" if mime_k == "image/png" else "jpeg"
                            img_res = _sanitize_image_bytes(
                                img_raw,
                                img_ext,
                                anonymous=True,
                                official_source=False,
                                owner_login=owner_login,
                                repo_name=repo_name,
                            )
                            if not img_res.ok or img_res.clean_bytes is None:
                                drop_output = True
                                redactions += 1
                                break
                            cleaned_data[mime_k] = base64.b64encode(img_res.clean_bytes).decode("ascii")
                            redactions += img_res.redactions_count
                        elif mime_k.startswith("text/"):
                            txt = "".join(str(x) for x in val) if isinstance(val, list) else str(val or "")
                            if _detect_residual_pii(txt, owner_login=owner_login, repo_name=repo_name, preserve_code_at=True):
                                c_txt = _sanitize_text_strict(
                                    txt,
                                    owner_login=owner_login,
                                    repo_name=repo_name,
                                    preserve_code_at=True,
                                )
                                cleaned_data[mime_k] = c_txt.splitlines(keepends=True) if isinstance(val, list) else c_txt
                                redactions += 1
                                text_check_parts.append(c_txt)
                            else:
                                cleaned_data[mime_k] = val
                                text_check_parts.append(txt)
                    if not drop_output and cleaned_data:
                        new_out = dict(out)
                        new_out["data"] = cleaned_data
                        new_outputs.append(new_out)
            cell["outputs"] = new_outputs

    out_bytes = json.dumps(nb, ensure_ascii=False, indent=1).encode("utf-8")
    # Пост-проверка JSON
    json.loads(out_bytes.decode("utf-8"))

    if official_source and not anonymous:
        return SanitizeResult(
            ok=True,
            status="skipped_official",
            clean_bytes=out_bytes,
            ext="ipynb",
            mime_type=_mime_for("ipynb"),
            redactions_count=redactions,
        )

    residual = _detect_residual_pii(
        "\n".join(text_check_parts),
        owner_login=owner_login,
        repo_name=repo_name,
        preserve_code_at=True,
    )
    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext="ipynb",
            mime_type=_mime_for("ipynb"),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
        )
    return SanitizeResult(
        ok=True,
        status="clean",
        clean_bytes=out_bytes,
        ext="ipynb",
        mime_type=_mime_for("ipynb"),
        redactions_count=redactions,
    )


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _sanitize_markdown_with_fences(
    text: str, *, owner_login: str = "", repo_name: str = ""
) -> tuple[str, int]:
    """Санитизирует Markdown/TXT, сохраняя fenced code-блоки (и `@param` в коде)."""
    redactions = 0
    parts = _FENCED_CODE_RE.split(text)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            cleaned, c_red = _sanitize_code_text(
                part, owner_login=owner_login, repo_name=repo_name
            )
            redactions += c_red
            out.append(cleaned)
        else:
            cleaned = _sanitize_text_strict(
                part, owner_login=owner_login, repo_name=repo_name
            )
            if cleaned != part:
                redactions += 1
            out.append(cleaned)
    return "".join(out), redactions


def _sanitize_plain_or_code(
    data: bytes,
    ext: str,
    *,
    anonymous: bool,
    official_source: bool,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    clean_ext = _clean_ext(ext)
    raw_text = _decode_text(data)
    if official_source and not anonymous:
        return SanitizeResult(
            ok=True,
            status="skipped_official",
            clean_bytes=raw_text.encode("utf-8"),
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
        )

    is_code = f".{clean_ext}" in _CODE_EXTS
    is_tex = clean_ext == "tex"
    if is_code or is_tex:
        cleaned, redactions = _sanitize_code_text(
            raw_text, owner_login=owner_login, repo_name=repo_name, is_tex=is_tex
        )
    else:
        cleaned, redactions = _sanitize_markdown_with_fences(
            raw_text, owner_login=owner_login, repo_name=repo_name
        )

    residual = _detect_residual_pii(
        cleaned,
        owner_login=owner_login,
        repo_name=repo_name,
        preserve_code_at=(is_code or is_tex or ("```" in cleaned)),
    )
    if residual:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=_mime_for(clean_ext),
            note="residual_pii",
            residual_pii=residual,
            redactions_count=redactions,
        )
    return SanitizeResult(
        ok=True,
        status="clean",
        clean_bytes=cleaned.encode("utf-8"),
        ext=clean_ext,
        mime_type=_mime_for(clean_ext),
        redactions_count=redactions,
    )


# --- Генератор WebP-превью ----------------------------------------------------


def generate_webp_previews(
    clean_bytes: bytes,
    ext: str,
    *,
    max_pages: int = PREVIEW_MAX_PAGES,
    source_path: str | None = None,
) -> list[bytes]:
    """Генерирует WebP-превью СТРОГО поверх уже очищенных `clean_bytes` (или `source_path`)."""
    if not clean_bytes and not source_path:
        return []
    clean_ext = _clean_ext(ext)
    limit = max(1, int(max_pages or PREVIEW_MAX_PAGES))
    previews: list[bytes] = []

    if clean_ext == "pdf":
        try:
            fitz = _import_pymupdf()
        except ImportError:
            return []
        doc = None
        tmp_path: str | None = None
        try:
            if source_path:
                doc = fitz.open(source_path, filetype="pdf")
            elif len(clean_bytes) > TEMPFILE_THRESHOLD_BYTES:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(clean_bytes)
                    tmp_path = tf.name
                doc = fitz.open(tmp_path, filetype="pdf")
            else:
                doc = fitz.open(stream=clean_bytes, filetype="pdf")
            if getattr(doc, "is_encrypted", False) or getattr(doc, "needs_pass", False):
                return []
            count = min(limit, int(doc.page_count))
            zoom = PREVIEW_DPI / 72.0
            mat = fitz.Matrix(zoom, zoom)
            for pno in range(count):
                pix = doc[pno].get_pixmap(matrix=mat, alpha=False)
                try:
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    if img.width > PREVIEW_MAX_WIDTH:
                        new_h = max(1, int(img.height * (PREVIEW_MAX_WIDTH / float(img.width))))
                        img = img.resize((PREVIEW_MAX_WIDTH, new_h), Image.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format="WEBP", quality=PREVIEW_WEBP_QUALITY, method=4)
                    previews.append(buf.getvalue())
                finally:
                    del pix
        except Exception as exc:  # noqa: BLE001
            logger.warning("generate_webp_previews(pdf) error: %s", exc)
            return []
        finally:
            if doc is not None:
                doc.close()
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            try:
                fitz.TOOLS.store_shrink(100)
            except Exception:  # noqa: BLE001
                pass
        return previews

    if f".{clean_ext}" in _IMAGE_EXTS:
        try:
            with Image.open(io.BytesIO(clean_bytes)) as img:
                clean = _clean_image_pixels(img)
                if clean.width > PREVIEW_MAX_WIDTH:
                    new_h = max(1, int(clean.height * (PREVIEW_MAX_WIDTH / float(clean.width))))
                    clean = clean.resize((PREVIEW_MAX_WIDTH, new_h), Image.LANCZOS)
                buf = io.BytesIO()
                clean.save(buf, format="WEBP", quality=PREVIEW_WEBP_QUALITY, method=4)
                previews.append(buf.getvalue())
        except Exception as exc:  # noqa: BLE001
            logger.warning("generate_webp_previews(image) error: %s", exc)
            return []
        return previews

    return []


# --- Публичный вход -----------------------------------------------------------


def _sniff_format(data: bytes, ext: str) -> str:
    if data.startswith(_PDF_MAGIC):
        return ".pdf"
    if data.startswith(_OLE_MAGIC):
        return ext if ext in _LEGACY_OLE_EXTS else ".doc"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:2] == b"BM":
        return ".bmp"
    if data.startswith(b"II*\x00") or data.startswith(b"MM\x00*"):
        return ".tiff"
    if data.startswith(b"Rar!"):
        return ".rar"
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if data.startswith(b"AT&TFORM"):
        return ".djvu"
    if data.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, OSError):
            return ext or ".zip"
        if "word/document.xml" in names:
            return ext if ext in (".docx", ".docm") else ".docx"
        if "xl/workbook.xml" in names:
            return ext if ext in (".xlsx", ".xlsm") else ".xlsx"
        if "ppt/presentation.xml" in names:
            return ext if ext in (".pptx", ".pptm") else ".pptx"
        return ".zip"
    return ext


def sanitize_binary(
    data: bytes,
    *,
    filename: str = "",
    mime_type: str = "",
    original_ext: str | None = None,
    title: str = "",
    anonymous: bool = True,
    official_source: bool = False,
    owner_login: str = "",
    repo_name: str = "",
) -> SanitizeResult:
    """Точка входа необратимой ПДн-редакции файла."""
    if not data:
        return SanitizeResult(
            ok=False,
            status="failed",
            clean_bytes=None,
            ext=_clean_ext(_ext_of(filename, original_ext)),
            mime_type=mime_type or "application/octet-stream",
            note="empty_file",
        )

    raw_ext = _ext_of(filename, original_ext)
    ext = _sniff_format(data, raw_ext)
    clean_ext = _clean_ext(ext)

    # 1. Fail-closed по опасным / неподдерживаемым бинарным форматам
    if ext in _MACRO_EXTS:
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="macro_or_embedded",
        )
    if ext in _LEGACY_OLE_EXTS or data.startswith(_OLE_MAGIC):
        if b"EncryptedPackage" in data[:65536]:
            return SanitizeResult(
                ok=False,
                status="failed",
                clean_bytes=None,
                ext=clean_ext,
                mime_type=mime_type or _mime_for(clean_ext),
                note="encrypted",
            )
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="legacy_ole2",
        )
    if ext in _UNSUPPORTED_BINARY_EXTS:
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext=clean_ext,
            mime_type=mime_type or _mime_for(clean_ext),
            note="unsupported_binary",
        )
    if ext == ".zip":
        return SanitizeResult(
            ok=False,
            status="manual_review",
            clean_bytes=None,
            ext="zip",
            mime_type="application/zip",
            note="archive_requires_unpack",
        )

    # 2. Основные поддерживаемые ветки
    if ext == ".pdf":
        return _sanitize_pdf_bytes(
            data,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in _IMAGE_EXTS:
        return _sanitize_image_bytes(
            data,
            ext,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in (".docx", ".xlsx", ".pptx"):
        return _sanitize_ooxml_bytes(
            data,
            ext,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext == ".ipynb":
        return _sanitize_ipynb_bytes(
            data,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )
    if ext in _CODE_EXTS or ext == ".tex" or ext in _TEXT_EXTS:
        return _sanitize_plain_or_code(
            data,
            ext,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )

    return SanitizeResult(
        ok=False,
        status="manual_review",
        clean_bytes=None,
        ext=clean_ext,
        mime_type=mime_type or _mime_for(clean_ext),
        note="unsupported_binary",
    )


class BinarySanitizer:
    """Фасад над `sanitize_binary` и `generate_webp_previews`."""

    @staticmethod
    def sanitize(
        data: bytes,
        *,
        filename: str = "",
        mime_type: str = "",
        original_ext: str | None = None,
        title: str = "",
        anonymous: bool = True,
        official_source: bool = False,
        owner_login: str = "",
        repo_name: str = "",
    ) -> SanitizeResult:
        return sanitize_binary(
            data,
            filename=filename,
            mime_type=mime_type,
            original_ext=original_ext,
            title=title,
            anonymous=anonymous,
            official_source=official_source,
            owner_login=owner_login,
            repo_name=repo_name,
        )

    @staticmethod
    def generate_webp_previews(
        clean_bytes: bytes,
        ext: str,
        *,
        max_pages: int = PREVIEW_MAX_PAGES,
        source_path: str | None = None,
    ) -> list[bytes]:
        return generate_webp_previews(
            clean_bytes, ext, max_pages=max_pages, source_path=source_path
        )


__all__ = [
    "BinarySanitizer",
    "MAX_OCR_REDACT_PAGES",
    "MAX_REDACT_PDF_PAGES",
    "PREVIEW_MAX_PAGES",
    "SanitizeResult",
    "TEMPFILE_THRESHOLD_BYTES",
    "generate_webp_previews",
    "sanitize_binary",
]
