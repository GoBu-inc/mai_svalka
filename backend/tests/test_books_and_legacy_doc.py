"""Тесты Milestone 1B: книги >12 стр., конвертация .doc (LibreOffice watchdog), очереди bulk-fast/bulk.

Автономный сьют (работает без сети и без torch):
  docker compose exec -T backend python -m tests.test_books_and_legacy_doc
"""
from __future__ import annotations

import asyncio
import io
import os
import shutil
import signal
import sys
import tempfile
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _t: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from app import worker, worker_consts, worker_pipeline, worker_relay, worker_sanitization  # noqa: E402
from app.services import binary_sanitizer, extractors, materials_service, outbox, ugc_validation  # noqa: E402
from app.services import worker_doc_convert as doc_conv  # noqa: E402
from app.services.binary_sanitizer import pdf_sanitizer  # noqa: E402

_DEJAVU_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _has_fitz() -> bool:
    try:
        binary_sanitizer._import_pymupdf()
        return True
    except ImportError:
        return False


def test_select_pages_to_check_and_large_books() -> None:
    assert binary_sanitizer.select_pages_to_check(0) == set()
    assert binary_sanitizer.select_pages_to_check(12) == set(range(12))
    assert binary_sanitizer.select_pages_to_check(13) == {0, 1, 2, 3, 4, 10, 11, 12}
    assert binary_sanitizer.select_pages_to_check(250) == {0, 1, 2, 3, 4, 247, 248, 249}

    if not _has_fitz():
        print("  SKIP fitz-проверки книг: PyMuPDF недоступен")
        return

    fitz = binary_sanitizer._import_pymupdf()
    fkw = {"fontname": "dejavu", "fontfile": _DEJAVU_FONT} if Path(_DEJAVU_FONT).is_file() else {}

    # 1) Векторная книга > 200 стр. (220 стр.) — НЕ уходит в too_many_pages, чистит края.
    doc = fitz.open()
    for pno in range(220):
        page = doc.new_page()
        page.insert_text((50, 72), f"Учебник по физике, глава {pno + 1}, закон Ома.", fontsize=11, **fkw)
        if pno == 0:
            page.insert_text((50, 110), "Email: student.book@gmail.com", fontsize=11, **fkw)
        elif pno == 100:
            page.insert_text((50, 110), "Середина книги без редактирования: +7 999 000 11 22", fontsize=11, **fkw)
        elif pno == 219:
            page.insert_text((50, 110), "Группа М8О-307Б-22", fontsize=11, **fkw)
    big_pdf = doc.tobytes()
    doc.close()

    res = binary_sanitizer.sanitize_binary(big_pdf, filename="physics_book.pdf", anonymous=True)
    assert res.ok is True and res.status == "clean", res
    assert res.pages_count == 220
    assert res.clean_bytes is not None

    clean_doc = fitz.open(stream=res.clean_bytes, filetype="pdf")
    try:
        assert "student.book@gmail.com" not in clean_doc[0].get_text("text")
        assert "М8О-307Б-22" not in clean_doc[219].get_text("text")
        # Середина книги (стр. 100) не трогалась
        assert "+7 999 000 11 22" in clean_doc[100].get_text("text")
    finally:
        clean_doc.close()

    # 2) Скан-книга > 25 стр. (30 стр.) — НЕ уходит в scan_too_many_pages, проверяет только edge_pages.
    sdoc = fitz.open()
    for _ in range(30):
        sdoc.new_page(width=400, height=300)
    scan_30_pdf = sdoc.tobytes()
    sdoc.close()

    seen_page_indices: list[set[int] | None] = []

    def _fake_ocr_pages(src_path: str, *, fitz, page_indices, **kw):  # noqa: ANN001
        seen_page_indices.append(page_indices)
        d = fitz.open(src_path)
        n = int(d.page_count)
        out = d.tobytes()
        d.close()
        return out, n, [], 2

    with patch.object(binary_sanitizer, "_rasterize_and_ocr_pdf_pages", side_effect=_fake_ocr_pages):
        sres = binary_sanitizer.sanitize_binary(scan_30_pdf, filename="scan_book.pdf", anonymous=True)
    assert sres.ok is True and sres.status == "clean", sres
    assert seen_page_indices == [{0, 1, 2, 3, 4, 27, 28, 29}], seen_page_indices

    # 3) Фикс pdf_sanitizer.py:420 — при пустом bad_pages передаётся edge_pages (НИКОГДА None!).
    seen_fallback: list[set[int] | None] = []
    vec30 = fitz.open()
    for i in range(30):
        p = vec30.new_page()
        p.insert_text((50, 72), f"Лекция {i + 1}. Преобразование Фурье и метод Гаусса.", fontsize=11, **fkw)
    vec30_bytes = vec30.tobytes()
    vec30.close()

    def _fake_ocr_fallback(src_path: str, *, fitz, page_indices, **kw):  # noqa: ANN001
        seen_fallback.append(page_indices)
        return Path(src_path).read_bytes(), 30, [], 1

    verify_calls = {"n": 0}

    def _fake_verify(*a, **kw):  # noqa: ANN001
        verify_calls["n"] += 1
        if verify_calls["n"] == 1:
            return ["phone"], []
        return [], []

    with (
        patch.object(pdf_sanitizer, "_pdf_verify_text", side_effect=_fake_verify),
        patch.object(binary_sanitizer, "_rasterize_and_ocr_pdf_pages", side_effect=_fake_ocr_fallback),
    ):
        fres = binary_sanitizer.sanitize_binary(vec30_bytes, filename="book30.pdf", anonymous=True)
    assert fres.ok is True and fres.note == "ocr_fallback_clean", fres
    assert seen_fallback == [{0, 1, 2, 3, 4, 27, 28, 29}], seen_fallback

    # 4) HARD_SAFETY_PDF_PAGES = 1500
    assert worker_consts.HARD_SAFETY_PDF_PAGES == 1500
    fake_big_doc = SimpleNamespace(is_encrypted=False, needs_pass=False, page_count=1501, close=lambda: None)
    fake_fitz = SimpleNamespace(open=lambda **kw: fake_big_doc)
    with patch.object(binary_sanitizer, "_import_pymupdf", return_value=fake_fitz):
        hard_res = binary_sanitizer.sanitize_binary(b"%PDF-1.4\n1501p", filename="bomb.pdf", anonymous=True)
    assert hard_res.ok is False and hard_res.status == "manual_review" and hard_res.note == "too_many_pages"

    # 5) BUG-P1-04: 15-стр. скан-PDF с аннотацией на средней стр. 7 (index=6) -> annots == 0
    annot_doc = fitz.open()
    for pno in range(15):
        pg = annot_doc.new_page(width=400, height=300)
        if pno == 6:
            pg.add_text_annot((100, 100), "Секретный комментарий М8О-307Б-22")
    annot_pdf = annot_doc.tobytes()
    annot_doc.close()

    with patch.object(
        pdf_sanitizer,
        "_redact_pil_image",
        side_effect=lambda img, **_kw: (img, 0, []),
    ):
        # _rasterize_and_ocr_pdf_pages берёт _redact_pil_image через pkg_attr(binary_sanitizer)
        with patch.object(
            binary_sanitizer,
            "_redact_pil_image",
            side_effect=lambda img, **_kw: (img, 0, []),
        ):
            ares = binary_sanitizer.sanitize_binary(annot_pdf, filename="scan15_annot.pdf", anonymous=True)
    assert ares.ok is True and ares.status == "clean" and ares.clean_bytes is not None, ares
    check_adoc = fitz.open(stream=ares.clean_bytes, filetype="pdf")
    try:
        for idx in range(int(check_adoc.page_count)):
            assert list(check_adoc[idx].annots() or []) == [], f"аннотация осталась на стр. {idx}"
    finally:
        check_adoc.close()


def test_doc_conversion_watchdog_and_attempts_guard() -> None:
    # 1) Счётчик Redis doc_conv_attempts:{file_id} (TTL=3600, max=2) до запуска
    counts: dict[str, int] = {}
    ttls: dict[str, int] = {}

    class _FakeRedis:
        def incr(self, k: str) -> int:
            counts[k] = counts.get(k, 0) + 1
            return counts[k]

        def expire(self, k: str, ttl: int) -> bool:
            ttls[k] = ttl
            return True

    fake_redis = _FakeRedis()

    def _fake_popen_ok(cmd, **kwargs):  # noqa: ANN001
        assert "preexec_fn" not in kwargs, "preexec_fn запрещён!"
        assert kwargs.get("start_new_session") is True
        env = kwargs["env"]
        assert env["HOME"] == "/tmp" and env["XDG_CACHE_HOME"] == "/tmp/.cache"
        assert any(arg.startswith("-env:UserInstallation=file:///tmp/lo_prof_") for arg in cmd)
        out_idx = cmd.index("--outdir") + 1
        out_dir = Path(cmd[out_idx])
        in_stem = Path(cmd[-1]).stem
        (out_dir / f"{in_stem}.pdf").write_bytes(b"%PDF-1.4\nok")

        class _Proc:
            pid = 42424

            def poll(self):
                return 0

            def communicate(self, timeout=2):  # noqa: ARG002
                return b"", b""

            def wait(self, timeout=3):  # noqa: ARG002
                return 0

        return _Proc()

    with (
        patch.object(doc_conv, "get_sync_redis", return_value=fake_redis),
        patch.object(doc_conv.shutil, "which", return_value="/usr/bin/soffice"),
        patch.object(doc_conv.subprocess, "Popen", side_effect=_fake_popen_ok),
        patch.object(doc_conv, "_sum_pgid_rss_kib", return_value=120 * 1024),
    ):
        out1 = doc_conv.convert_legacy_doc_to_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", file_id=77)
        out2 = doc_conv.convert_legacy_doc_to_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", file_id=77)
        assert out1.startswith(b"%PDF-1.4") and out2.startswith(b"%PDF-1.4")
        assert ttls["doc_conv_attempts:77"] == 3600
        try:
            doc_conv.convert_legacy_doc_to_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", file_id=77)
            raise AssertionError("ожидался DocConversionAttemptsExceeded на 3-й попытке")
        except doc_conv.DocConversionAttemptsExceeded:
            pass

    # 2) Проверка _sum_pgid_rss_kib по реальной структуре /proc/<pid>/{stat,status}
    with tempfile.TemporaryDirectory() as proc_tmp:
        p1 = Path(proc_tmp) / "101"
        p2 = Path(proc_tmp) / "102"
        p3 = Path(proc_tmp) / "103"
        for d in (p1, p2, p3):
            d.mkdir()
        (p1 / "stat").write_text("101 (soffice.bin) S 1 555 555 0 0", encoding="utf-8")
        (p1 / "status").write_text("Name:\tsoffice.bin\nVmRSS:\t200000 kB\n", encoding="utf-8")
        (p2 / "stat").write_text("102 (helper (1)) S 101 555 555 0 0", encoding="utf-8")
        (p2 / "status").write_text("Name:\thelper\nVmRSS:\t300000 kB\n", encoding="utf-8")
        (p3 / "stat").write_text("103 (other) S 1 999 999 0 0", encoding="utf-8")
        (p3 / "status").write_text("Name:\tother\nVmRSS:\t999999 kB\n", encoding="utf-8")
        assert doc_conv._sum_pgid_rss_kib(555, proc_root=proc_tmp) == 500000

    # 3) Превышение RSS (>480 MiB) -> SIGKILL по pgid + очистка /tmp/lo_*
    killed: list[tuple[int, int]] = []

    class _SlowProc:
        pid = 51515

        def poll(self):
            return None

        def kill(self):
            killed.append((self.pid, 9))

        def wait(self, timeout=3):  # noqa: ARG002
            return -9

    with (
        patch.object(doc_conv, "get_sync_redis", return_value=_FakeRedis()),
        patch.object(doc_conv.shutil, "which", return_value="/usr/bin/soffice"),
        patch.object(doc_conv.subprocess, "Popen", return_value=_SlowProc()),
        patch.object(doc_conv, "_sum_pgid_rss_kib", return_value=500 * 1024),
        patch.object(doc_conv.os, "getpgid", return_value=51515, create=True),
        patch.object(doc_conv.os, "killpg", side_effect=lambda pg, sig: killed.append((pg, sig)), create=True),
    ):
        try:
            doc_conv.convert_legacy_doc_to_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", file_id=88, max_rss_mib=480)
            raise AssertionError("ожидался DocConversionOomOrTimeout при RSS > 480 MiB")
        except doc_conv.DocConversionOomOrTimeout:
            pass
        assert killed == [(51515, signal.SIGKILL)]

    # 4) purge_orphaned_lo_temps
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "lo_prof_abc").mkdir()
        (Path(td) / "lo_in_abc.doc").write_bytes(b"123")
        (Path(td) / "keep_other").write_bytes(b"ok")
        assert doc_conv.purge_orphaned_lo_temps(td) == 2
        assert (Path(td) / "keep_other").exists()
        assert not (Path(td) / "lo_prof_abc").exists()

    # 5) BUG-P1-01: дочерний процесс выходит с rc=0, а внучатый держит stdout/stderr открытыми
    if hasattr(os, "killpg"):
        import subprocess
        import time

        real_popen = subprocess.Popen
        grandchild_pid_file = Path(tempfile.gettempdir()) / f"gc_pid_{os.getpid()}.txt"
        grandchild_pid_file.unlink(missing_ok=True)

        def _spawn_with_grandchild(cmd, **kwargs):  # noqa: ANN001
            assert kwargs.get("stdout") is not subprocess.PIPE
            assert kwargs.get("stderr") is not subprocess.PIPE
            out_dir = cmd[cmd.index("--outdir") + 1]
            in_stem = Path(cmd[-1]).stem
            child_script = (
                "import pathlib, subprocess, sys, time; "
                "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                "stdout=sys.stdout, stderr=sys.stderr); "
                f"pathlib.Path({str(grandchild_pid_file)!r}).write_text(str(gc.pid)); "
                f"pathlib.Path({out_dir!r}, '{in_stem}.pdf').write_bytes(b'%PDF-1.4\\nok'); "
                "sys.exit(0)"
            )
            return real_popen([sys.executable, "-c", child_script], **kwargs)

        try:
            with (
                patch.object(doc_conv, "get_sync_redis", return_value=_FakeRedis()),
                patch.object(doc_conv.shutil, "which", return_value="/usr/bin/soffice"),
                patch.object(doc_conv.subprocess, "Popen", side_effect=_spawn_with_grandchild),
            ):
                t0 = time.monotonic()
                pdf_out = doc_conv.convert_legacy_doc_to_pdf(
                    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", file_id=99, timeout_sec=10
                )
                elapsed = time.monotonic() - t0
            assert pdf_out.startswith(b"%PDF-1.4") and elapsed < 5.0, elapsed
            gc_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.1)
            stat_path = Path(f"/proc/{gc_pid}/stat")
            if stat_path.is_file():
                st_txt = stat_path.read_text(encoding="utf-8", errors="ignore")
                st_state = st_txt[st_txt.rfind(")") + 2 :].split()[0]
                assert st_state == "Z", f"Внучатый процесс {gc_pid} всё ещё жив (state={st_state})!"
            else:
                try:
                    os.kill(gc_pid, 0)
                    raise AssertionError(f"Внучатый процесс {gc_pid} не был убит через killpg!")
                except ProcessLookupError:
                    pass
        finally:
            grandchild_pid_file.unlink(missing_ok=True)


def test_official_doc_pipeline_and_ugc_validation() -> None:
    # 1) ugc_validation: .doc принимается по _OLE_MAGIC, .xls/.ppt и маскированные OLE отклоняются
    ole_word = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"W\x00o\x00r\x00d\x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t"
    ole_xls = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"W\x00o\x00r\x00k\x00b\x00o\x00o\x00k"
    ole_ppt = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t\x00 \x00D\x00o\x00c\x00u\x00m\x00e\x00n\x00t"
    assert ugc_validation.detect_kind(ole_word, "lab.doc") == ugc_validation.KIND_DOC
    assert ugc_validation.detect_kind_from_head(ole_word, io.BytesIO(ole_word), "lab.doc") == ugc_validation.KIND_DOC
    assert ugc_validation.detect_kind(ole_xls, "sheet.xls") is None
    assert ugc_validation.detect_kind(ole_ppt, "pres.ppt") is None
    assert ugc_validation.detect_kind(ole_xls, "spoofed.doc") is None
    assert ugc_validation.detect_kind(ole_ppt, "spoofed.doc") is None

    # 2) Официальный .doc (quarantine_raw=False) в worker_pipeline._process -> clean/{mid}_{fid}.pdf + preview + index
    uploaded: dict[str, tuple[bytes, str]] = {}
    sql_calls: list[tuple[str, dict]] = []
    indexed: list[tuple[int, str, str]] = []

    class _FakeConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            sql_calls.append((sql, dict(params or {})))
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [], scalar=lambda: 0)

    class _FakeEngine:
        @contextmanager
        def begin(self):
            yield _FakeConn()

    fake_file_rec = {
        "id": 55,
        "filename": "lekcia.doc",
        "storage_key": "official/lekcia.doc",
        "raw_storage_key": None,
        "legacy_storage_key": None,
        "mime_type": "application/msword",
        "original_ext": "doc",
        "sanitization_status": "skipped_official",
        "preview_status": "none",
        "preview_pages": 0,
    }
    fake_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    fake_storage = SimpleNamespace(
        upload=lambda key, data, ct: uploaded.__setitem__(key, (bytes(data), ct)),
        remove=lambda key: uploaded.pop(key, None),
    )

    with (
        patch.object(worker, "_db_engine", return_value=_FakeEngine()),
        patch.object(worker, "storage", fake_storage),
        patch.object(worker, "_download", return_value=ole_word),
        patch.object(worker, "_resolve_file_record", return_value=dict(fake_file_rec)),
        patch.object(worker, "_resolve_file_info", return_value=(55, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Лекция", "moderation_status": "approved", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper"]),
        patch.object(worker, "update_status"),
        patch.object(worker_sanitization, "convert_legacy_doc_to_pdf", return_value=fake_pdf),
        patch.object(binary_sanitizer.BinarySanitizer, "sanitize", return_value=binary_sanitizer.SanitizeResult(ok=True, status="skipped_official", clean_bytes=fake_pdf, ext="pdf", mime_type="application/pdf")),
        patch.object(binary_sanitizer, "generate_webp_previews", return_value=[b"RIFF1234WEBP"]),
        patch.object(worker.extractors, "pdf_page_count", return_value=1),
        patch.object(worker.image_ocr, "extract_pdf_text", return_value=("Достаточный текст лекции по физике МАИ.", None)),
        patch.object(worker.image_ocr, "pdf_is_scan", return_value=False),
        patch.object(worker, "_index_text", side_effect=lambda mid, sk, txt, *a, **k: indexed.append((mid, sk, txt))),
    ):
        worker_pipeline._process(321, "official/lekcia.doc", reraise_transient=True)

    clean_keys = [k for k in uploaded if k.startswith("clean/") and k.endswith("/321_55.pdf")]
    assert len(clean_keys) == 1 and len(clean_keys[0].split("/")) == 3 and len(clean_keys[0].split("/")[1]) == 32
    assert uploaded[clean_keys[0]][1] == "application/pdf"
    assert "preview/55/p1.webp" in uploaded and uploaded["preview/55/p1.webp"][1] == "image/webp"
    assert any("mime_type = 'application/pdf'" in s and "original_ext = 'pdf'" in s for s, _ in sql_calls)
    assert indexed and indexed[0][0] == 321 and indexed[0][1] == clean_keys[0]

    # 3) Превышение попыток конвертации .doc -> status='ready', moderation_status='pending', indexing_notice_code='doc_legacy'
    statuses: list[tuple] = []
    mod_calls: list[tuple] = []
    with (
        patch.object(worker, "_db_engine", return_value=_FakeEngine()),
        patch.object(worker, "_download", return_value=ole_word),
        patch.object(worker, "_resolve_file_record", return_value=dict(fake_file_rec)),
        patch.object(worker, "_resolve_file_info", return_value=(55, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Лекция", "moderation_status": "approved", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper"]),
        patch.object(worker, "update_status", side_effect=lambda mid, st, err=None, **kw: statuses.append((mid, st, kw.get("indexing_notice_code")))),
        patch.object(worker, "_set_moderation_status", side_effect=lambda mid, st, note=None: mod_calls.append((mid, st))),
        patch.object(worker_sanitization, "convert_legacy_doc_to_pdf", side_effect=doc_conv.DocConversionAttemptsExceeded("limit")),
    ):
        worker_pipeline._process(321, "official/lekcia.doc", reraise_transient=True)

    assert mod_calls == [(321, "pending")]
    assert statuses[-1] == (321, "ready", "doc_legacy"), statuses


def test_bulk_fast_and_forced_doc_queue_routing() -> None:
    assert outbox._normalize_queue("bulk-fast") == "bulk-fast"
    assert outbox._normalize_queue("bulk") == "bulk"
    assert outbox._normalize_queue("high") == "high"
    assert outbox._normalize_queue(None) == "high"

    published: list[str] = []

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def connect(self):
            return None

    fake_app = SimpleNamespace(
        connection_for_write=lambda **_kw: _FakeConn(),
        send_task=lambda *a, **kw: published.append(kw["queue"]),
    )
    with patch.object(worker_relay, "_get_producer_app", return_value=fake_app):
        worker_relay.publish_index_material(1, "a.txt", queue="bulk-fast")
        worker_relay.publish_index_material(2, "b.pdf", queue="bulk")
        worker_relay.publish_index_material(3, "c.pdf", queue="high")
    assert published == ["bulk-fast", "bulk", "high"]

    assert extractors.resolve_bulk_queue(extractors.KIND_DOC) == "bulk"
    assert extractors.resolve_bulk_queue(extractors.KIND_PDF) == "bulk"
    assert extractors.resolve_bulk_queue(extractors.KIND_IMAGE) == "bulk"
    for light_kind in (
        extractors.KIND_CODE,
        extractors.KIND_TXT,
        extractors.KIND_DOCX,
        extractors.KIND_XLSX,
        extractors.KIND_PPTX,
        extractors.KIND_IPYNB,
        extractors.KIND_TEX,
    ):
        assert extractors.resolve_bulk_queue(light_kind) == "bulk-fast", light_kind

    # Проверка create_material_record: .doc принудительно в "bulk" даже при task_queue="high"
    staged_queues: list[str] = []

    class _FakeRes:
        def scalar_one_or_none(self):
            return 1

        def first(self):
            return None

    class _FakeAsyncDb:
        new: set = set()
        dirty: set = set()
        deleted: list = []

        def in_transaction(self):
            return False

        def add(self, obj):
            self._obj = obj

        async def flush(self):
            self._obj.id = 909

        async def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            if "INSERT INTO outbox_events" in sql and params:
                import json

                staged_queues.append(json.loads(params["payload"])["queue"])
            return _FakeRes()

        async def commit(self):
            return None

    async def _run_create() -> None:
        with (
            patch.object(materials_service, "resolve_material_links", return_value=materials_service.ResolvedLinks()),
            patch.object(materials_service, "find_duplicate_file", return_value=None),
            patch.object(materials_service, "bump_ai_cache_epoch", return_value=0),
            patch.object(materials_service, "_drain_outbox_after_commit", return_value=None),
            patch.object(materials_service.storage, "upload", lambda *a, **k: None),
        ):
            await materials_service.create_material_record(
                _FakeAsyncDb(),
                title="Старый doc",
                files=[("old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32, "application/msword")],
                task_queue="high",
            )
            await materials_service.create_material_record(
                _FakeAsyncDb(),
                title="Код",
                files=[("main.py", b"print('hi')\n", "text/x-python")],
                task_queue="bulk",
            )

    asyncio.run(_run_create())
    assert staged_queues == ["bulk", "bulk-fast"], staged_queues


def test_live_soffice_smoke_if_installed() -> None:
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_bin:
        print("  SKIP live_soffice_smoke: soffice не установлен в этом окружении")
        return
    # Создаём минимальный RTF с расширением .doc (LibreOffice Writer конвертирует его нативно)
    rtf_doc = rb"{\rtf1\ansi\deff0 {\fonttbl {\f0 Times New Roman;}} \f0\fs24 MAI Physics Lab 1}"
    pdf_bytes = doc_conv.convert_legacy_doc_to_pdf(rtf_doc, file_id=0, timeout_sec=30)
    assert pdf_bytes.startswith(b"%PDF") and len(pdf_bytes) > 500


CHECKS = [
    ("select_pages_to_check_and_large_books", test_select_pages_to_check_and_large_books),
    ("doc_conversion_watchdog_and_attempts_guard", test_doc_conversion_watchdog_and_attempts_guard),
    ("official_doc_pipeline_and_ugc_validation", test_official_doc_pipeline_and_ugc_validation),
    ("bulk_fast_and_forced_doc_queue_routing", test_bulk_fast_and_forced_doc_queue_routing),
    ("live_soffice_smoke_if_installed", test_live_soffice_smoke_if_installed),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
