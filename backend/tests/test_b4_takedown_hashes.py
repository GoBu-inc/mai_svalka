"""Автотесты Трека B.4: реестр `takedown_hashes` (SHA-256 + dHash ДО MinIO).

Совместим с `SKIP_LIVE_DB=1` (лёгкий CI без `torch`/`onnxruntime`/`pymupdf`)
и живым стендом (PostgreSQL + MinIO + HTTP). 0 вызовов DeepSeek.

Запуск:
  docker compose exec -T -e BACKEND_URL=http://127.0.0.1:8000 backend python -m tests.test_b4_takedown_hashes
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_b4_takedown_hashes
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
import time
import uuid
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import httpx  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.config import settings  # noqa: E402
from app.services import takedown_service as td  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
FORBIDDEN_ML = frozenset({"torch", "onnxruntime", "sentence_transformers", "transformers"})


def _make_contrast_image_a(size: tuple[int, int] = (480, 480)) -> Image.Image:
    img = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(img)
    w, h = size
    # Асимметричная крупная геометрия для стабильного dHash при ресайзе/JPEG.
    draw.rectangle((0, 0, int(w * 0.48), int(h * 0.6)), fill=(15, 20, 30))
    draw.rectangle((int(w * 0.58), int(h * 0.35), w, h), fill=(35, 70, 140))
    draw.polygon([(int(w * 0.1), int(h * 0.9)), (int(w * 0.45), int(h * 0.68)), (int(w * 0.52), int(h * 0.95))], fill=(180, 40, 40))
    return img


def _make_contrast_image_b(size: tuple[int, int] = (480, 480)) -> Image.Image:
    img = Image.new("RGB", size, (20, 20, 25))
    draw = ImageDraw.Draw(img)
    w, h = size
    # Инвертированная по балансу яркости сцена -> большой Hamming distance.
    draw.rectangle((int(w * 0.45), 0, w, int(h * 0.55)), fill=(250, 250, 240))
    draw.ellipse((int(w * 0.05), int(h * 0.05), int(w * 0.42), int(h * 0.48)), fill=(235, 220, 120))
    draw.rectangle((0, int(h * 0.62), int(w * 0.55), h), fill=(245, 245, 245))
    return img


def _img_bytes(img: Image.Image, fmt: str, **save_kwargs) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kwargs)
    return buf.getvalue()


def _make_minimal_pdf_bytes() -> bytes:
    # Минимальный валидный 1-страничный PDF с контрастным прямоугольником.
    stream = b"0.1 g 20 300 220 420 re f 0.85 g 280 80 250 300 re f"
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def test_no_ml_imports_and_validators() -> None:
    bad = sorted(FORBIDDEN_ML & {m.split(".")[0] for m in sys.modules})
    assert not bad, f"Загружены запрещённые ML-модули: {bad}"
    assert 0 <= int(settings.takedown_dhash_max_distance) <= 12

    sha = td.compute_file_sha256(b"hello world")
    assert len(sha) == 64 and sha == sha.lower()
    assert td.normalize_sha256(sha.upper()) == sha
    assert td.normalize_dhash("0123456789ABCDEF") == "0123456789abcdef"
    assert td.hamming_distance_hex64("0000000000000000", "000000000000000f") == 4

    for fn, bad_val in (
        (td.normalize_sha256, "abc"),
        (td.normalize_sha256, "g" * 64),
        (td.normalize_dhash, "1234"),
        (td.normalize_dhash, "z" * 16),
    ):
        try:
            fn(bad_val)
            raise AssertionError(f"Ожидался ValueError для {bad_val!r}")
        except ValueError:
            pass


def test_unit_visual_dhash_and_fail_open() -> None:
    img_a = _make_contrast_image_a((480, 480))
    png_a = _img_bytes(img_a, "PNG")
    jpg_a = _img_bytes(img_a.resize((400, 400), Image.Resampling.LANCZOS), "JPEG", quality=65)
    png_b = _img_bytes(_make_contrast_image_b((480, 480)), "PNG")

    assert td.compute_file_sha256(png_a) != td.compute_file_sha256(jpg_a)
    ha = td.compute_visual_dhash(png_a, "note_a.png", "image/png")
    ha_jpg = td.compute_visual_dhash(jpg_a, "note_a_recompressed.jpg", "image/jpeg")
    hb = td.compute_visual_dhash(png_b, "note_b.png", "image/png")
    assert ha is not None and len(ha) == 16
    assert ha_jpg is not None and len(ha_jpg) == 16
    assert hb is not None and len(hb) == 16

    dist_same = td.hamming_distance_hex64(ha, ha_jpg)
    dist_diff = td.hamming_distance_hex64(ha, hb)
    assert dist_same <= 4, f"пережатая копия дала Hamming={dist_same} > 4"
    assert dist_diff > 10, f"разные картинки дали Hamming={dist_diff} <= 10"

    assert td.compute_visual_dhash(b"plain text notes " * 30, "notes.txt", "text/plain") is None
    assert td.compute_visual_dhash(b"PK\x03\x04fake", "lab.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document") is None
    assert td.compute_visual_dhash(b"print('hi')", "script.py", "text/x-python") is None
    assert td.compute_visual_dhash(b"\x89PNG\r\n\x1a\nbroken", "bad.png", "image/png") is None
    assert td.compute_visual_dhash(b"", "empty.png", "image/png") is None

    pdf_bytes = _make_minimal_pdf_bytes()
    pdf_hash = td.compute_visual_dhash(pdf_bytes, "doc.pdf", "application/pdf")
    try:
        import pymupdf  # noqa: F401
        has_pymupdf = True
    except ImportError:
        has_pymupdf = False
    if has_pymupdf:
        assert pdf_hash is not None and len(pdf_hash) == 16
        assert pdf_hash == td.compute_visual_dhash(pdf_bytes, "doc.pdf", "application/pdf")
    else:
        assert pdf_hash is None

    # Явная проверка fail-open при отсутствии pymupdf.
    with mock.patch("app.services.ugc_dedup.dhash_from_pdf_bytes", return_value=None):
        assert td.compute_visual_dhash(pdf_bytes, "doc.pdf", "application/pdf") is None


def test_unit_asgi_451_zero_minio_writes_and_admin_auth() -> None:
    from app import storage
    from app.auth import current_user
    from app.db import get_db
    from app.main import app
    from app.models import AnonymousUser
    from app.services import ugc_limits

    class _DummyDb:
        async def execute(self, *_a, **_kw):
            raise AssertionError("DB не должна вызываться в замоканной проверке")

        async def commit(self) -> None:
            pass

        async def rollback(self) -> None:
            pass

    async def _fake_get_db():
        yield _DummyDb()

    async def _fake_user():
        return AnonymousUser(token_hash="b4-unit-token-hash", reputation=0, is_banned=False)

    async def _allow_limit(*_a, **_kw):
        return ugc_limits.LimitDecision(allowed=True, retry_after=0)

    old_ingest = settings.scraper_ingest_token
    old_admin = settings.admin_api_token
    old_pow = settings.pow_write_enabled
    settings.scraper_ingest_token = "b4-unit-ingest-token-123456"
    settings.admin_api_token = "b4-unit-admin-token-123456"
    settings.pow_write_enabled = False
    app.dependency_overrides[get_db] = _fake_get_db
    app.dependency_overrides[current_user] = _fake_user

    sample = b"blocked textbook body " * 25
    sample_sha = td.compute_file_sha256(sample)
    fake_match = td.TakedownMatch(matched=True, match_type="sha256", record_id=42, reason="DMCA test", distance=0)
    upload_spy = mock.MagicMock(side_effect=AssertionError("storage.upload НЕ должен вызываться"))
    upload_fo_spy = mock.MagicMock(side_effect=AssertionError("storage.upload_fileobj НЕ должен вызываться"))

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for method, path, kwargs in (
                ("GET", "/admin/takedown-hashes", {}),
                ("POST", "/admin/takedown-hashes", {"json": {"sha256": sample_sha, "reason": "r"}}),
                ("DELETE", "/admin/takedown-hashes/1", {}),
                ("POST", "/admin/materials/1/takedown", {"json": {"reason": "r"}}),
            ):
                resp = await client.request(method, path, **kwargs)
                assert resp.status_code in (401, 403), (method, path, resp.status_code)

            r_ugc = await client.post(
                "/ugc/materials",
                data={"title": "Blocked doc", "discipline": "Физика"},
                files={"files": ("blocked.txt", sample, "text/plain")},
                cookies={"anon_token": "b4-unit-cookie"},
            )
            assert r_ugc.status_code == 451, r_ugc.text
            assert r_ugc.json().get("code") == "takedown_blocked"

            r_ing = await client.post(
                "/internal/ingest/material",
                data={"title": "Blocked ingest", "discipline": "Физика"},
                files={"file": ("blocked.txt", sample, "text/plain")},
                headers={"X-Ingest-Token": settings.scraper_ingest_token},
            )
            assert r_ing.status_code == 451, r_ing.text
            assert r_ing.json().get("code") == "takedown_blocked"

    try:
        with (
            mock.patch.object(storage, "upload", upload_spy),
            mock.patch.object(storage, "upload_fileobj", upload_fo_spy),
            mock.patch.object(td, "check_takedown_match_async", return_value=fake_match),
            mock.patch.object(ugc_limits.ugc_rate_limiter, "check", side_effect=_allow_limit),
        ):
            asyncio.run(_run())
        assert upload_spy.call_count == 0
        assert upload_fo_spy.call_count == 0
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(current_user, None)
        settings.scraper_ingest_token = old_ingest
        settings.admin_api_token = old_admin
        settings.pow_write_enabled = old_pow


def _minio_keys() -> set[str]:
    from app import storage

    return {obj.object_name for obj in storage.client().list_objects(settings.minio_bucket, recursive=True)}


def _minio_exists(key: str) -> bool:
    from minio.error import S3Error
    from app import storage

    try:
        storage.client().stat_object(settings.minio_bucket, key)
        return True
    except S3Error as exc:
        if getattr(exc, "code", "") == "NoSuchKey":
            return False
        raise


def test_live_e2e_takedown_minio_and_admin_api() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_e2e_takedown_minio_and_admin_api: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import create_engine, text
    from app import storage, worker_relay
    from app.redis_client import get_sync_redis
    from app.services.tg_identity import resolve_bot_ingest_token

    sync_url = (
        settings.database_direct_url or settings.database_url
    ).replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    try:
        engine = create_engine(sync_url, future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP live_e2e_takedown_minio_and_admin_api: БД недоступна ({type(exc).__name__})")
        return

    admin_token = str(settings.admin_api_token or "").strip()
    ingest_token = str(settings.scraper_ingest_token or "").strip()
    bot_token, _fb, _err = resolve_bot_ingest_token()
    if not admin_token or not ingest_token:
        print("  SKIP live_e2e_takedown_minio_and_admin_api: нет ADMIN_API_TOKEN/SCRAPER_INGEST_TOKEN")
        return

    with httpx.Client(base_url=API_BASE, timeout=30.0) as hc:
        if hc.get("/health/ready").status_code != 200:
            print("  SKIP live_e2e_takedown_minio_and_admin_api: API /health/ready != 200")
            return

    r_cli = get_sync_redis(decode_responses=True)
    budget_before = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
    tag = uuid.uuid4().hex[:10]
    admin_hdr = {"X-Admin-Token": admin_token}
    ingest_hdr = {"X-Ingest-Token": ingest_token}

    created_td_ids: list[int] = []
    created_mids: list[int] = []
    created_report_ids: list[int] = []
    created_keys: list[str] = []
    created_dedup_keys: list[str] = []
    test_cookie = f"b4-live-{tag}"
    octet3 = int(tag[:2], 16) % 250 + 1
    octet4 = int(tag[2:4], 16) % 250 + 1
    test_ip = f"10.250.{octet3}.{octet4}"
    ugc_hdr = {"X-Forwarded-For": test_ip}

    def _counts() -> tuple[int, int]:
        with engine.connect() as conn:
            mc = int(conn.execute(text("SELECT count(*) FROM materials")).scalar_one())
            fc = int(conn.execute(text("SELECT count(*) FROM material_files")).scalar_one())
        return mc, fc

    def _clear_ugc_rl() -> None:
        for pat in ("rl:ugc:*", "rl:reports:*"):
            for k in r_cli.scan_iter(pat):
                if test_ip in k or "999900451" in k or test_cookie in k:
                    r_cli.delete(k)

    try:
        # 1) Без X-Admin-Token -> 403 на всех 4 ручках.
        with httpx.Client(base_url=API_BASE, timeout=30.0) as hc:
            assert hc.get("/admin/takedown-hashes").status_code in (401, 403)
            assert hc.post("/admin/takedown-hashes", json={"sha256": "a" * 64, "reason": "x"}).status_code in (401, 403)
            assert hc.delete("/admin/takedown-hashes/1").status_code in (401, 403)
            assert hc.post("/admin/materials/1/takedown", json={"reason": "x"}).status_code in (401, 403)

            # 2) CRUD: POST -> GET -> DELETE -> повторный DELETE 404.
            txt_blob = (f"B4 copyright test {tag} " * 25).encode("utf-8")
            txt_sha = td.compute_file_sha256(txt_blob)
            r_add = hc.post(
                "/admin/takedown-hashes",
                json={"sha256": txt_sha, "reason": f"DMCA-unit-{tag}", "original_filename": "secret.txt"},
                headers=admin_hdr,
            )
            assert r_add.status_code == 201, r_add.text
            td_id = int(r_add.json()["id"])
            created_td_ids.append(td_id)

            r_list = hc.get("/admin/takedown-hashes", params={"q": f"DMCA-unit-{tag}"}, headers=admin_hdr)
            assert r_list.status_code == 200, r_list.text
            assert r_list.json()["total"] == 1 and r_list.json()["items"][0]["sha256"] == txt_sha

            r_del = hc.delete(f"/admin/takedown-hashes/{td_id}", headers=admin_hdr)
            assert r_del.status_code == 200 and r_del.json()["deleted"] is True
            created_td_ids.remove(td_id)
            assert hc.delete(f"/admin/takedown-hashes/{td_id}", headers=admin_hdr).status_code == 404

            # 3) SHA-256 блок ДО MinIO во всех точках UGC и ingest.
            r_add = hc.post(
                "/admin/takedown-hashes",
                json={"sha256": txt_sha, "reason": f"DMCA-sha-{tag}"},
                headers=admin_hdr,
            )
            assert r_add.status_code == 201, r_add.text
            created_td_ids.append(int(r_add.json()["id"]))

            keys_before = _minio_keys()
            mc_before, fc_before = _counts()

            r_ugc = hc.post(
                "/ugc/materials",
                data={"title": f"B4 sha ugc {tag}", "discipline": "Физика"},
                files={"files": (f"b4_{tag}.txt", txt_blob, "text/plain")},
                cookies={"anon_token": test_cookie},
                headers=ugc_hdr,
            )
            assert r_ugc.status_code == 451 and r_ugc.json().get("code") == "takedown_blocked", r_ugc.text

            if bot_token:
                r_bot = hc.post(
                    "/internal/ugc/materials",
                    data={"title": f"B4 sha bot {tag}", "discipline": "Физика", "use_prefs": "0"},
                    files={"files": (f"b4_{tag}.txt", txt_blob, "text/plain")},
                    headers={"X-Bot-Token": bot_token, "X-TG-User-Id": "999900451", **ugc_hdr},
                )
                assert r_bot.status_code == 451 and r_bot.json().get("code") == "takedown_blocked", r_bot.text

            r_ing = hc.post(
                "/internal/ingest/material",
                data={"title": f"B4 sha ingest {tag}", "discipline": "Физика"},
                files={"file": (f"b4_{tag}.txt", txt_blob, "text/plain")},
                headers=ingest_hdr,
            )
            assert r_ing.status_code == 451 and r_ing.json().get("code") == "takedown_blocked", r_ing.text

            assert _minio_keys() == keys_before, "Появился мусорный объект в MinIO после 451 (sha256)"
            assert _counts() == (mc_before, fc_before), "Появились строки в БД после 451 (sha256)"

            # 4) dHash блок ДО MinIO (пережатая копия -> 451, другая картинка -> 200).
            img_a = _make_contrast_image_a((480, 480))
            png_a = _img_bytes(img_a, "PNG")
            jpg_a = _img_bytes(img_a.resize((400, 400), Image.Resampling.LANCZOS), "JPEG", quality=65)
            png_b = _img_bytes(_make_contrast_image_b((480, 480)), "PNG")
            dhash_a = td.compute_visual_dhash(png_a, "a.png", "image/png")
            assert dhash_a is not None

            r_dh = hc.post(
                "/admin/takedown-hashes",
                json={"dhash": dhash_a, "reason": f"DMCA-dhash-{tag}"},
                headers=admin_hdr,
            )
            assert r_dh.status_code == 201, r_dh.text
            created_td_ids.append(int(r_dh.json()["id"]))

            keys_before = _minio_keys()
            mc_before, fc_before = _counts()

            r_dh_ugc = hc.post(
                "/ugc/materials",
                data={"title": f"B4 dhash ugc {tag}", "discipline": "Физика"},
                files={"files": (f"copy_{tag}.jpg", jpg_a, "image/jpeg")},
                cookies={"anon_token": test_cookie},
                headers=ugc_hdr,
            )
            assert r_dh_ugc.status_code == 451 and r_dh_ugc.json().get("code") == "takedown_blocked", r_dh_ugc.text

            r_dh_ing = hc.post(
                "/internal/ingest/material",
                data={"title": f"B4 dhash ingest {tag}", "discipline": "Физика"},
                files={"file": (f"copy_{tag}.jpg", jpg_a, "image/jpeg")},
                headers=ingest_hdr,
            )
            assert r_dh_ing.status_code == 451 and r_dh_ing.json().get("code") == "takedown_blocked", r_dh_ing.text

            assert _minio_keys() == keys_before, "Появился мусорный объект в MinIO после 451 (dhash)"
            assert _counts() == (mc_before, fc_before), "Появились строки в БД после 451 (dhash)"

            # Отличная картинка НЕ блокируется takedown-проверкой (проверяем против живой БД
            # без постановки фоновой Vision-задачи в worker-bulk -> строго 0 вызовов DeepSeek).
            from app.db import SessionLocal

            async def _check_allowed_img() -> td.TakedownMatch:
                async with SessionLocal() as async_db:
                    return await td.check_file_payload_async(
                        async_db,
                        data=png_b,
                        filename=f"allowed_{tag}.png",
                        mime_type="image/png",
                    )

            img_b_match = asyncio.run(_check_allowed_img())
            assert img_b_match.matched is False, f"Отличная картинка ошибочно заблокирована: {img_b_match}"

            # Отличный текстовый файл проходит полный путь HTTP /internal/ingest/material (200, 0 Vision).
            allowed_txt = (f"B4 allowed textbook {tag} " * 25).encode("utf-8")
            r_ok_txt = hc.post(
                "/internal/ingest/material",
                data={"title": f"B4 allowed doc {tag}", "discipline": "Физика"},
                files={"file": (f"allowed_{tag}.txt", allowed_txt, "text/plain")},
                headers=ingest_hdr,
            )
            assert r_ok_txt.status_code == 200, r_ok_txt.text
            allowed_mid = int(r_ok_txt.json()["material_id"])
            created_mids.append(allowed_mid)
            with engine.connect() as conn:
                for k_row in conn.execute(
                    text("SELECT storage_key FROM material_files WHERE material_id = :m"),
                    {"m": allowed_mid},
                ).all():
                    created_keys.append(str(k_row[0]))

            # 5) POST /admin/materials/{id}/takedown на синтетическом материале + preview.
            td_img = Image.new("RGB", (480, 480), (15, 220, 40))
            ImageDraw.Draw(td_img).rectangle((0, 0, 220, 480), fill=(250, 20, 200))
            ImageDraw.Draw(td_img).rectangle((260, 0, 480, 210), fill=(10, 15, 240))
            td_png = _img_bytes(td_img, "PNG")
            td_jpg = _img_bytes(td_img.resize((410, 410), Image.Resampling.LANCZOS), "JPEG", quality=68)
            td_sha = td.compute_file_sha256(td_png)
            obj_key = f"clean/b4_td_{tag}/doc.png"
            created_keys.append(obj_key)
            storage.upload(obj_key, td_png, "image/png")

            with engine.begin() as conn:
                td_mid = int(conn.execute(text(
                    "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, "
                    "score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                    "VALUES (:t, 'B4 takedown e2e', '', '', '', 'other', ARRAY['scraper'], 0, 0, 0, 'ready', "
                    "'approved', 'scraper', now(), now()) RETURNING id"
                ), {"t": f"B4 TD {tag}"}).scalar_one())
                td_fid = int(conn.execute(text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, "
                    "file_hash, original_sha256, sanitization_status, preview_status, preview_pages) "
                    "VALUES (:m, 'td.png', :sk, :sz, 'image/png', :fh, :osh, 'clean', 'ready', 1) RETURNING id"
                ), {"m": td_mid, "sk": obj_key, "sz": len(td_png), "fh": td_sha, "osh": td_sha}).scalar_one())
                created_mids.append(td_mid)
            prev_key = f"preview/{td_fid}/p1.webp"
            created_keys.append(prev_key)
            storage.upload(prev_key, b"RIFF0000WEBPVP8 ", "image/webp")
            from app.services import outbox
            created_dedup_keys.extend([outbox.delete_minio_dedup_key(obj_key), outbox.delete_minio_dedup_key(prev_key)])

            r_td = hc.post(
                f"/admin/materials/{td_mid}/takedown",
                json={"reason": f"152-FZ takedown {tag}", "added_by": "b4-test"},
                headers=admin_hdr,
            )
            assert r_td.status_code == 200, r_td.text
            td_body = r_td.json()
            assert td_body["added_hashes"] >= 1 and td_body["enqueued_deletes"] >= 2
            assert td_body["moderation_status"] == "rejected"
            for h in td_body["hashes"]:
                created_td_ids.append(int(h["id"]))

            assert hc.get(f"/materials/{td_mid}").status_code == 404
            worker_relay.drain_outbox_sync_once(limit=50, engine=engine)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and (_minio_exists(obj_key) or _minio_exists(prev_key)):
                time.sleep(0.2)
            assert not _minio_exists(obj_key) and not _minio_exists(prev_key), "MinIO объекты не удалены через Outbox"

            # Повторная загрузка исходника и пережатой копии -> 451.
            assert hc.post(
                "/internal/ingest/material",
                data={"title": f"Reupload exact {tag}", "discipline": "Физика"},
                files={"file": ("re.png", td_png, "image/png")},
                headers=ingest_hdr,
            ).status_code == 451
            assert hc.post(
                "/internal/ingest/material",
                data={"title": f"Reupload jpg {tag}", "discipline": "Физика"},
                files={"file": ("re.jpg", td_jpg, "image/jpeg")},
                headers=ingest_hdr,
            ).status_code == 451

            # 6) PATCH /reports/{id} с delete_material=True, add_to_takedown_hashes=True.
            rpt_blob = (f"B4 report takedown file {tag} " * 25).encode("utf-8")
            rpt_sha = td.compute_file_sha256(rpt_blob)
            rpt_key = f"clean/b4_rpt_{tag}/doc.txt"
            created_keys.append(rpt_key)
            created_dedup_keys.append(outbox.delete_minio_dedup_key(rpt_key))
            storage.upload(rpt_key, rpt_blob, "text/plain")
            with engine.begin() as conn:
                rpt_mid = int(conn.execute(text(
                    "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, "
                    "score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                    "VALUES (:t, 'B4 report takedown', '', '', '', 'other', ARRAY['scraper'], 0, 0, 0, 'ready', "
                    "'approved', 'scraper', now(), now()) RETURNING id"
                ), {"t": f"B4 RPT {tag}"}).scalar_one())
                conn.execute(text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, "
                    "file_hash, sanitization_status, preview_status, preview_pages) "
                    "VALUES (:m, 'rpt.txt', :sk, :sz, 'text/plain', :fh, 'clean', 'none', 0)"
                ), {"m": rpt_mid, "sk": rpt_key, "sz": len(rpt_blob), "fh": rpt_sha})
                rpt_id = int(conn.execute(text(
                    "INSERT INTO user_reports (kind, material_id, category, description, reporter_key, status) "
                    "VALUES ('material_report', :m, 'other', :d, :rk, 'open') RETURNING id"
                ), {"m": rpt_mid, "d": f"Правообладатель {tag}", "rk": f"rk:b4-{tag}"}).scalar_one())
                created_mids.append(rpt_mid)
                created_report_ids.append(rpt_id)

            r_patch = hc.patch(
                f"/reports/{rpt_id}",
                json={
                    "status": "resolved",
                    "resolution_note": f"Copyright claim {tag}",
                    "delete_material": True,
                    "add_to_takedown_hashes": True,
                },
                headers=admin_hdr,
            )
            assert r_patch.status_code == 200, r_patch.text
            assert (r_patch.json().get("auto_action_log") or {}).get("resolution", {}).get("takedown_hashes_added", 0) >= 1
            with engine.connect() as conn:
                row_th = conn.execute(
                    text("SELECT id, source_report_id FROM takedown_hashes WHERE sha256 = :s"),
                    {"s": rpt_sha},
                ).mappings().first()
                assert row_th is not None and int(row_th["source_report_id"]) == rpt_id
                created_td_ids.append(int(row_th["id"]))
            assert hc.post(
                "/internal/ingest/material",
                data={"title": f"Reupload rpt {tag}", "discipline": "Физика"},
                files={"file": ("rpt.txt", rpt_blob, "text/plain")},
                headers=ingest_hdr,
            ).status_code == 451

        budget_after = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
        assert budget_after == budget_before, f"Дельта llm_budget != 0: {budget_before} -> {budget_after}"
    finally:
        with engine.begin() as conn:
            if created_td_ids:
                conn.execute(text("DELETE FROM takedown_hashes WHERE id = ANY(:ids)"), {"ids": list(set(created_td_ids))})
            if created_report_ids:
                conn.execute(text("DELETE FROM user_reports WHERE id = ANY(:ids)"), {"ids": created_report_ids})
            if created_dedup_keys:
                conn.execute(text("DELETE FROM outbox_events WHERE dedup_key = ANY(:dks)"), {"dks": list(set(created_dedup_keys))})
            if created_mids:
                conn.execute(text("DELETE FROM outbox_events WHERE (payload->>'material_id')::int = ANY(:mids)"), {"mids": created_mids})
                conn.execute(text("DELETE FROM materials WHERE id = ANY(:mids)"), {"mids": created_mids})
        for k in set(created_keys):
            try:
                storage.remove(k)
            except Exception:  # noqa: BLE001
                pass
        _clear_ugc_rl()


def main() -> int:
    tests = [
        ("no_ml_imports_and_validators", test_no_ml_imports_and_validators),
        ("unit_visual_dhash_and_fail_open", test_unit_visual_dhash_and_fail_open),
        ("unit_asgi_451_zero_minio_writes_and_admin_auth", test_unit_asgi_451_zero_minio_writes_and_admin_auth),
        ("live_e2e_takedown_minio_and_admin_api", test_live_e2e_takedown_minio_and_admin_api),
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
