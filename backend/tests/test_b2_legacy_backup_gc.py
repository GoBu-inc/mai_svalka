"""Автотесты Трека B.2: 14-дневный сборщик мусора `legacy_storage_key` через Outbox.

Совместим с `SKIP_LIVE_DB=1` (лёгкий CI без `torch`/`onnxruntime`/`pymupdf`)
и живым стендом (PostgreSQL + MinIO + HTTP). 0 вызовов DeepSeek.

Запуск:
  docker compose exec -T -e BACKEND_URL=http://127.0.0.1:8000 backend python -m tests.test_b2_legacy_backup_gc
  docker compose exec -T -e SKIP_LIVE_DB=1 backend python -m tests.test_b2_legacy_backup_gc
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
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
from pydantic import ValidationError  # noqa: E402

from app.config import settings  # noqa: E402
from app.schemas_api import LegacyBackupGcRequest, LegacyBackupGcResponse  # noqa: E402
from app.seeds import cleanup_b2_legacy_backups as cli  # noqa: E402
from app.services import legacy_backup_gc as svc  # noqa: E402
from app.services import outbox  # noqa: E402

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
FORBIDDEN_ML = frozenset({"torch", "onnxruntime", "sentence_transformers", "transformers", "pymupdf", "fitz"})
_CLEAN_SET = ("clean", "skipped_official")


class _FakeResult:
    def __init__(self, rows: list | None = None, *, rowcount: int = 0) -> None:
        self._rows = list(rows or [])
        self._as_mappings = False
        self.rowcount = rowcount

    def mappings(self) -> _FakeResult:
        self._as_mappings = True
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        if self._as_mappings:
            return list(self._rows)
        if not self._rows:
            return []
        first = self._rows[0]
        return [tuple(r.values()) for r in self._rows] if isinstance(first, dict) else list(self._rows)


class _FakeDbState:
    def __init__(self, rows: list[dict], objects: dict[str, bytes] | None = None) -> None:
        self.rows: dict[int, dict] = {int(r["id"]): dict(r) for r in rows}
        self.outbox: list[dict] = []
        self.objects: dict[str, bytes] = dict(objects or {})

    def _is_key_protected(self, key: str, cutoff: datetime, excluded_ids: set[int]) -> bool:
        for other in self.rows.values():
            if other.get("storage_key") == key or other.get("raw_storage_key") == key:
                return True
            if (
                int(other["id"]) not in excluded_ids
                and other.get("legacy_storage_key") == key
                and (
                    other.get("sanitized_at") is None
                    or other["sanitized_at"] > cutoff
                    or other.get("sanitization_status") not in _CLEAN_SET
                )
            ):
                return True
        return False

    def _eligible(self, cutoff: datetime, lim: int) -> list[dict]:
        rows = [
            r for r in self.rows.values()
            if r.get("legacy_storage_key") is not None
            and r.get("sanitized_at") is not None
            and r["sanitized_at"] <= cutoff
            and r.get("sanitization_status") in _CLEAN_SET
        ]
        rows.sort(key=lambda r: (r["sanitized_at"], int(r["id"])))
        return rows[:lim]

    def execute(self, stmt, params: dict | None = None) -> _FakeResult:
        sql, p = " ".join(str(stmt).split()), dict(params or {})

        if "total_with_legacy" in sql:
            cutoff = p["cutoff"]
            with_leg = [r for r in self.rows.values() if r.get("legacy_storage_key") is not None]
            return _FakeResult([{
                "total_with_legacy": len(with_leg),
                "null_timestamp_count": sum(1 for r in with_leg if r.get("sanitized_at") is None),
                "fresh_count": sum(1 for r in with_leg if r.get("sanitized_at") is not None and r["sanitized_at"] > cutoff),
                "non_clean_status_count": sum(
                    1 for r in with_leg
                    if r.get("sanitized_at") is not None
                    and r["sanitized_at"] <= cutoff
                    and r.get("sanitization_status") not in _CLEAN_SET
                ),
            }])

        if "is_shared_or_protected" in sql:
            cutoff = p["cutoff"]
            out = []
            for r in self._eligible(cutoff, int(p["lim"])):
                skey, lkey = str(r.get("storage_key") or ""), str(r.get("legacy_storage_key") or "")
                prot = svc.is_local_protected_key(skey, lkey) or self._is_key_protected(lkey, cutoff, {int(r["id"])})
                out.append({
                    "file_id": int(r["id"]), "material_id": int(r["material_id"]),
                    "storage_key": skey, "legacy_storage_key": lkey,
                    "sanitization_status": r["sanitization_status"], "sanitized_at": r["sanitized_at"],
                    "is_shared_or_protected": prot,
                })
            return _FakeResult(out)

        if "FOR UPDATE OF mf SKIP LOCKED" in sql:
            return _FakeResult([
                {
                    "file_id": int(r["id"]), "material_id": int(r["material_id"]),
                    "storage_key": r["storage_key"], "legacy_storage_key": r["legacy_storage_key"],
                    "sanitization_status": r["sanitization_status"], "sanitized_at": r["sanitized_at"],
                }
                for r in self._eligible(p["cutoff"], int(p["lim"]))
            ])

        if "unnest(CAST(:keys AS text[]))" in sql:
            locked_ids = {int(i) for i in p.get("locked_ids") or ()}
            found = sorted({
                str(k) for k in (p.get("keys") or ())
                if self._is_key_protected(str(k), p["cutoff"], locked_ids)
            })
            return _FakeResult([(k,) for k in found])

        if "UPDATE material_files SET legacy_storage_key = NULL" in sql:
            row = self.rows.get(int(p["fid"]))
            if row is not None and row.get("legacy_storage_key") == p["lkey"]:
                row["legacy_storage_key"] = None
                return _FakeResult([], rowcount=1)
            return _FakeResult([], rowcount=0)

        if "INSERT INTO outbox_events" in sql:
            dkey = str(p["dedup_key"])
            if not any(ev["dedup_key"] == dkey and ev["status"] in ("pending", "claimed") for ev in self.outbox):
                self.outbox.append({
                    "event_type": p["event_type"], "payload": json.loads(p["payload"]),
                    "dedup_key": dkey, "status": "pending",
                })
            return _FakeResult([], rowcount=1)

        raise AssertionError(f"Неожиданный SQL в FakeDbState: {sql}")

    def drain_outbox_fake(self) -> int:
        drained = 0
        for ev in self.outbox:
            if ev["status"] == "pending" and ev["event_type"] == outbox.EVENT_DELETE_MINIO_OBJECT:
                self.objects.pop(str(ev["payload"]["storage_key"]), None)
                ev["status"] = "done"
                drained += 1
        return drained


class _FakeConn:
    def __init__(self, state: _FakeDbState) -> None: self._state = state
    def execute(self, stmt, params: dict | None = None) -> _FakeResult: return self._state.execute(stmt, params)


class _FakeEngine:
    def __init__(self, state: _FakeDbState) -> None: self.state = state
    @contextmanager
    def connect(self): yield _FakeConn(self.state)
    @contextmanager
    def begin(self): yield _FakeConn(self.state)


class _FakeAsyncSession:
    def __init__(self, state: _FakeDbState) -> None: self.state, self.commits = state, 0
    async def execute(self, stmt, params: dict | None = None) -> _FakeResult: return self.state.execute(stmt, params)
    async def commit(self) -> None: self.commits += 1


def _row(
    fid: int, mid: int, storage_key: str, legacy_key: str | None, *,
    san_at: datetime | None, san_status: str = "clean", raw_key: str | None = None,
) -> dict:
    return {
        "id": fid, "material_id": mid, "storage_key": storage_key, "legacy_storage_key": legacy_key,
        "raw_storage_key": raw_key, "sanitization_status": san_status, "sanitized_at": san_at,
    }


def test_no_ml_imports_and_no_direct_minio_remove() -> None:
    bad_ml = sorted(FORBIDDEN_ML & {m.split(".")[0] for m in sys.modules})
    assert not bad_ml, f"Запрещённые ML/PDF модули загружены: {bad_ml}"
    for rel in ("app/services/legacy_backup_gc.py", "app/repositories/legacy_backup_gc_repo.py"):
        path = BACKEND_DIR / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod, names = (node.module or ""), {a.name for a in node.names}
                assert mod not in ("minio", "app.storage") and not mod.startswith("minio."), rel
                assert not (names & {"storage", "remove_object", "remove_strict"}), (rel, names)
            elif isinstance(node, ast.Import):
                assert all(a.name not in ("minio", "app.storage") for a in node.names), rel
            elif isinstance(node, ast.Attribute):
                assert node.attr not in ("remove_object", "remove_strict"), (rel, node.attr)


def test_config_and_param_validation() -> None:
    assert 1 <= int(settings.legacy_backup_retention_days) <= 365
    assert 1 <= int(settings.legacy_backup_gc_batch_size) <= 2000
    assert svc.validate_gc_params(None, None) == (
        int(settings.legacy_backup_retention_days), int(settings.legacy_backup_gc_batch_size),
    )
    assert svc.validate_gc_params(1, 1) == (1, 1)
    assert svc.validate_gc_params(365, 2000) == (365, 2000)
    for bad_days, bad_lim in ((0, 10), (366, 10), (14, 0), (14, 2001), (True, 10)):
        try:
            svc.validate_gc_params(bad_days, bad_lim)  # type: ignore[arg-type]
            raise AssertionError(f"Ожидался ValueError для {(bad_days, bad_lim)}")
        except ValueError:
            pass
    for bad_kwargs in ({"min_age_days": 0}, {"min_age_days": 400}, {"limit": 0}, {"limit": 3000}):
        try:
            LegacyBackupGcRequest(**bad_kwargs)
            raise AssertionError(f"Ожидался ValidationError для {bad_kwargs}")
        except ValidationError:
            pass


def test_unit_expired_fresh_null_and_idempotency() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    state = _FakeDbState(
        [
            _row(1, 101, "clean/1.pdf", "old/1.pdf", san_at=now - timedelta(days=20)),
            _row(2, 102, "clean/2.pdf", "fresh/2.pdf", san_at=now - timedelta(days=5)),
            _row(3, 103, "clean/3.pdf", "null/3.pdf", san_at=None),
            _row(4, 104, "clean/4.pdf", "failed/4.pdf", san_at=now - timedelta(days=30), san_status="failed"),
        ],
        objects={
            "clean/1.pdf": b"active1", "preview/1/p1.webp": b"webp1", "old/1.pdf": b"legacy1",
            "fresh/2.pdf": b"legacy2", "null/3.pdf": b"legacy3", "failed/4.pdf": b"legacy4",
        },
    )
    eng = _FakeEngine(state)

    with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", True):
        dry = svc.cleanup_expired_legacy_backups_sync(eng, min_age_days=14, limit=200, dry_run=True, now=now)  # type: ignore[arg-type]
        assert dry.dry_run is True and dry.total_with_legacy == 4
        assert dry.eligible_count == 1 and dry.would_enqueue_delete == 1
        assert dry.enqueued_deletes == 0 and dry.cleared_rows == 0
        assert dry.fresh_skipped == 1 and dry.null_timestamp_skipped == 1 and dry.non_clean_skipped == 1
        assert dry.sample_ids == (1,) and state.rows[1]["legacy_storage_key"] == "old/1.pdf"
        assert state.outbox == [] and "old/1.pdf" in state.objects

        applied = svc.cleanup_expired_legacy_backups_sync(
            eng, min_age_days=14, limit=200, dry_run=False, now=now, drain_outbox=False  # type: ignore[arg-type]
        )
        assert applied.dry_run is False and applied.eligible_count == 1
        assert applied.enqueued_deletes == 1 and applied.cleared_rows == 1
        assert state.rows[1]["legacy_storage_key"] is None
        assert state.rows[2]["legacy_storage_key"] == "fresh/2.pdf"
        assert state.rows[3]["legacy_storage_key"] == "null/3.pdf"
        assert state.rows[4]["legacy_storage_key"] == "failed/4.pdf"
        assert len(state.outbox) == 1 and state.outbox[0]["payload"]["storage_key"] == "old/1.pdf"
        assert "old/1.pdf" in state.objects

        assert state.drain_outbox_fake() == 1 and "old/1.pdf" not in state.objects
        for keep in ("clean/1.pdf", "preview/1/p1.webp", "fresh/2.pdf", "null/3.pdf", "failed/4.pdf"):
            assert keep in state.objects

        again = svc.cleanup_expired_legacy_backups_sync(
            eng, min_age_days=14, limit=200, dry_run=False, now=now, drain_outbox=False  # type: ignore[arg-type]
        )
        assert again.eligible_count == 0 and again.enqueued_deletes == 0 and again.cleared_rows == 0
        assert len(state.outbox) == 1


def test_unit_shared_active_key_protection() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    state = _FakeDbState(
        [
            _row(10, 201, "live/self.pdf", "live/self.pdf", san_at=now - timedelta(days=20)),
            _row(11, 202, "clean/11.pdf", "live/other_active.pdf", san_at=now - timedelta(days=20)),
            _row(12, 203, "live/other_active.pdf", None, san_at=now - timedelta(days=1)),
            _row(13, 204, "clean/13.pdf", "quarantine-raw/keep.pdf", san_at=now - timedelta(days=20)),
            _row(14, 205, "clean/14.pdf", None, san_at=now - timedelta(days=1), raw_key="quarantine-raw/keep.pdf"),
            _row(15, 206, "clean/15.pdf", "preview/15/p1.webp", san_at=now - timedelta(days=20)),
            _row(16, 207, "clean/16.pdf", "shared/fresh_backup.pdf", san_at=now - timedelta(days=20)),
            _row(17, 208, "clean/17.pdf", "shared/fresh_backup.pdf", san_at=now - timedelta(days=2)),
        ],
        objects={
            "live/self.pdf": b"a", "live/other_active.pdf": b"b", "quarantine-raw/keep.pdf": b"c",
            "preview/15/p1.webp": b"d", "shared/fresh_backup.pdf": b"e",
        },
    )
    eng = _FakeEngine(state)

    with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", True):
        dry = svc.cleanup_expired_legacy_backups_sync(eng, min_age_days=14, limit=200, dry_run=True, now=now)  # type: ignore[arg-type]
        assert dry.eligible_count == 5 and dry.would_enqueue_delete == 0
        assert dry.shared_active_skipped == 5 and set(dry.shared_active_sample_ids) == {10, 11, 13, 15, 16}

        applied = svc.cleanup_expired_legacy_backups_sync(
            eng, min_age_days=14, limit=200, dry_run=False, now=now, drain_outbox=False  # type: ignore[arg-type]
        )
        assert applied.eligible_count == 5 and applied.enqueued_deletes == 0
        assert applied.shared_active_cleared == 5 and applied.cleared_rows == 5
        assert state.outbox == [] and state.rows[17]["legacy_storage_key"] == "shared/fresh_backup.pdf"
        assert all(state.rows[fid]["legacy_storage_key"] is None for fid in (10, 11, 13, 15, 16))
        assert len(state.objects) == 5


def test_unit_async_cli_and_http_contract() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    state = _FakeDbState(
        [
            _row(1, 101, "clean/1.pdf", "old/1.pdf", san_at=now - timedelta(days=20)),
            _row(2, 102, "clean/2.pdf", "fresh/2.pdf", san_at=now - timedelta(days=3)),
        ],
        objects={"old/1.pdf": b"1", "fresh/2.pdf": b"2"},
    )
    fake_db = _FakeAsyncSession(state)

    async def _run_async():
        dry = await svc.cleanup_expired_legacy_backups_async(fake_db, min_age_days=14, limit=50, dry_run=True, now=now)  # type: ignore[arg-type]
        assert dry.eligible_count == 1 and dry.would_enqueue_delete == 1 and fake_db.commits == 0
        res = await svc.cleanup_expired_legacy_backups_async(fake_db, min_age_days=14, limit=50, dry_run=False, now=now, drain_outbox=False)  # type: ignore[arg-type]
        assert res.enqueued_deletes == 1 and res.cleared_rows == 1 and fake_db.commits >= 1
        assert state.drain_outbox_fake() == 1 and "old/1.pdf" not in state.objects

    with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", True):
        asyncio.run(_run_async())

    mock_summary = svc.LegacyBackupGcSummary(
        dry_run=True, min_age_days=14, limit=200, cutoff_iso=now.isoformat(),
        total_with_legacy=2, eligible_count=0, would_enqueue_delete=0, enqueued_deletes=0,
        cleared_rows=0, shared_active_skipped=0, shared_active_cleared=0,
        null_timestamp_skipped=0, fresh_skipped=2, non_clean_skipped=0,
    )
    buf = io.StringIO()
    with mock.patch.object(svc, "cleanup_expired_legacy_backups_sync", return_value=mock_summary), contextlib.redirect_stdout(buf):
        assert cli.main(["--dry-run", "--json"]) == 0
    assert json.loads(buf.getvalue())["fresh_skipped"] == 2
    with contextlib.redirect_stderr(io.StringIO()):
        assert cli.main(["--min-age-days", "0"]) == 2

    from app.db import get_db
    from app.main import app

    async def _fake_get_db():
        yield fake_db

    async def _run_http():
        token = "b2-ci-ingest-token-1234567890"
        old_token = settings.scraper_ingest_token
        settings.scraper_ingest_token = token
        app.dependency_overrides[get_db] = _fake_get_db
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.post("/internal/maintenance/cleanup-legacy-backups", json={"dry_run": True})).status_code == 403
                assert (await client.post("/internal/maintenance/cleanup-legacy-backups", json={"dry_run": True}, headers={"X-Ingest-Token": "wrong"})).status_code == 403
                assert (await client.post("/internal/maintenance/cleanup-legacy-backups", json={"dry_run": True, "min_age_days": 0}, headers={"X-Ingest-Token": token})).status_code == 422
                r_ok = await client.post("/internal/maintenance/cleanup-legacy-backups", json={"dry_run": True, "min_age_days": 14, "limit": 50}, headers={"X-Ingest-Token": token})
                assert r_ok.status_code == 200, r_ok.text
                parsed = LegacyBackupGcResponse.model_validate(r_ok.json())
                assert parsed.dry_run is True and parsed.eligible_count == 0
        finally:
            app.dependency_overrides.pop(get_db, None)
            settings.scraper_ingest_token = old_token

    with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", True):
        asyncio.run(_run_http())


def test_legacy_backup_gc_disabled_by_default() -> None:
    from app.config import Settings
    from app.db import get_db
    from app.main import app

    assert Settings.model_fields["legacy_backup_gc_enabled"].default is False
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    state = _FakeDbState(
        [_row(1, 101, "clean/1.pdf", "old/1.pdf", san_at=now - timedelta(days=20))],
        objects={"old/1.pdf": b"legacy1"},
    )
    eng = _FakeEngine(state)
    fake_db = _FakeAsyncSession(state)

    with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", False):
        res_sync = svc.cleanup_expired_legacy_backups_sync(
            eng, min_age_days=14, limit=200, dry_run=False, now=now  # type: ignore[arg-type]
        )
        assert res_sync.skipped_disabled is True
        assert res_sync.disabled_reason == "disabled_during_migration"
        assert res_sync.dry_run is False
        assert res_sync.enqueued_deletes == 0 and res_sync.cleared_rows == 0
        assert state.outbox == [] and state.rows[1]["legacy_storage_key"] == "old/1.pdf"

        res_async = asyncio.run(
            svc.cleanup_expired_legacy_backups_async(
                fake_db, min_age_days=14, limit=200, dry_run=False, now=now  # type: ignore[arg-type]
            )
        )
        assert res_async.skipped_disabled is True
        assert res_async.disabled_reason == "disabled_during_migration"
        assert res_async.dry_run is False
        assert res_async.enqueued_deletes == 0 and res_async.cleared_rows == 0
        assert fake_db.commits == 0

        async def _fake_get_db():
            yield fake_db

        token = "b2-disabled-token-1234567890"
        old_token = settings.scraper_ingest_token
        settings.scraper_ingest_token = token
        app.dependency_overrides[get_db] = _fake_get_db
        try:
            async def _call():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    return await client.post(
                        "/internal/maintenance/cleanup-legacy-backups",
                        json={"dry_run": False, "min_age_days": 14, "limit": 50},
                        headers={"X-Ingest-Token": token},
                    )
            resp = asyncio.run(_call())
            assert resp.status_code == 200, resp.text
            parsed = LegacyBackupGcResponse.model_validate(resp.json())
            assert parsed.skipped_disabled is True
            assert parsed.disabled_reason == "disabled_during_migration"
            assert parsed.dry_run is False
            assert parsed.enqueued_deletes == 0 and parsed.cleared_rows == 0
        finally:
            app.dependency_overrides.pop(get_db, None)
            settings.scraper_ingest_token = old_token


def test_live_e2e_outbox_minio_and_http() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_e2e_outbox_minio_and_http: SKIP_LIVE_DB=1")
        return

    from minio.error import S3Error
    from sqlalchemy import create_engine, text

    try:
        engine = create_engine(svc.sync_db_url(), future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"  SKIP live_e2e_outbox_minio_and_http: БД недоступна ({type(exc).__name__})")
        return

    from app import storage, worker_relay
    from app.redis_client import get_sync_redis

    def _exists(key: str) -> bool:
        try:
            storage.client().stat_object(settings.minio_bucket, key)
            return True
        except S3Error as exc:
            if getattr(exc, "code", "") == "NoSuchKey":
                return False
            raise

    r_cli = get_sync_redis(decode_responses=True)
    budget_before = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
    tag = uuid.uuid4().hex[:10]
    keys = {
        "exp_active": f"clean/b2_gc_{tag}/exp_active.pdf", "exp_legacy": f"tests/b2_gc_{tag}/exp_legacy.pdf",
        "fresh_active": f"clean/b2_gc_{tag}/fresh_active.pdf", "fresh_legacy": f"tests/b2_gc_{tag}/fresh_legacy.pdf",
        "null_active": f"clean/b2_gc_{tag}/null_active.pdf", "null_legacy": f"tests/b2_gc_{tag}/null_legacy.pdf",
        "self_shared": f"tests/b2_gc_{tag}/self_shared.pdf", "cross_other_active": f"clean/b2_gc_{tag}/cross_other_active.pdf",
    }
    all_keys = list(keys.values())
    mids: list[int] = []
    dedup_keys = [outbox.delete_minio_dedup_key(k) for k in all_keys]
    try:
        for k in all_keys:
            storage.upload(k, f"b2-{tag}-{k}".encode("utf-8"), "application/pdf")

        def _ins(conn, suffix: str, skey: str, lkey: str | None, san_sql: str, san_st: str) -> tuple[int, int]:
            mid = int(conn.execute(text(
                "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, "
                "score, views, downloads, status, moderation_status, uploader_kind, created_at, updated_at) "
                "VALUES (:t, 'B2 GC Test', '', '', '', 'other', ARRAY['scraper'], 0, 0, 0, 'ready', "
                "'pending', 'scraper', now(), now()) RETURNING id"
            ), {"t": f"B2 GC {tag} {suffix}"}).scalar_one())
            fid = int(conn.execute(text(
                f"INSERT INTO material_files (material_id, filename, storage_key, legacy_storage_key, "
                f"size, mime_type, file_hash, sanitization_status, sanitized_at, preview_status, preview_pages) "
                f"VALUES (:m, :fn, :sk, :lk, 16, 'application/pdf', :fh, :st, {san_sql}, 'none', 0) RETURNING id"
            ), {"m": mid, "fn": f"{suffix}.pdf", "sk": skey, "lk": lkey, "fh": uuid.uuid4().hex + uuid.uuid4().hex, "st": san_st}).scalar_one())
            return mid, fid

        with engine.begin() as conn:
            mid_exp, fid_exp = _ins(conn, "exp", keys["exp_active"], keys["exp_legacy"], "now() - interval '20 days'", "clean")
            mid_fr, fid_fr = _ins(conn, "fresh", keys["fresh_active"], keys["fresh_legacy"], "now() - interval '5 days'", "clean")
            mid_nu, fid_nu = _ins(conn, "null", keys["null_active"], keys["null_legacy"], "NULL", "clean")
            mid_ss, fid_ss = _ins(conn, "self", keys["self_shared"], keys["self_shared"], "now() - interval '20 days'", "clean")
            mid_cs, fid_cs = _ins(conn, "cross", keys["cross_other_active"], keys["fresh_active"], "now() - interval '20 days'", "clean")
            mids.extend([mid_exp, mid_fr, mid_nu, mid_ss, mid_cs])

        prev_key = f"preview/{fid_exp}/p1.webp"
        all_keys.append(prev_key)
        storage.upload(prev_key, b"RIFF0000WEBPVP8 ", "image/webp")
        with engine.begin() as conn:
            conn.execute(text("UPDATE material_files SET preview_status = 'ready', preview_pages = 1 WHERE id = :f"), {"f": fid_exp})

        with mock.patch.object(svc.settings, "legacy_backup_gc_enabled", True):
            dry = svc.cleanup_expired_legacy_backups_sync(engine, min_age_days=14, limit=200, dry_run=True)
            assert dry.eligible_count == 3 and dry.would_enqueue_delete == 1 and dry.shared_active_skipped == 2, dry
            assert fid_exp in dry.sample_ids and fid_ss in dry.shared_active_sample_ids and fid_cs in dry.shared_active_sample_ids
            assert fid_fr not in dry.sample_ids and fid_nu not in dry.sample_ids

            applied = svc.cleanup_expired_legacy_backups_sync(engine, min_age_days=14, limit=200, dry_run=False, drain_outbox=False)
            assert applied.eligible_count == 3 and applied.enqueued_deletes == 1 and applied.cleared_rows == 3 and applied.shared_active_cleared == 2

        exp_dk = outbox.delete_minio_dedup_key(keys["exp_legacy"])
        forbidden_dks = [outbox.delete_minio_dedup_key(k) for n, k in keys.items() if n != "exp_legacy"]
        with engine.connect() as conn:
            ev_status = conn.execute(text("SELECT status FROM outbox_events WHERE dedup_key = :dk"), {"dk": exp_dk}).scalar_one_or_none()
            assert ev_status in ("pending", "claimed", "done"), f"ev_status={ev_status!r}"
            assert int(conn.execute(text("SELECT count(*) FROM outbox_events WHERE dedup_key = ANY(:dks)"), {"dks": forbidden_dks}).scalar_one()) == 0
            leg_map = {int(r[0]): r[1] for r in conn.execute(text("SELECT id, legacy_storage_key FROM material_files WHERE id = ANY(:ids)"), {"ids": [fid_exp, fid_fr, fid_nu, fid_ss, fid_cs]}).all()}
            assert leg_map[fid_exp] is None and leg_map[fid_ss] is None and leg_map[fid_cs] is None
            assert leg_map[fid_fr] == keys["fresh_legacy"] and leg_map[fid_nu] == keys["null_legacy"]

        worker_relay.drain_outbox_sync_once(limit=50, engine=engine)
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            with engine.connect() as conn:
                ev_status = conn.execute(text("SELECT status FROM outbox_events WHERE dedup_key = :dk"), {"dk": exp_dk}).scalar_one_or_none()
            if ev_status == "done":
                break
            time.sleep(0.25)
        assert ev_status == "done", f"Outbox событие не завершилось: {ev_status!r}"

        assert _exists(keys["exp_legacy"]) is False
        for protected_key in [prev_key, *(v for n, v in keys.items() if n != "exp_legacy")]:
            assert _exists(protected_key) is True, f"Защищённый объект исчез: {protected_key}"

        again = svc.cleanup_expired_legacy_backups_sync(engine, min_age_days=14, limit=200, dry_run=True)
        assert again.eligible_count == 0 and again.would_enqueue_delete == 0

        try:
            with httpx.Client(base_url=API_BASE, timeout=10.0) as hc:
                if hc.get("/health/ready").status_code == 200:
                    assert hc.post("/internal/maintenance/cleanup-legacy-backups", json={"dry_run": True}).status_code in (401, 403)
                    if settings.scraper_ingest_token:
                        r200 = hc.post(
                            "/internal/maintenance/cleanup-legacy-backups",
                            json={"dry_run": True, "min_age_days": 14, "limit": 200},
                            headers={"X-Ingest-Token": settings.scraper_ingest_token},
                        )
                        assert r200.status_code == 200, r200.text
                        parsed = LegacyBackupGcResponse.model_validate(r200.json())
                        assert parsed.eligible_count == 0 and parsed.dry_run is True
        except httpx.HTTPError:
            pass

        budget_after = {k: r_cli.get(k) for k in sorted(r_cli.keys("llm_budget:*"))}
        assert budget_after == budget_before, f"Дельта llm_budget != 0: {budget_before} -> {budget_after}"
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM outbox_events WHERE dedup_key = ANY(:dks)"), {"dks": dedup_keys})
            if mids:
                conn.execute(text("DELETE FROM materials WHERE id = ANY(:mids)"), {"mids": mids})
        for k in set(all_keys):
            try:
                storage.remove(k)
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    tests = [
        ("no_ml_imports_and_no_direct_minio_remove", test_no_ml_imports_and_no_direct_minio_remove),
        ("config_and_param_validation", test_config_and_param_validation),
        ("unit_expired_fresh_null_and_idempotency", test_unit_expired_fresh_null_and_idempotency),
        ("unit_shared_active_key_protection", test_unit_shared_active_key_protection),
        ("unit_async_cli_and_http_contract", test_unit_async_cli_and_http_contract),
        ("legacy_backup_gc_disabled_by_default", test_legacy_backup_gc_disabled_by_default),
        ("live_e2e_outbox_minio_and_http", test_live_e2e_outbox_minio_and_http),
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
