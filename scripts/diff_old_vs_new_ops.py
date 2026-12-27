"""Алгоритмы 5-уровневого матчинга и добора материалов для `diff_old_vs_new.py` (F6-5)."""
from __future__ import annotations

import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT_DIR = Path(__file__).resolve().parents[1]
SHARED_DIR = ROOT_DIR / "shared"
if str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

from mai_common.privacy_core import is_personal_journal  # noqa: E402

_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)
_LEGACY_TAG_RE = re.compile(r"\[(?:Фото|Скан|Vision|OCR|legacy)[^\]]*\]", re.IGNORECASE)

BASKET_C_MARKERS: tuple[str, ...] = (
    "titlepage",
    "add your files",
    "prepods_308_gridin",
)
BASKET_C_EXACT_IDS: frozenset[int] = frozenset({1186})


def load_ingest_token(compose_dir: str | Path | None = None) -> str:
    """Читает `SCRAPER_INGEST_TOKEN` из env или `.env` строго в память (не печатать)."""
    env_val = os.environ.get("SCRAPER_INGEST_TOKEN", "").strip()
    if env_val:
        return env_val
    base = Path(compose_dir) if compose_dir else ROOT_DIR
    env_path = base / ".env"
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "SCRAPER_INGEST_TOKEN":
                return v.strip().strip('"').strip("'")
    return ""


def norm_yo(text: str | None) -> str:
    return _SPACE_RE.sub(" ", str(text or "").strip().lower().replace("ё", "е")).strip()


def clean_restore_title(title: str | None) -> str:
    cleaned = _LEGACY_TAG_RE.sub(" ", str(title or ""))
    return _SPACE_RE.sub(" ", cleaned).strip(" -–—|:") or "Учебный материал"


def canonical_url(raw_url: str | None) -> str:
    s = str(raw_url or "").strip()
    if not s:
        return ""
    try:
        parts = urlsplit(s)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    path = parts.path.rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"


def hamming_hex64(a: str | None, b: str | None) -> int:
    if not a or not b or len(a) != 16 or len(b) != 16:
        return 64
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except ValueError:
        return 64


def token_set(text: str | None) -> frozenset[str]:
    return frozenset(t for t in _WORD_RE.findall(norm_yo(text)) if len(t) >= 2)


def jaccard_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return (len(a & b) / union) if union else 0.0


def detect_basket_c_reason(row: dict[str, Any]) -> str | None:
    """Определяет принадлежность старой карточки к мусору Корзины C."""
    mid = int(row.get("material_id") or row.get("id") or 0)
    if mid in BASKET_C_EXACT_IDS:
        return f"basket_c_id:{mid}"
    hay = " ".join(
        str(row.get(k) or "") for k in ("title", "filename", "description")
    ).lower()
    for marker in BASKET_C_MARKERS:
        if marker in hay:
            return f"basket_c_marker:{marker}"
    if is_personal_journal(row.get("title"), row.get("description"), row.get("vision_summary")):
        return "basket_c_personal_journal"
    return None


STUDENT_ADAPTERS: frozenset[str] = frozenset({
    "telethon",
    "tg_harvester",
    "github_mai",
    "gitlab_mai",
    "gitlab",
    "yandex_disk",
    "google_drive",
})
OFFICIAL_OR_WEB_ADAPTERS: frozenset[str] = frozenset({
    "mai_official",
    "mai_sveden",
    "universal",
    "wiki_guide",
})
OFFICIAL_TAGS: frozenset[str] = frozenset({"official", "official-mai"})


def validate_safe_relpath(raw: Any) -> str | None:
    """Строго валидирует относительный POSIX-путь без traversal, drive и ведущих слэшей."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.startswith("/") or s.startswith("\\") or ":" in s or "\\" in s or "\x00" in s:
        return None
    parts = s.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return s


def resolve_backup_file_relpath(
    backup_dir: str | Path,
    *,
    legacy_storage_key: str | None,
    storage_key: str | None,
) -> tuple[str | None, bool]:
    """Выбирает локальный файл из `<backup_dir>/minio/`: `old_legacy_storage_key > old_storage_key`."""
    minio_root = (Path(backup_dir) / "minio").resolve()
    for key, is_legacy in ((legacy_storage_key, True), (storage_key, False)):
        rel = validate_safe_relpath(key)
        if not rel:
            continue
        candidate = (minio_root / rel).resolve()
        if not candidate.is_relative_to(minio_root):
            continue
        if candidate.is_file() and candidate.stat().st_size > 100:
            return rel, is_legacy
    return None, False


def compute_is_anonymous_source(row: dict[str, Any]) -> bool:
    """Определяет `is_anonymous_source`: 1 для студенческих/TG/Git, 0 для официальных/веб."""
    adapter = str(row.get("adapter_name") or "").strip().lower()
    uploader_kind = str(row.get("uploader_kind") or "").strip().lower()
    tags = {str(t).strip().lower() for t in (row.get("tags") or [])}
    src_url = str(row.get("source_url") or "").lower()

    if "anonymous-source" in tags:
        return True
    if OFFICIAL_TAGS & tags:
        return False
    if adapter in OFFICIAL_OR_WEB_ADAPTERS:
        return False
    if adapter in STUDENT_ADAPTERS or uploader_kind in {"web", "bot"}:
        return True
    if "t.me/" in src_url or row.get("tg_chat_id") is not None:
        return True
    return False


def resolve_restore_filename(
    filename: str | None,
    *,
    original_ext: str | None,
    used_legacy_key: bool,
) -> str:
    """Подбирает оригинальное имя файла с корректным `original_ext` при взятии из legacy."""
    base = Path(str(filename or "").strip() or "material.bin").name
    ext = re.sub(r"[^a-z0-9]", "", str(original_ext or "").strip().lower())
    if used_legacy_key and ext:
        stem = Path(base).stem or "material"
        cur_ext = Path(base).suffix.lstrip(".").lower()
        if cur_ext != ext:
            return f"{stem}.{ext}"
    return base


class NewCatalogIndex:
    """Индекс новой БД для 5-уровневого сопоставления."""

    def __init__(self, new_rows: list[dict[str, Any]]) -> None:
        self.by_sha256: dict[str, dict[str, Any]] = {}
        self.phashes: list[tuple[str, dict[str, Any]]] = []
        self.by_tg: dict[tuple[int, int], dict[str, Any]] = {}
        self.by_url: dict[str, dict[str, Any]] = {}
        self.by_subject_tokens: dict[str, list[tuple[frozenset[str], dict[str, Any]]]] = {}

        for row in new_rows:
            for sh in row.get("sha256s") or ():
                if sh:
                    self.by_sha256.setdefault(str(sh).lower(), row)
            ph = str(row.get("phash") or "").strip().lower()
            if len(ph) == 16:
                self.phashes.append((ph, row))
            for pair in row.get("tg_coords") or ():
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] is not None and pair[1] is not None:
                    self.by_tg.setdefault((int(pair[0]), int(pair[1])), row)
            for u in row.get("urls") or ():
                cu = canonical_url(u)
                if cu:
                    self.by_url.setdefault(cu, row)
            subj = norm_yo(row.get("subject_name"))
            toks = token_set(row.get("title"))
            if subj and toks:
                self.by_subject_tokens.setdefault(subj, []).append((toks, row))

    def match(self, old_row: dict[str, Any]) -> tuple[int, str, dict[str, Any]] | None:
        # 1. file_sha256
        for sh in old_row.get("sha256s") or ():
            key = str(sh or "").strip().lower()
            if key and key in self.by_sha256:
                return 1, f"sha256:{key[:16]}", self.by_sha256[key]

        # 2. dHash <= 4
        old_ph = str(old_row.get("phash") or "").strip().lower()
        if len(old_ph) == 16:
            best: tuple[int, dict[str, Any]] | None = None
            for new_ph, new_row in self.phashes:
                dist = hamming_hex64(old_ph, new_ph)
                if dist <= 4 and (best is None or dist < best[0]):
                    best = (dist, new_row)
            if best is not None:
                return 2, f"dhash_dist:{best[0]}", best[1]

        # 3. (tg_chat_id, tg_message_id)
        for pair in old_row.get("tg_coords") or ():
            if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] is not None and pair[1] is not None:
                key = (int(pair[0]), int(pair[1]))
                if key in self.by_tg:
                    return 3, f"tg:{key[0]}:{key[1]}", self.by_tg[key]

        # 4. Canonical source_url / file_url
        for u in old_row.get("urls") or ():
            cu = canonical_url(u)
            if cu and cu in self.by_url:
                return 4, f"url:{cu[:80]}", self.by_url[cu]

        # 5. Normalized (title + subject) Jaccard >= 0.85
        subj = norm_yo(old_row.get("subject_name"))
        old_toks = token_set(old_row.get("title"))
        if subj and old_toks and subj in self.by_subject_tokens:
            best_j = 0.0
            best_row: dict[str, Any] | None = None
            for new_toks, new_row in self.by_subject_tokens[subj]:
                sim = jaccard_similarity(old_toks, new_toks)
                if sim >= 0.85 and sim > best_j:
                    best_j = sim
                    best_row = new_row
            if best_row is not None:
                return 5, f"title_subj_jaccard:{best_j:.3f}", best_row

        return None


def compare_catalogs(
    old_rows: list[dict[str, Any]],
    new_rows: list[dict[str, Any]],
    *,
    backup_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Строит отчёты `leaked_junk` и `missing_valuable` по 5-уровневому матчингу."""
    index = NewCatalogIndex(new_rows)
    leaked_junk: list[dict[str, Any]] = []
    missing_valuable: list[dict[str, Any]] = []
    matched_approved = 0
    level_counts = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}

    for row in sorted(old_rows, key=lambda r: int(r["material_id"])):
        mod_status = str(row.get("moderation_status") or "")
        basket_c = detect_basket_c_reason(row)
        hit = index.match(row)

        if mod_status == "rejected" or basket_c is not None:
            if hit is not None:
                lvl, mkey, new_row = hit
                if str(new_row.get("moderation_status") or "") == "approved":
                    leaked_junk.append({
                        "severity": "CRITICAL",
                        "old_material_id": int(row["material_id"]),
                        "new_material_id": int(new_row["material_id"]),
                        "old_moderation_status": mod_status,
                        "basket_c_reason": basket_c,
                        "match_level": lvl,
                        "match_key": mkey,
                        "old_title": row.get("title"),
                        "new_title": new_row.get("title"),
                    })
            continue

        if mod_status != "approved":
            continue

        if hit is not None:
            matched_approved += 1
            level_counts[hit[0]] += 1
            continue

        resolved_rel, used_legacy = (None, False)
        if backup_dir is not None:
            resolved_rel, used_legacy = resolve_backup_file_relpath(
                backup_dir,
                legacy_storage_key=row.get("old_legacy_storage_key"),
                storage_key=row.get("old_storage_key"),
            )

        tg_coords = row.get("tg_coords") or []
        tg_chat_id = tg_coords[0][0] if tg_coords else None
        tg_msg_id = tg_coords[0][1] if tg_coords else None
        san_note = str(row.get("sanitization_note") or "").lower()
        san_status = str(row.get("sanitization_status") or "").lower()
        mod_note = str(row.get("moderation_note") or "").lower()

        missing_valuable.append({
            "old_material_id": int(row["material_id"]),
            "title": row.get("title") or "",
            "description": row.get("description") or "",
            "discipline": row.get("discipline") or row.get("subject_name") or "",
            "subject_name": row.get("subject_name") or "",
            "type": row.get("type") or "other",
            "course": row.get("course"),
            "teacher": row.get("teacher") or "",
            "institute": row.get("institute") or "",
            "adapter_name": row.get("adapter_name") or "",
            "uploader_kind": row.get("uploader_kind") or "",
            "tags": list(row.get("tags") or []),
            "tg_chat_id": tg_chat_id,
            "tg_message_id": tg_msg_id,
            "source_url": row.get("source_url") or "",
            "filename": row.get("filename") or "",
            "original_ext": row.get("original_ext") or "",
            "mime_type": row.get("mime_type") or "application/octet-stream",
            "file_sha256": row.get("file_sha256"),
            "original_sha256": row.get("original_sha256"),
            "old_storage_key": row.get("old_storage_key"),
            "old_legacy_storage_key": row.get("old_legacy_storage_key"),
            "resolved_backup_relpath": resolved_rel,
            "used_legacy_key": used_legacy,
            "is_anonymous_source": compute_is_anonymous_source(row),
            "has_dark_rect_or_redacted_warning": (
                san_status == "legacy"
                or "redacted" in san_note
                or "residual_pii" in san_note
                or "vision" in mod_note
            ),
        })

    return {
        "summary": {
            "old_total": len(old_rows),
            "new_total": len(new_rows),
            "matched_approved": matched_approved,
            "match_levels": level_counts,
            "leaked_junk_count": len(leaked_junk),
            "missing_valuable_count": len(missing_valuable),
        },
        "leaked_junk": leaked_junk,
        "missing_valuable": missing_valuable,
    }


def encode_multipart_form(
    fields: dict[str, str],
    *,
    file_field: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
) -> tuple[bytes, str]:
    """Кодирует `multipart/form-data` строго на stdlib (для `POST /internal/ingest/material`)."""
    boundary = f"----maiF6Boundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for key, val in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    safe_name = Path(filename).name.replace('"', "_")
    ctype = content_type or "application/octet-stream"
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
