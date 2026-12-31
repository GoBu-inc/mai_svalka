"""Фильтры МАИ, антишум, извлечение текста и привязка к справочникам (W5-02 / F.3)."""
from __future__ import annotations

import io
import json
import re
import time
from typing import Any
from xml.etree import ElementTree as ET

from .. import privacy
from ..ai.material_type_hint import infer_type_from_title
from ..classify_index import detect_course, detect_institute_number
from ..extract.image_filters import filter_github_images
from ..extract.image_utils import IMAGE_EXT
from ..logging_setup import get_logger
from .github_bundling import inspect_archive, select_code_files
from .github_consts import (
    ALLOWED_EXT,
    IMAGE_SUFFIXES,
    MAX_FILE_BYTES,
    MIN_FILE_BYTES,
    SKIP_DIR_PARTS,
    SKIP_FILENAMES,
    SKIP_PATH_MARKERS,
    SKIP_SUFFIXES,
    _A_NS,
    _CYRILLIC_RE,
    _EDU_MARKER_RE,
    _FALSE_POSITIVE_RE,
    _GROUP_CODE_RE,
    _STRONG_MAI_RE,
    _STRONG_SLUG_RE,
    _TEACHER_LABEL_RE,
    _TECHNICAL_STEM_RE,
    _TITUL_STEM_RE,
    _WEAK_MAI_RE,
)
from .github_readme import looks_like_toc, meaningful_length

logger = get_logger("adapter.github_mai")

_GENERIC_PARENT_DIRS = frozenset(
    {"src", "docs", "doc", "files", "materials", "data", "content", "assets", "resources", "archive"}
)


def _is_readme_path(lower: str) -> bool:
    """Корневой или вложенный README (`readme.md`/`readme.txt`) — только для контекста/ссылок."""
    parts = [p for p in str(lower or "").strip("/").split("/") if p]
    return bool(parts) and parts[-1] in {"readme.md", "readme.txt"}


def skip_path(path: str, *, allow_readme: bool = False, allow_images: bool = False) -> bool:
    """Мусорные пути/имена: зависимости, CI, тесты, логи, лицензии, резюме, титульники."""
    lower = str(path or "").lower().strip("/")
    if not lower:
        return True
    if lower.endswith(SKIP_SUFFIXES):
        return True
    if lower.endswith(IMAGE_SUFFIXES) and not allow_images:
        return True
    parts = lower.split("/")
    if any(part in SKIP_DIR_PARTS for part in parts[:-1]):
        return True
    if any(part.startswith(".") for part in parts[:-1]):
        return True
    if any(marker in lower for marker in SKIP_PATH_MARKERS):
        return True
    name = parts[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if _TITUL_STEM_RE.match(stem):
        return True
    if "add your files" in name.replace("_", " ").replace("-", " "):
        return True
    if name in SKIP_FILENAMES:
        return not (allow_readme and _is_readme_path(lower))
    return False


def select_files(
    tree: list[dict[str, Any]],
    config: dict[str, Any],
    *,
    repo_name: str = "",
    readme_contexts: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Отбирает учебные файлы, архивы, код-бандлы и изображения без жёсткого потолка 15."""
    min_bytes = int(float(config.get("min_file_kb", MIN_FILE_BYTES / 1024)) * 1024)
    max_bytes = int(float(config.get("max_file_mb", MAX_FILE_BYTES / 1024 / 1024)) * 1024 * 1024)
    raw_limit = config.get("max_files_per_repo")
    doc_limit = int(raw_limit) if raw_limit is not None and int(raw_limit) > 0 else 0
    image_limit = int(config.get("max_images_per_repo", 80))
    images_only = bool(config.get("images_only"))

    selected: list[dict[str, Any]] = []
    image_paths: list[dict[str, Any]] = []
    for item in tree or []:
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        lower = path.lower()
        is_image = lower.endswith(IMAGE_EXT)
        if not is_image and (images_only or not lower.endswith(ALLOWED_EXT)):
            continue
        size = int(item.get("size") or 0)
        if is_image:
            if not skip_path(lower, allow_images=True) and max(min_bytes, 12 * 1024) <= size <= max_bytes:
                image_paths.append({"path": path, "size": size, "sha": str(item.get("sha") or ""), "kind": "image"})
            continue
        if _is_readme_path(lower):
            continue
        if skip_path(lower, allow_readme=False) or not (min_bytes <= size <= max_bytes):
            continue
        entry: dict[str, Any] = {"path": path, "size": size, "sha": str(item.get("sha") or ""), "kind": "document"}
        selected.append(entry)
        if doc_limit and len(selected) >= doc_limit:
            break

    if not images_only and (not doc_limit or len(selected) < doc_limit):
        for code_item in select_code_files(tree, config, repo_name=repo_name, readme_contexts=readme_contexts, skip_fn=skip_path):
            if doc_limit and len(selected) >= doc_limit:
                break
            selected.append(code_item)

    accepted_set = set(filter_github_images([str(entry["path"]) for entry in image_paths]))
    added_images = 0
    for entry in image_paths:
        if str(entry["path"]) not in accepted_set:
            continue
        selected.append(entry)
        added_images += 1
        if added_images >= image_limit:
            break
    return selected


def repo_full_name(value: str) -> str:
    """«owner/name» без лишних сегментов (`github.com/owner/name` -> `owner/name`)."""
    cleaned = str(value or "").strip().strip("/")
    for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    parts = [part for part in cleaned.split("/") if part]
    return "/".join(parts[:2])


def mai_evidence(row: dict[str, Any], *extra: str, rare_surnames: set[str] | None = None) -> str:
    """Сила подтверждения «это про МАИ»: `strong` | `weak` | `none`."""
    topics = row.get("topics") or []
    haystack = " ".join(
        [
            str(row.get("full_name") or ""),
            str(row.get("name") or ""),
            str(row.get("description") or ""),
            " ".join(str(topic) for topic in topics if topic),
            *[str(chunk) for chunk in extra if chunk],
        ]
    )
    if not haystack.strip():
        return "none"
    if _FALSE_POSITIVE_RE.search(haystack):
        return "none"
    if _GROUP_CODE_RE.search(haystack) or _STRONG_MAI_RE.search(haystack):
        return "strong"
    if _STRONG_SLUG_RE.search(haystack):
        return "strong"
    if rare_surnames:
        lowered = haystack.lower()
        for surname in rare_surnames:
            if len(surname) >= 5 and re.search(
                rf"(?<![а-яёa-z]){re.escape(surname)}(?![а-яёa-z])", lowered
            ):
                return "strong"
    weak = _WEAK_MAI_RE.search(haystack)
    if weak and _EDU_MARKER_RE.search(haystack):
        return "weak"
    return "none"


def looks_like_mai(
    row: dict[str, Any],
    *extra: str,
    rare_surnames: set[str] | None = None,
) -> bool:
    """Похож ли результат поиска/репозиторий на учебный архив МАИ."""
    return mai_evidence(row, *extra, rare_surnames=rare_surnames) in {"strong", "weak"}


def has_cyrillic(text: str | None) -> bool:
    """Есть ли в тексте русские буквы."""
    return bool(_CYRILLIC_RE.search(str(text or "")))


def name_has_mai(row: dict[str, Any]) -> bool:
    """Слово «mai»/«маи» именно в имени репозитория (не в описании/README)."""
    name = str(row.get("full_name") or row.get("name") or "").rsplit("/", 1)[-1]
    for token in re.split(r"[^A-Za-zА-Яа-яЁё]+", name):
        lowered = token.lower()
        if lowered in {"mai", "маи"}:
            return True
        if len(token) > 3 and lowered[:3] in {"mai", "маи"} and token[3].isupper():
            return True
    return False


def decode_plain(data: bytes) -> str:
    """TXT/MD: utf-8(-sig) -> cp1251 -> utf-8 с заменой битых байт."""
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def pptx_text(data: bytes) -> str:
    """Текст PPTX стандартной библиотекой: `ppt/slides/slideN.xml` -> абзацы."""
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = sorted(
            name
            for name in archive.namelist()
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
        )
        if not names:
            raise ValueError("в архиве нет слайдов — это не PPTX")
        parts: list[str] = []
        for name in names:
            try:
                root = ET.fromstring(archive.read(name))
            except ET.ParseError:
                continue
            texts = [node.text or "" for node in root.iter(f"{{{_A_NS}}}t")]
            chunk = " ".join(item.strip() for item in texts if item.strip())
            if chunk:
                parts.append(chunk)
    return "\n\n".join(parts)


def notebook_text(data: bytes) -> str:
    """Текст Jupyter-ноутбука: markdown-ячейки + код (без outputs)."""
    try:
        payload = json.loads(decode_plain(data))
    except ValueError as exc:
        raise ValueError(f"битый .ipynb: {exc}") from exc
    cells = (payload or {}).get("cells") or []
    parts: list[str] = []
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = cell.get("source") or []
        if isinstance(source, str):
            source = [source]
        text = "".join(str(line) for line in source).strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def _printable_runs(text: str, min_len: int = 20) -> list[str]:
    return [
        run.strip()
        for run in re.findall(rf"[^\x00-\x08\x0b\x0c\x0e-\x1f]{{{min_len},}}", text)
        if run.strip()
    ]


def legacy_doc_text(data: bytes) -> str:
    """Best-effort текст старого `.doc` (OLE): при отсутствии читаемого слоя возвращает '' для quarantine_raw=1."""
    best = ""
    for encoding in ("utf-16-le", "cp1251", "utf-8"):
        try:
            decoded = data.decode(encoding, errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        candidate = "\n".join(_printable_runs(decoded))
        if len(candidate) > len(best):
            best = candidate
    letters = sum(1 for char in best if char.isalpha())
    if not best or letters / max(1, len(best)) < 0.5:
        # Допускаем legacy .doc как бинарный учебный файл на backend (headless LibreOffice).
        return ""
    return best


def read_source_text(data: bytes, extension: str) -> str:
    """Текст исходного файла: PDF, DOCX, PPTX, IPYNB, DOC, архивы, DJVU или plain-text."""
    ext = str(extension or "").lower()
    if ext == ".pdf":
        return privacy.pdf_text(data)
    if ext == ".docx":
        return privacy.docx_text(data)
    if ext == ".pptx":
        return pptx_text(data)
    if ext == ".ipynb":
        return notebook_text(data)
    if ext == ".doc":
        return legacy_doc_text(data)
    if ext in {".zip", ".7z"}:
        info = inspect_archive(data, ext)
        return str(info.get("text") or "")
    if ext == ".djvu":
        # ADP-002: не бросаем ValueError — возвращаем пустую строку для fallback на quarantine_raw.
        return ""
    return decode_plain(data)


def teacher_from_text(text: str) -> str:
    """ФИО преподавателя из строки «Проверил: …» — только для привязки к справочнику."""
    for match in _TEACHER_LABEL_RE.finditer(text or ""):
        raw = re.split(r"[,;(]", match.group(1).strip(" ;,"))[0].strip()
        raw = re.sub(
            r"^(?:проф\.?|доцент|к\.?\s?т\.?\s?н\.?|д\.?\s?т\.?\s?н\.?|ст\.?\s?преподаватель)\s+",
            "",
            raw,
            flags=re.IGNORECASE,
        )
        if 3 <= len(raw) <= 100:
            return raw[:100]
    return ""


def build_markdown(title: str, text: str) -> bytes:
    """Очищенный конспект: заголовок + текст (без ПДн) в UTF-8."""
    body = f"# {title}\n\n{text}".strip()
    return (body + "\n").encode("utf-8")


def _raw_stem(name: str) -> str:
    stem = str(name or "").rsplit("/", 1)[-1]
    if "." in stem:
        stem = stem[: stem.rfind(".")]
    return re.sub(r"\s+", " ", stem.replace("_", " ").replace("-", " ")).strip()


def is_technical_stem(title: str | None) -> bool:
    """Сырое имя файла (`tickets`, `lections`, `lab1`) — нужен авто-нейминг."""
    return bool(_TECHNICAL_STEM_RE.match(_raw_stem(str(title or ""))))


def title_from_path(path: str) -> str:
    """`2_course/difury/lections.pdf` -> `difury lections` (с контекстом папок и sanitize_title)."""
    normalized = str(path or "").replace("\\", "/").strip("/")
    if not normalized:
        return ""
    parts = [p for p in normalized.split("/") if p]
    stem = _raw_stem(parts[-1])
    if len(parts) == 1:
        return stem
    if _TECHNICAL_STEM_RE.match(stem) or len(stem) <= 4:
        parents = [
            _raw_stem(p)
            for p in parts[:-1]
            if _raw_stem(p).lower() not in _GENERIC_PARENT_DIRS and len(_raw_stem(p)) >= 2
        ]
        selected_parents = parents[-2:]
        combined = " ".join([*selected_parents, stem]).strip()
        sanitized = privacy.sanitize_title(combined)
        return sanitized if sanitized and sanitized != "Учебный материал" else combined
    sanitized = privacy.sanitize_title(stem)
    return sanitized if sanitized and sanitized != "Учебный материал" else stem


def infer_material_type(path: str, title: str = "", text_head: str = "") -> str:
    """Тип материала: детерминированные правила `material_type_hint` + путь."""
    for candidate in (title, title_from_path(path), text_head[:300]):
        hinted = infer_type_from_title(candidate)
        if hinted:
            return hinted
    haystack = f"{path} {title}".lower().replace("ё", "е")
    if "шпор" in haystack or "билет" in haystack or "экзамен" in haystack or "ticket" in haystack:
        return "exam"
    if "методич" in haystack or "пособ" in haystack or "указани" in haystack:
        return "other"
    if "семинар" in haystack or "практик" in haystack:
        return "other"
    if "ргр" in haystack or "расчет" in haystack:
        return "test"
    if "лекц" in haystack or "конспект" in haystack:
        return "lecture"
    if "lect" in haystack or "notes" in haystack:
        return "lecture"
    if re.search(r"\blab", haystack):
        return "lab"
    return "other"


def resolve_binding(
    ctx: Any,
    *,
    path: str,
    repo_name: str,
    text: str,
    classification: dict[str, Any],
    readme_context: str = "",
) -> dict[str, Any]:
    """Автопривязка файла: институт, курс, предмет, преподаватель, тип материала."""
    path_text = f"{repo_name} {path} {readme_context}".strip()
    group_index = getattr(ctx, "group_index", None)
    subject_index = getattr(ctx, "subject_index", None)

    institute_number = detect_institute_number(
        path_text, text[:2000], group_index=group_index
    )
    course = detect_course(path_text, text[:2000], group_index=group_index)
    subject_id: int | None = None
    subject_name = ""
    subject_status = "none"
    if subject_index:
        subject_id, subject_name, subject_status = subject_index.match(
            path, repo_name, readme_context
        )
        if not subject_name:
            subject_id, subject_name, subject_status = subject_index.match(
                text[:1500], min_len=6
            )
    if not institute_number and subject_name:
        subject_institute_map = getattr(ctx, "subject_institute_map", None) or {}
        institute_id = subject_institute_map.get(subject_name)
        if institute_id:
            inverse = {
                value: key
                for key, value in (getattr(ctx, "institute_map", {}) or {}).items()
            }
            institute_number = inverse.get(int(institute_id))
    if not institute_number and classification.get("institute_number"):
        try:
            institute_number = int(classification["institute_number"])
        except (TypeError, ValueError):
            institute_number = None
    if not course and classification.get("course"):
        try:
            course = int(classification["course"])
        except (TypeError, ValueError):
            course = None
    if not subject_name:
        candidate = str(classification.get("canonical_subject") or "").strip()
        subject_name = "" if candidate.lower() in {"new_subject", "new subject"} else candidate
    if subject_id is None and subject_name:
        subject_map = getattr(ctx, "subject_map", None) or {}
        subject_id = subject_map.get(subject_name)

    teacher_raw = teacher_from_text(text)
    teacher_name = teacher_raw
    teacher_id: int | None = None
    teacher_index = getattr(ctx, "teacher_index", None)
    if teacher_index and teacher_raw:
        teacher_id, resolved_name = teacher_index.resolve(teacher_raw, institute_number)
        teacher_name = resolved_name

    material_type = infer_material_type(
        path, str(classification.get("clean_title") or ""), f"{readme_context}\n{text[:2000]}"
    )
    return {
        "institute_number": institute_number,
        "course": course,
        "subject_id": subject_id,
        "subject_name": subject_name,
        "subject_status": subject_status,
        "teacher_id": teacher_id,
        "teacher_name": teacher_name,
        "material_type": material_type,
    }


def _safe_call(func: Any, default: Any) -> Any:
    """Справочник БД не должен ронять прогон (например, при недоступной БД)."""
    try:
        return func()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось загрузить индекс %s: %s", getattr(func, "__name__", func), exc)
        return default


def _safe_index(factory: Any, loader: Any) -> Any:
    rows = _safe_call(loader, [])
    try:
        return factory(rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось построить индекс %s: %s", getattr(factory, "__name__", factory), exc)
        return None


def _parse_iso(value: Any) -> float:
    """ISO-дата GitHub -> epoch seconds (0 при ошибке)."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        from datetime import datetime

        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def repo_score(
    *,
    stars: int,
    pushed_at: Any,
    file_count: int,
    seed: bool,
    institute_number: int | None,
    institute_counts: dict[int, int],
    institute_map: dict[int, int],
) -> float:
    """Полезность репозитория: звёзды + свежесть + плотность + «пустой» институт."""
    score = min(max(int(stars or 0), 0), 50) * 0.4
    score += min(max(int(file_count or 0), 0), 20) * 0.8
    if seed:
        score += 2.0
    pushed = _parse_iso(pushed_at)
    if pushed:
        age_days = max(0.0, (time.time() - pushed) / 86_400)
        if age_days <= 365:
            score += 2.0
        elif age_days <= 730:
            score += 1.0
    if institute_number:
        score += 1.0
        institute_id = (institute_map or {}).get(int(institute_number))
        if institute_id and int((institute_counts or {}).get(institute_id, 0)) < 15:
            score += 5.0
    return round(score, 3)


__all__ = [
    "_is_readme_path",
    "_parse_iso",
    "_printable_runs",
    "_safe_call",
    "_safe_index",
    "build_markdown",
    "decode_plain",
    "has_cyrillic",
    "infer_material_type",
    "is_technical_stem",
    "legacy_doc_text",
    "looks_like_mai",
    "looks_like_toc",
    "mai_evidence",
    "meaningful_length",
    "name_has_mai",
    "notebook_text",
    "pptx_text",
    "read_source_text",
    "repo_full_name",
    "repo_score",
    "resolve_binding",
    "select_files",
    "skip_path",
    "teacher_from_text",
    "title_from_path",
]
