"""Автотесты Трека B.1: мягкий возобновляемый бэкфилл исторических `legacy` PDF.

Совместим с режимом без БД/PyMuPDF (`SKIP_LIVE_DB=1`, лёгкий CI без torch/fitz) и
живым стендом (`worker-bulk`/`backend` + PostgreSQL + MinIO + HTTP). 0 вызовов DeepSeek.

Запуск:
  docker compose exec -T -e BACKEND_URL=http://backend:8000 worker-bulk python -m tests.test_b1_legacy_pdf_backfill
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_b1_legacy_pdf_backfill
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import uuid
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from sqlalchemy.exc import IntegrityError

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

from PIL import Image  # noqa: E402

from app.seeds import backfill_b1_legacy_pdfs as cli  # noqa: E402
from app.services import binary_sanitizer  # noqa: E402
from app.services import legacy_pdf_backfill as svc  # noqa: E402
from app.services.privacy import residual_pii  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
_DEJAVU_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _has_fitz() -> bool:
    try:
        binary_sanitizer._import_pymupdf()
        return True
    except ImportError:
        return False


def _sample_webp() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=(30, 60, 90)).save(buf, format="WEBP", quality=78)
    return buf.getvalue()


def _make_pdf(*, pages: int = 2, with_pii: bool = False, encrypted: bool = False) -> bytes:
    fitz = binary_sanitizer._import_pymupdf()
    doc = fitz.open()
    fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}
    for pno in range(pages):
        page = doc.new_page()
        page.insert_text((50, 72), f"Лекция {pno + 1}. Метод Гаусса и закон Ома.", fontsize=12, **fkw)
        page.insert_text((50, 100), "Дифференциальные уравнения и преобразование Фурье.", fontsize=12, **fkw)
        if with_pii and pno == 0:
            page.insert_text((50, 140), "Выполнил студент: Петров Сергей Иванович", fontsize=12, **fkw)
            page.insert_text((50, 168), "Группа М8О-307Б-22, тел. +7 (999) 123-45-67", fontsize=12, **fkw)
            page.insert_text((50, 196), "Email: petrov.student@gmail.com", fontsize=12, **fkw)
    data = (
        doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="own", user_pw="usr")
        if encrypted
        else doc.tobytes()
    )
    doc.close()
    return data


class _FakeMinioResp:
    def __init__(self, data: bytes) -> None: self._buf = io.BytesIO(data)
    def read(self, amt: int = -1) -> bytes: return self._buf.read(amt)
    def close(self) -> None: self._buf.close()
    def release_conn(self) -> None: pass


class _FakeMinio:
    def __init__(self, initial: dict[str, bytes] | None = None) -> None: self.objects: dict[str, bytes] = dict(initial or {})
    def client(self): return self
    def upload(self, key: str, data: bytes, _mime: str = "application/octet-stream") -> None: self.objects[key] = bytes(data)
    def remove(self, key: str) -> None: self.objects.pop(key, None)

    def get_object(self, _bucket: str, key: str) -> _FakeMinioResp:
        if key not in self.objects:
            raise FileNotFoundError(f"NoSuchKey: {key}")
        return _FakeMinioResp(self.objects[key])


class _FakeResult:
    def __init__(self, rows: list[dict] | None = None) -> None: self._rows = list(rows or [])
    def mappings(self) -> _FakeResult: return self
    def scalars(self) -> _FakeResult: return self
    def first(self): return self._rows[0] if self._rows else None
    def fetchone(self): return tuple(self._rows[0].values()) if self._rows else None
    def all(self): return [next(iter(r.values())) for r in self._rows]


class _FakeConn:
    def __init__(self, state: dict[int, dict]) -> None: self._state = state

    def execute(self, stmt, params: dict | None = None) -> _FakeResult:
        sql, p = " ".join(str(stmt).split()), dict(params or {})
        if "WHERE file_hash = :h AND id <> :fid" in sql:
            for r in self._state.values():
                if r.get("file_hash") == p["h"] and r["id"] != p["fid"]:
                    return _FakeResult([{"id": r["id"], "material_id": r["material_id"]}])
            return _FakeResult([])
        if sql.startswith("SELECT id,") and "FROM material_files WHERE id = :fid" in sql:
            row = self._state.get(int(p["fid"]))
            return _FakeResult([dict(row)] if row else [])
        if "SELECT id FROM material_files WHERE material_id = ANY(:mids)" in sql:
            mids = set(p["mids"])
            return _FakeResult(sorted([{"id": r["id"]} for r in self._state.values() if r["material_id"] in mids], key=lambda x: x["id"]))
        row = self._state[int(p["fid"])]
        if "SET sanitization_status = 'skipped_official'" in sql:
            row.update(sanitization_status="skipped_official", sanitized_at="now", sanitization_note=p["note"],
                       original_ext=row.get("original_ext") or "pdf", preview_status=p["prev_st"], preview_pages=p["prev_pages"])
        elif "SET legacy_storage_key = COALESCE(legacy_storage_key, storage_key)" in sql:
            row.update(legacy_storage_key=row.get("legacy_storage_key") or row["storage_key"], storage_key=p["clean_key"],
                       raw_storage_key=None, size=p["clean_size"], mime_type="application/pdf", file_hash=p["clean_sha"],
                       original_sha256=row.get("original_sha256") or p["old_sha"], original_ext="pdf",
                       sanitization_status="clean", sanitized_at="now", sanitization_note=p["note"],
                       preview_status=p["prev_st"], preview_pages=p["prev_pages"])
        elif "SET storage_key = :lk, legacy_storage_key = NULL" in sql:
            row.update(storage_key=p["lk"], legacy_storage_key=None, raw_storage_key=None, size=p["sz"], file_hash=p["fh"],
                       sanitization_status="legacy", sanitized_at=None, sanitization_note="rolled_back_b1", preview_status="none", preview_pages=0)
        elif "SET sanitization_status = 'legacy', sanitized_at = NULL" in sql:
            row.update(sanitization_status="legacy", sanitized_at=None, sanitization_note="rolled_back_b1", preview_status="none", preview_pages=0)
        else:
            raise AssertionError(f"Неожиданный SQL в FakeConn: {sql}")
        return _FakeResult([])


class _FakeEngine:
    def __init__(self, rows: dict[int, dict]) -> None: self.rows = {int(k): dict(v) for k, v in rows.items()}
    @contextmanager
    def connect(self): yield _FakeConn(self.rows)
    @contextmanager
    def begin(self): yield _FakeConn(self.rows)


def _row(fid: int, mid: int, key: str, fhash: str, size: int = 1000, san: str = "legacy") -> dict:
    return {
        "id": fid, "material_id": mid, "storage_key": key, "legacy_storage_key": None,
        "sanitization_status": san, "original_ext": "pdf", "original_sha256": None,
        "preview_status": "none", "preview_pages": 0, "file_hash": fhash, "size": size,
    }


def _cand(
    fid: int, mid: int, category: svc.PdfCategory, key: str, *,
    size: int = 1000, fhash: str | None = None, tags: tuple[str, ...] = (),
    source_kind: str = "digital", moderation_status: str = "approved",
) -> svc.LegacyPdfCandidate:
    return svc.LegacyPdfCandidate(
        file_id=fid, material_id=mid, title=f"Материал {mid}", filename=f"file_{fid}.pdf",
        storage_key=key, size=size, mime_type="application/pdf", file_hash=fhash,
        original_sha256=None, original_ext="pdf", sanitization_status="legacy",
        preview_status="none", preview_pages=0, moderation_status=moderation_status,
        uploader_kind="scraper", tags=tags, source_kind=source_kind, page_count=2,
        adapter_name="universal" if category == "official" else "telethon",
        source_url="https://mai.ru/doc.pdf" if category == "official" else None, category=category,
    )


def test_classification_and_helpers() -> None:
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind=None, adapter_name="universal", source_url="https://mai.ru/publications/1.pdf") == "official"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind="scraper", adapter_name="universal", source_url="https://mai904.ru/literature.php") == "official"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind=None, adapter_name="universal", source_url="https://institutes.mai.ru/a.pdf") == "official"
    assert svc.classify_legacy_pdf(tags=[], uploader_kind="admin", adapter_name=None, source_url=None) == "official"

    assert svc.classify_legacy_pdf(tags=["scraper", "anonymous-source"], uploader_kind="scraper") == "student"
    assert svc.classify_legacy_pdf(tags=[], uploader_kind="web") == "student"
    assert svc.classify_legacy_pdf(tags=[], uploader_kind="bot") == "student"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind=None, adapter_name="telethon") == "student"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind=None, adapter_name="github_mai") == "student"
    assert svc.classify_legacy_pdf(
        tags=["scraper", "photo-material"], uploader_kind=None, adapter_name="teacher_reviews",
        source_url="https://mai-sten.online/prepods/03/gridin/",
    ) == "student"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind="scraper", source_url="mai-sten.online/prepods/03/") == "student"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind="scraper", source_url="t.me/mai_chat/123") == "student"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind="scraper", source_url="mai.ru/publications/1.pdf") == "official"
    assert svc.classify_legacy_pdf(tags=["scraper"], uploader_kind="scraper", source_url="not a valid url") == "student"

    assert svc.parse_github_owner_repo("https://raw.githubusercontent.com/C4be/MAI-Labs/main/a.pdf") == ("C4be", "MAI-Labs")
    assert svc.parse_github_owner_repo("https://github.com/C4be/MAI-Labs/blob/main/a.pdf") == ("C4be", "MAI-Labs")
    assert svc.parse_github_owner_repo("https://mai.ru/a.pdf") == ("", "")
    assert svc.is_pdf_magic(b"%PDF-1.7\n...") is True
    assert svc.is_pdf_magic(b"\xef\xbb\xbf  %PDF-1.4\n...") is True
    assert svc.is_pdf_magic(b"<html>404</html>") is False
    assert svc.is_pdf_magic(b"PK\x03\x04docx") is False
    assert svc.is_pdf_magic(b"") is False

    pool = [
        *[_cand(i, i, "official", f"o/{i}.pdf") for i in range(1, 15)],
        *[_cand(100 + i, 100 + i, "student", f"s/{i}.pdf", source_kind="scan") for i in range(1, 8)],
        *[_cand(200 + i, 200 + i, "student", f"p/{i}.pdf", source_kind="photo") for i in range(1, 8)],
    ]
    canary = svc.select_canary_candidates(pool, max_official=10, max_student=10)
    assert sum(1 for c in canary if c.category == "official") == 10
    assert sum(1 for c in canary if c.category == "student") == 10
    assert sum(1 for c in canary if c.category == "student" and c.source_kind == "photo") == 5
    assert sum(1 for c in canary if c.category == "student" and c.source_kind == "scan") == 5


def test_official_pdf_and_non_pdf_magic() -> None:
    pdf_bytes = _make_pdf(pages=2, with_pii=False) if _has_fitz() else b"%PDF-1.4\nfake-official"
    html_bytes = b"<html><body>Not a PDF</body></html>"
    fminio = _FakeMinio({"official/doc1.pdf": pdf_bytes, "official/bad.pdf": html_bytes})
    eng = _FakeEngine(
        {
            10: _row(10, 100, "official/doc1.pdf", hashlib.sha256(pdf_bytes).hexdigest(), len(pdf_bytes)),
            11: _row(11, 101, "official/bad.pdf", hashlib.sha256(html_bytes).hexdigest(), len(html_bytes)),
        }
    )
    c_ok = _cand(10, 100, "official", "official/doc1.pdf", size=len(pdf_bytes))
    c_bad = _cand(11, 101, "official", "official/bad.pdf", size=len(html_bytes))

    ctx_prev = (
        mock.patch.object(binary_sanitizer, "generate_webp_previews", return_value=[_sample_webp(), _sample_webp()])
        if not _has_fitz()
        else mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: None)
    )
    with mock.patch.object(svc, "storage", fminio), ctx_prev:
        res_ok = svc.process_legacy_pdf(c_ok, engine=eng)  # type: ignore[arg-type]
        res_bad = svc.process_legacy_pdf(c_bad, engine=eng)  # type: ignore[arg-type]

    assert res_ok.status == "skipped_official" and res_ok.preview_status == "ready" and res_ok.preview_pages == 2
    assert eng.rows[10]["sanitization_status"] == "skipped_official"
    assert eng.rows[10]["storage_key"] == "official/doc1.pdf" and eng.rows[10]["legacy_storage_key"] is None
    assert fminio.objects["preview/10/p1.webp"][:4] == b"RIFF" and "preview/10/p2.webp" in fminio.objects

    assert res_bad.status == "skipped_official_unsupported"
    assert eng.rows[11]["sanitization_status"] == "skipped_official" and eng.rows[11]["preview_status"] == "unsupported"
    assert eng.rows[11]["storage_key"] == "official/bad.pdf" and "preview/11/p1.webp" not in fminio.objects

    if _has_fitz():
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
            tf.write(b"Plain text is not a PDF\n")
            txt_path = tf.name
        try:
            assert binary_sanitizer.generate_webp_previews(b"", "pdf", source_path=txt_path) == []
        finally:
            Path(txt_path).unlink(missing_ok=True)


def test_student_pdf_sanitized_clean_zero_pii() -> None:
    has_fitz = _has_fitz()
    raw_pdf = _make_pdf(pages=2, with_pii=True) if has_fitz else b"%PDF-1.4\nstudent-raw-pii"
    raw_sha = hashlib.sha256(raw_pdf).hexdigest()
    fminio = _FakeMinio({"tg/student_20.pdf": raw_pdf})
    eng = _FakeEngine({20: _row(20, 200, "tg/student_20.pdf", raw_sha, len(raw_pdf))})
    cand = _cand(20, 200, "student", "tg/student_20.pdf", size=len(raw_pdf), fhash=raw_sha, tags=("scraper", "anonymous-source"))

    if has_fitz:
        with mock.patch.object(svc, "storage", fminio):
            res = svc.process_legacy_pdf(cand, engine=eng)  # type: ignore[arg-type]
    else:
        san_ok = binary_sanitizer.SanitizeResult(
            ok=True, status="clean", clean_bytes=b"%PDF-1.4\nstudent-clean", ext="pdf",
            mime_type="application/pdf", redactions_count=3, pages_count=2,
        )
        with (
            mock.patch.object(svc, "storage", fminio),
            mock.patch.object(binary_sanitizer.BinarySanitizer, "sanitize", return_value=san_ok),
            mock.patch.object(binary_sanitizer, "generate_webp_previews", return_value=[_sample_webp(), _sample_webp()]),
        ):
            res = svc.process_legacy_pdf(cand, engine=eng)  # type: ignore[arg-type]

    assert res.status == "clean", res
    row = eng.rows[20]
    assert row["sanitization_status"] == "clean" and row["storage_key"].startswith("clean/")
    assert row["legacy_storage_key"] == "tg/student_20.pdf" and row["original_sha256"] == raw_sha
    assert row["preview_status"] == "ready" and row["preview_pages"] == 2
    assert "tg/student_20.pdf" in fminio.objects and "preview/20/p1.webp" in fminio.objects
    assert row["size"] == len(fminio.objects[row["storage_key"]])

    if has_fitz:
        fitz = binary_sanitizer._import_pymupdf()
        doc = fitz.open(stream=fminio.objects[row["storage_key"]], filetype="pdf")
        full_text = "\n".join(page.get_text("text") or "" for page in doc)
        doc.close()
        assert residual_pii(full_text) == [], f"Остаточные ПДн: {residual_pii(full_text)}"
        assert "М8О-307Б-22" not in full_text and "petrov.student@gmail.com" not in full_text


def test_student_failures_stay_legacy_without_preview() -> None:
    enc_pdf = _make_pdf(pages=1, encrypted=True) if _has_fitz() else b"%PDF-1.4\nenc"
    dup_pdf = b"%PDF-1.4\nclean-dup"
    dup_sha = hashlib.sha256(dup_pdf).hexdigest()
    fminio = _FakeMinio(
        {
            "s/enc.pdf": enc_pdf, "s/pii.pdf": b"%PDF-1.4\npii", "s/big.pdf": b"%PDF-1.4\nbig",
            "s/dup.pdf": b"%PDF-1.4\ndup", "s/notpdf.pdf": b"PK\x03\x04not-a-pdf",
        }
    )
    eng = _FakeEngine(
        {
            30: _row(30, 300, "s/enc.pdf", "h30"), 31: _row(31, 301, "s/pii.pdf", "h31"),
            32: _row(32, 302, "s/big.pdf", "h32"), 33: _row(33, 303, "s/dup.pdf", "h33"),
            34: _row(34, 304, "s/notpdf.pdf", "h34"), 99: _row(99, 999, "clean/ex.pdf", dup_sha, san="clean"),
        }
    )

    with mock.patch.object(svc, "storage", fminio):
        c30 = _cand(30, 300, "student", "s/enc.pdf", fhash="h30")
        if _has_fitz():
            r30 = svc.process_legacy_pdf(c30, engine=eng)  # type: ignore[arg-type]
        else:
            with mock.patch.object(
                binary_sanitizer.BinarySanitizer, "sanitize",
                return_value=binary_sanitizer.SanitizeResult(ok=False, status="failed", clean_bytes=None, ext="pdf", mime_type="application/pdf", note="encrypted"),
            ):
                r30 = svc.process_legacy_pdf(c30, engine=eng)  # type: ignore[arg-type]
        assert r30.status == "sanitizer_failed" and r30.reason == "encrypted"

        with mock.patch.object(
            binary_sanitizer.BinarySanitizer, "sanitize",
            return_value=binary_sanitizer.SanitizeResult(ok=False, status="failed", clean_bytes=None, ext="pdf", mime_type="application/pdf", note="residual_pii", residual_pii=["phone"]),
        ):
            r31 = svc.process_legacy_pdf(_cand(31, 301, "student", "s/pii.pdf", fhash="h31"), engine=eng)  # type: ignore[arg-type]
        assert r31.status == "sanitizer_failed" and r31.residual_pii == ["phone"]

        with mock.patch.object(
            binary_sanitizer.BinarySanitizer, "sanitize",
            return_value=binary_sanitizer.SanitizeResult(ok=False, status="manual_review", clean_bytes=None, ext="pdf", mime_type="application/pdf", note="too_many_pages", pages_count=250),
        ):
            r32 = svc.process_legacy_pdf(_cand(32, 302, "student", "s/big.pdf", fhash="h32"), engine=eng)  # type: ignore[arg-type]
        assert r32.status == "sanitizer_manual_review" and r32.pages_count == 250

        with mock.patch.object(
            binary_sanitizer.BinarySanitizer, "sanitize",
            return_value=binary_sanitizer.SanitizeResult(ok=True, status="clean", clean_bytes=dup_pdf, ext="pdf", mime_type="application/pdf"),
        ):
            r33 = svc.process_legacy_pdf(_cand(33, 303, "student", "s/dup.pdf", fhash="h33"), engine=eng)  # type: ignore[arg-type]
        assert r33.status == "duplicate_clean_hash" and r33.duplicate_of == 999

        r34 = svc.process_legacy_pdf(_cand(34, 304, "student", "s/notpdf.pdf", fhash="h34"), engine=eng)  # type: ignore[arg-type]
        assert r34.status == "not_pdf_magic"

    for fid in (30, 31, 32, 33, 34):
        assert eng.rows[fid]["sanitization_status"] == "legacy"
        assert eng.rows[fid]["preview_status"] == "none"
        assert f"preview/{fid}/p1.webp" not in fminio.objects

    # Гонка UNIQUE(file_hash): IntegrityError на UPDATE должен стать duplicate_clean_hash + очистить MinIO
    race_pdf = b"%PDF-1.4\nrace-clean"
    fminio_race = _FakeMinio({"s/race.pdf": b"%PDF-1.4\nrace-raw"})
    eng_race = _FakeEngine({35: _row(35, 305, "s/race.pdf", "h35")})

    class _RaceConn(_FakeConn):
        def execute(self, stmt, params=None):
            sql = " ".join(str(stmt).split())
            if "SET legacy_storage_key = COALESCE" in sql:
                self._state[999] = _row(999, 999, "clean/win.pdf", params["clean_sha"], len(race_pdf), san="clean")
                raise IntegrityError(sql, params, Exception("uq_material_files_file_hash"))
            return super().execute(stmt, params)

    eng_race.begin = lambda: contextmanager(lambda: (yield _RaceConn(eng_race.rows)))()  # type: ignore[method-assign]
    with (
        mock.patch.object(svc, "storage", fminio_race),
        mock.patch.object(binary_sanitizer.BinarySanitizer, "sanitize", return_value=binary_sanitizer.SanitizeResult(ok=True, status="clean", clean_bytes=race_pdf, ext="pdf", mime_type="application/pdf")),
        mock.patch.object(binary_sanitizer, "generate_webp_previews", return_value=[_sample_webp()]),
    ):
        r35 = svc.process_legacy_pdf(_cand(35, 305, "student", "s/race.pdf", fhash="h35"), engine=eng_race)  # type: ignore[arg-type]
    assert r35.status == "duplicate_clean_hash" and r35.duplicate_of == 999
    assert list(fminio_race.objects.keys()) == ["s/race.pdf"] and eng_race.rows[35]["sanitization_status"] == "legacy"

    # Студенческий clean при сбое превью -> clean_preview_failed (попадает в отчёт проблем)
    fminio_pf = _FakeMinio({"s/pf.pdf": b"%PDF-1.4\npf-raw"})
    eng_pf = _FakeEngine({36: _row(36, 306, "s/pf.pdf", "h36")})
    with (
        mock.patch.object(svc, "storage", fminio_pf),
        mock.patch.object(binary_sanitizer.BinarySanitizer, "sanitize", return_value=binary_sanitizer.SanitizeResult(ok=True, status="clean", clean_bytes=b"%PDF-1.4\npf-ok", ext="pdf", mime_type="application/pdf")),
        mock.patch.object(binary_sanitizer, "generate_webp_previews", return_value=[]),
    ):
        r36 = svc.process_legacy_pdf(_cand(36, 306, "student", "s/pf.pdf", fhash="h36"), engine=eng_pf)  # type: ignore[arg-type]
    assert r36.status == "clean_preview_failed" and eng_pf.rows[36]["sanitization_status"] == "clean" and eng_pf.rows[36]["preview_status"] == "failed"


def test_checkpoint_idempotency_and_rollback() -> None:
    raw_off, raw_stu, clean_stu, raw_fail = b"%PDF-1.4\noff50", b"%PDF-1.4\nstu51", b"%PDF-1.4\nstu51-ok", b"%PDF-1.4\nfail52"
    fminio = _FakeMinio({"o/50.pdf": raw_off, "s/51.pdf": raw_stu, "s/52.pdf": raw_fail})
    eng = _FakeEngine(
        {
            50: _row(50, 500, "o/50.pdf", hashlib.sha256(raw_off).hexdigest(), len(raw_off)),
            51: _row(51, 501, "s/51.pdf", hashlib.sha256(raw_stu).hexdigest(), len(raw_stu)),
            52: _row(52, 502, "s/52.pdf", hashlib.sha256(raw_fail).hexdigest(), len(raw_fail)),
        }
    )
    cands = [
        _cand(50, 500, "official", "o/50.pdf", size=len(raw_off)),
        _cand(51, 501, "student", "s/51.pdf", size=len(raw_stu)),
        _cand(52, 502, "student", "s/52.pdf", size=len(raw_fail)),
    ]

    def _fake_load(_engine, **_kw):
        return [c for c in cands if eng.rows[c.file_id]["sanitization_status"] == "legacy"]

    def _fake_san(data: bytes, **_kw):
        if data == raw_stu:
            return binary_sanitizer.SanitizeResult(ok=True, status="clean", clean_bytes=clean_stu, ext="pdf", mime_type="application/pdf", redactions_count=2, pages_count=1)
        return binary_sanitizer.SanitizeResult(ok=False, status="failed", clean_bytes=None, ext="pdf", mime_type="application/pdf", note="residual_pii", residual_pii=["email"])

    staged_deletes: list[str] = []

    def _fake_stage_del(_conn, *, storage_key: str, **_kw):
        staged_deletes.append(storage_key)
        fminio.remove(storage_key)
        return f"del:{storage_key}"

    with tempfile.TemporaryDirectory() as tmpdir:
        ckpt, rep = Path(tmpdir) / "ckpt.json", Path(tmpdir) / "report.json"
        with (
            mock.patch.object(svc, "storage", fminio),
            mock.patch.object(svc, "load_legacy_pdf_candidates", side_effect=_fake_load),
            mock.patch.object(binary_sanitizer.BinarySanitizer, "sanitize", side_effect=_fake_san),
            mock.patch.object(binary_sanitizer, "generate_webp_previews", return_value=[_sample_webp()]),
            mock.patch.object(svc, "stage_delete_minio_object_sync", side_effect=_fake_stage_del),
            mock.patch.object(svc, "drain_outbox_sync_best_effort", return_value=None),
        ):
            r1 = cli.run_backfill(eng, apply=True, stage="all", checkpoint_path=ckpt, report_path=rep)  # type: ignore[arg-type]
            assert r1["processed_now"] == 3 and r1["counts"]["skipped_official"] == 1
            assert r1["counts"]["clean"] == 1 and r1["counts"]["sanitizer_failed"] == 1
            assert len(r1["skipped_and_failed"]) == 1 and r1["skipped_and_failed"][0]["file_id"] == 52
            assert json.loads(rep.read_text(encoding="utf-8"))["checkpoint_issues_total"] == 1

            r2 = cli.run_backfill(eng, apply=False, stage="all", checkpoint_path=ckpt, report_path=rep)  # type: ignore[arg-type]
            assert r2["new_unprocessed_candidates"] == 0 and r2["skipped_checkpoint"] == 1
            r3 = cli.run_backfill(eng, apply=True, stage="all", checkpoint_path=ckpt, report_path=rep)  # type: ignore[arg-type]
            assert r3["processed_now"] == 0 and r3["new_unprocessed_candidates"] == 0

            clean_key_51 = eng.rows[51]["storage_key"]
            rb = cli.run_rollback(eng, file_ids=[50, 51], material_ids=[], checkpoint_path=ckpt, report_path=rep)  # type: ignore[arg-type]
            assert rb["counts"]["rolled_back"] == 2
            assert eng.rows[50]["sanitization_status"] == "legacy" and eng.rows[50]["preview_status"] == "none"
            assert eng.rows[51]["sanitization_status"] == "legacy" and eng.rows[51]["storage_key"] == "s/51.pdf"
            assert eng.rows[51]["legacy_storage_key"] is None and clean_key_51 in staged_deletes
            assert "preview/50/p1.webp" in staged_deletes and "preview/51/p1.webp" in staged_deletes
            assert "o/50.pdf" in fminio.objects and "s/51.pdf" in fminio.objects
            ckpt_after = cli.load_checkpoint(ckpt)["processed"]
            assert "50" not in ckpt_after and "51" not in ckpt_after

    assert "torch" not in sys.modules and "sentence_transformers" not in sys.modules


def test_workers_broken_pool_and_rollback_guards() -> None:
    cands = [_cand(i, 700 + i, "student", f"s/{i}.pdf") for i in (61, 62, 63, 64)]
    eng = _FakeEngine({i: _row(i, 700 + i, f"s/{i}.pdf", f"h{i}") for i in (61, 62, 63, 64)})

    class _BrokenPool:
        def __init__(self, **_kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def submit(self, _fn, c):
            fut: Future = Future()
            if c.file_id == 61:
                fut.set_result(svc.BackfillItemResult(file_id=61, material_id=761, category="student", status="clean", sanitization_status="clean", preview_status="ready", preview_pages=1, redactions_count=2))
            else:
                fut.set_exception(BrokenProcessPool("child killed"))
            return fut

    serial_calls: list[int] = []

    def _fake_serial(c, **_kw):
        serial_calls.append(c.file_id)
        return svc.BackfillItemResult(file_id=c.file_id, material_id=c.material_id, category=c.category, status="clean", sanitization_status="clean", preview_status="ready", preview_pages=1, redactions_count=1)

    with tempfile.TemporaryDirectory() as tmpdir:
        ckpt, rep = Path(tmpdir) / "ckpt.json", Path(tmpdir) / "rep.json"
        with (
            mock.patch.object(svc, "load_legacy_pdf_candidates", return_value=cands),
            mock.patch.object(cli, "ProcessPoolExecutor", _BrokenPool),
            mock.patch.object(svc, "process_legacy_pdf", side_effect=_fake_serial),
        ):
            r_apply = cli.run_backfill(eng, apply=True, stage="all", workers=2, checkpoint_path=ckpt, report_path=rep)  # type: ignore[arg-type]
        assert serial_calls == [62, 63, 64], f"Ожидался допрогон 62..64, получено {serial_calls}"
        assert r_apply["checkpoint_summary"]["total"] == 4 and r_apply["checkpoint_summary"]["by_status"]["clean"] == 4
        assert r_apply["checkpoint_summary"]["redactions_total"] == 5 and r_apply["checkpoint_summary"]["previews_ready"] == 4

        # Повторный --dry-run с preserve_apply_report=True НЕ затирает боевой apply-отчёт
        with mock.patch.object(svc, "load_legacy_pdf_candidates", return_value=[]):
            r_dry = cli.run_backfill(eng, apply=False, stage="all", checkpoint_path=ckpt, report_path=rep, preserve_apply_report=True)  # type: ignore[arg-type]
        assert r_dry.get("report_preserved") is True and r_dry["checkpoint_summary"]["total"] == 4
        assert json.loads(rep.read_text(encoding="utf-8"))["mode"] == "apply"

    # Защита отката от W2-02b (.md в legacy_storage_key не должен восстанавливаться под видом PDF)
    fminio = _FakeMinio({"legacy/old.md": b"# Markdown note", "clean/new.pdf": b"%PDF-1.4\nnew"})
    eng_w2 = _FakeEngine({77: {**_row(77, 770, "clean/new.pdf", "h77", san="clean"), "legacy_storage_key": "legacy/old.md", "preview_status": "ready", "preview_pages": 1}})
    with mock.patch.object(svc, "storage", fminio):
        rb = svc.rollback_legacy_pdf(77, engine=eng_w2)  # type: ignore[arg-type]
    assert rb.status == "not_rollbackable" and rb.note == "legacy_backup_not_pdf"
    assert eng_w2.rows[77]["storage_key"] == "clean/new.pdf" and eng_w2.rows[77]["sanitization_status"] == "clean"


def test_live_e2e_and_rollback() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1" or not _has_fitz():
        print("  SKIP live_e2e_and_rollback: SKIP_LIVE_DB=1 или нет pymupdf")
        return

    import httpx
    from sqlalchemy import create_engine, text

    try:
        engine = create_engine(svc.sync_db_url(), future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP live_e2e_and_rollback: БД недоступна ({type(exc).__name__})")
        return

    http_ok = False
    try:
        with httpx.Client(base_url=API_BASE, timeout=10.0) as hc:
            http_ok = hc.get("/health/ready").status_code == 200
    except Exception:  # noqa: BLE001
        http_ok = False

    from app import storage
    from app.redis_client import get_sync_redis

    r_cli = get_sync_redis(decode_responses=True)
    budget_before = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
    tag = uuid.uuid4().hex[:10]
    off_pdf, stu_pdf = _make_pdf(pages=2, with_pii=False), _make_pdf(pages=2, with_pii=True)
    off_key, stu_key = f"legacy_test_b1/{tag}_off.pdf", f"legacy_test_b1/{tag}_stu.pdf"
    off_sha, stu_sha = hashlib.sha256(off_pdf).hexdigest(), hashlib.sha256(stu_pdf).hexdigest()
    mids: list[int] = []
    extra_keys: list[str] = [off_key, stu_key]
    try:
        storage.upload(off_key, off_pdf, "application/pdf")
        storage.upload(stu_key, stu_pdf, "application/pdf")
        with engine.begin() as conn:
            mid_off = int(conn.execute(text(
                "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, "
                "score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                "VALUES (:t, 'Официальное пособие МАИ', 'Физика', 'Институт №8', '', 'lecture', "
                "ARRAY['scraper'], 0, 0, 0, 'ready', 'approved', 'scraper', now(), now()) RETURNING id"
            ), {"t": f"B1 Live Official {tag}"}).scalar_one())
            fid_off = int(conn.execute(text(
                "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash, "
                "original_ext, sanitization_status, preview_status, preview_pages) "
                "VALUES (:m, 'off.pdf', :k, :sz, 'application/pdf', :h, 'pdf', 'legacy', 'none', 0) RETURNING id"
            ), {"m": mid_off, "k": off_key, "sz": len(off_pdf), "h": off_sha}).scalar_one())
            mid_stu = int(conn.execute(text(
                "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, "
                "score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                "VALUES (:t, 'Открытый студенческий архив МАИ', 'Физика', 'Институт №8', '', 'lab', "
                "ARRAY['scraper', 'anonymous-source'], 0, 0, 0, 'ready', 'approved', 'scraper', now(), now()) RETURNING id"
            ), {"t": f"B1 Live Student {tag}"}).scalar_one())
            fid_stu = int(conn.execute(text(
                "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash, "
                "original_ext, sanitization_status, preview_status, preview_pages) "
                "VALUES (:m, 'stu.pdf', :k, :sz, 'application/pdf', :h, 'pdf', 'legacy', 'none', 0) RETURNING id"
            ), {"m": mid_stu, "k": stu_key, "sz": len(stu_pdf), "h": stu_sha}).scalar_one())
            mids.extend([mid_off, mid_stu])

        with tempfile.TemporaryDirectory() as tmpdir:
            ckpt, rep = Path(tmpdir) / "live_ckpt.json", Path(tmpdir) / "live_rep.json"
            res = cli.run_backfill(engine, apply=True, stage="all", file_ids=[fid_off, fid_stu], checkpoint_path=ckpt, report_path=rep)
            assert res["counts"].get("skipped_official") == 1 and res["counts"].get("clean") == 1, res

            with engine.connect() as conn:
                r_off = conn.execute(text("SELECT * FROM material_files WHERE id = :f"), {"f": fid_off}).mappings().one()
                r_stu = conn.execute(text("SELECT * FROM material_files WHERE id = :f"), {"f": fid_stu}).mappings().one()
            assert r_off["sanitization_status"] == "skipped_official" and r_off["storage_key"] == off_key and r_off["preview_pages"] == 2
            assert r_stu["sanitization_status"] == "clean" and str(r_stu["storage_key"]).startswith("clean/")
            assert r_stu["legacy_storage_key"] == stu_key and r_stu["original_sha256"] == stu_sha and r_stu["preview_pages"] == 2
            extra_keys.extend([str(r_stu["storage_key"]), f"preview/{fid_off}/p1.webp", f"preview/{fid_off}/p2.webp", f"preview/{fid_stu}/p1.webp", f"preview/{fid_stu}/p2.webp"])

            if http_ok:
                with httpx.Client(base_url=API_BASE, timeout=15.0) as hc:
                    for mid, fid in ((mid_off, fid_off), (mid_stu, fid_stu)):
                        pr = hc.get(f"/materials/{mid}/files/{fid}/preview/1")
                        assert pr.status_code == 200 and pr.headers.get("content-type", "").startswith("image/webp")
                        assert pr.content[:4] == b"RIFF" and pr.content[8:12] == b"WEBP"
                        dl = hc.get(f"/materials/files/{fid}/download")
                        assert dl.status_code == 200 and dl.content.startswith(b"%PDF-")

            rb = cli.run_rollback(engine, file_ids=[fid_off, fid_stu], material_ids=[], checkpoint_path=ckpt, report_path=rep)
            assert rb["counts"].get("rolled_back") == 2, rb
            with engine.connect() as conn:
                for fid, exp_key in ((fid_off, off_key), (fid_stu, stu_key)):
                    row = conn.execute(text("SELECT storage_key, legacy_storage_key, sanitization_status, preview_status FROM material_files WHERE id = :f"), {"f": fid}).mappings().one()
                    assert row["storage_key"] == exp_key and row["legacy_storage_key"] is None
                    assert row["sanitization_status"] == "legacy" and row["preview_status"] == "none"
            if http_ok:
                from app.config import settings
                with httpx.Client(base_url=API_BASE, timeout=15.0) as hc:
                    assert hc.get(f"/materials/{mid_off}/files/{fid_off}/preview/1").status_code in (403, 404)
                    assert hc.get(f"/materials/files/{fid_stu}/download").status_code in (403, 404)
                    assert hc.get(f"/materials/{mid_stu}").json()["files"][0].get("sanitization_status") == "legacy"
                    if settings.admin_api_token:
                        adm = hc.get(f"/materials/files/{fid_stu}/download", headers={"X-Admin-Token": settings.admin_api_token})
                        assert adm.status_code == 200 and adm.content.startswith(b"%PDF-")

        budget_after = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
        assert budget_after == budget_before, f"Дельта llm_budget != 0: {budget_before} -> {budget_after}"
    finally:
        with engine.begin() as conn:
            if mids:
                conn.execute(text("DELETE FROM outbox_events WHERE (payload->>'material_id')::int = ANY(:mids)"), {"mids": mids})
                conn.execute(text("DELETE FROM materials WHERE id = ANY(:mids)"), {"mids": mids})
        for key in set(extra_keys):
            try: storage.remove(key)
            except Exception: pass


def main() -> int:
    tests = [
        ("classification_and_helpers", test_classification_and_helpers),
        ("official_pdf_and_non_pdf_magic", test_official_pdf_and_non_pdf_magic),
        ("student_pdf_sanitized_clean_zero_pii", test_student_pdf_sanitized_clean_zero_pii),
        ("student_failures_stay_legacy_without_preview", test_student_failures_stay_legacy_without_preview),
        ("checkpoint_idempotency_and_rollback", test_checkpoint_idempotency_and_rollback),
        ("workers_broken_pool_and_rollback_guards", test_workers_broken_pool_and_rollback_guards),
        ("live_e2e_and_rollback", test_live_e2e_and_rollback),
    ]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(tests) - failed}/{len(tests)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
