"""W1-04 (B-2.1/B-2.2, P1-04/P2-07): надёжность Transactional Outbox и очереди Celery.

Запуск: `docker compose exec backend python -m tests.test_w1_04_outbox_and_worker`

Проверяем без сети, БД и torch:
* `create_material_record` пишет `OutboxEvent('index_material')` ВНУТРИ транзакции ДО
  `db.commit()`, а best-effort дренирование (`_drain_outbox_after_commit`) идёт ПОСЛЕ `commit()`;
* при сбое `drain_outbox_best_effort` (недоступен Redis) материал остаётся `processing`
  (не переводится в `failed`), HTTP-вызов не падает;
* при сбое `storage.upload()` и отсутствии дублей (`saved == 0`) возвращается 503 вместо `material_id=0`;
* в конфиге Celery `VISIBILITY_TIMEOUT == 900`, а лимиты индексации жёстко меньше `VISIBILITY_TIMEOUT`;
* обе ручки `reprocess` (`routers/materials.py`, `routers/ingest.py`) пишут `stage_index_material`
  до `db.commit()` и вызывают `drain_outbox_best_effort` после.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from app.services import materials_service

APP_DIR = Path(__file__).resolve().parents[1] / "app"
MODULE_SOURCE = (APP_DIR / "services" / "materials_service.py").read_text(encoding="utf-8")
WORKER_SOURCE = "\n".join(
    p.read_text(encoding="utf-8") for p in sorted(APP_DIR.glob("worker*.py"))
)


class Patcher:
    """Мини-аналог `monkeypatch` (в образе backend нет pytest)."""

    def __init__(self) -> None:
        self._undo: list[tuple[object, str, object]] = []

    def setattr(self, target: object, name: str, value: object) -> None:
        self._undo.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def undo(self) -> None:
        for target, name, value in reversed(self._undo):
            try:
                setattr(target, name, value)
            except Exception:  # noqa: BLE001
                pass
        self._undo.clear()


class _Result:
    def __init__(self, value: object = None) -> None:
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar(self):
        return self._value

    def fetchone(self):
        return None

    def fetchall(self) -> list:
        return []


class _FakeDb:
    """Мини-сессия: пишет события (`flush`/`execute`/`commit`/`rollback`) в журнал."""

    def __init__(self, events: list) -> None:
        self.events = events
        self.added: list = []
        self.deleted: list = []
        self.new: set = set()
        self.dirty: set = set()

    def in_transaction(self) -> bool:
        return False

    async def rollback(self) -> None:
        self.events.append(("rollback", None))

    def add(self, obj: object) -> None:
        self.added.append(obj)
        self.events.append(("add", getattr(obj, "title", "")))

    async def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 4242
        self.events.append(("flush", None))

    async def execute(self, stmt, params=None):  # noqa: ANN001
        sql = " ".join(str(stmt).split())
        self.events.append(("execute", sql, dict(params or {})))
        if "RETURNING material_files.id" in sql or "RETURNING material_files" in sql:
            return _Result(1)
        return _Result(None)

    async def commit(self) -> None:
        self.events.append(("commit", None))

    async def delete(self, obj: object) -> None:
        self.deleted.append(obj)
        self.events.append(("delete", getattr(obj, "id", None)))


def _patch_create(
    p: Patcher,
    events: list,
    *,
    drain_error: Exception | None = None,
    upload_error: Exception | None = None,
) -> None:
    from app.services import extractors as extractors_mod
    from app.services import privacy as privacy_mod

    async def fake_resolve(db, **kwargs):  # noqa: ANN001
        return materials_service.ResolvedLinks()

    async def fake_find_duplicate(db, *hashes):  # noqa: ANN001
        return None

    async def fake_drain() -> None:
        events.append(("drain", None))
        if drain_error is not None:
            raise drain_error

    async def fake_bump() -> int:
        events.append(("bump_epoch", None))
        return 1

    def fake_upload(key, data, ct):  # noqa: ANN001
        if upload_error is not None:
            raise upload_error

    p.setattr(materials_service, "resolve_material_links", fake_resolve)
    p.setattr(materials_service, "find_duplicate_file", fake_find_duplicate)
    p.setattr(materials_service, "_drain_outbox_after_commit", fake_drain)
    p.setattr(materials_service, "bump_ai_cache_epoch", fake_bump)
    p.setattr(materials_service.storage, "upload", fake_upload)
    p.setattr(materials_service.storage, "remove", lambda key: None)
    p.setattr(extractors_mod, "detect_kind", lambda *a, **k: extractors_mod.KIND_PDF)
    p.setattr(privacy_mod, "clean_placeholder", lambda value: str(value or "").strip())


def test_outbox_staged_before_commit_and_drained_after() -> None:
    events: list = []
    p = Patcher()
    try:
        _patch_create(p, events)
        result = asyncio.run(
            materials_service.create_material_record(
                _FakeDb(events),
                title="Конспект",
                files=[("lecture.pdf", b"%PDF-1.4 data", "application/pdf")],
                task_queue="bulk",
            )
        )
    finally:
        p.undo()

    outbox_indices = [
        i
        for i, item in enumerate(events)
        if item[0] == "execute" and "INSERT INTO outbox_events" in item[1]
    ]
    commit_indices = [i for i, item in enumerate(events) if item[0] == "commit"]
    drain_indices = [i for i, item in enumerate(events) if item[0] == "drain"]
    assert len(outbox_indices) == 1, f"ожидался 1 INSERT INTO outbox_events: {events!r}"
    assert len(commit_indices) == 1, f"ожидался ровно 1 commit: {events!r}"
    assert drain_indices, f"ожидался вызов drain после commit: {events!r}"
    assert outbox_indices[0] < commit_indices[0] < drain_indices[0], events

    outbox_params = events[outbox_indices[0]][2]
    assert outbox_params["event_type"] == "index_material"
    payload = json.loads(outbox_params["payload"])
    assert payload["material_id"] == result.material_id == 4242
    assert payload["queue"] == "bulk"
    assert result.files_saved == 1


def test_redis_failure_keeps_material_processing_in_outbox() -> None:
    """При сбое Redis/брокера во время best-effort drain задача остаётся в `outbox_events`."""
    from app import worker_relay

    events: list = []
    p = Patcher()
    try:
        _patch_create(p, events)

        async def broken_drain_once(*, limit: int = 20):  # noqa: ARG001
            events.append(("drain_once_attempt", None))
            raise ConnectionError("redis connection refused")

        p.setattr(worker_relay, "drain_outbox_once", broken_drain_once)
        # Используем настоящий `_drain_outbox_after_commit` → `drain_outbox_best_effort`.
        p.setattr(
            materials_service,
            "_drain_outbox_after_commit",
            worker_relay.drain_outbox_best_effort,
        )
        result = asyncio.run(
            materials_service.create_material_record(
                _FakeDb(events),
                title="Конспект",
                files=[("lecture.pdf", b"%PDF-1.4 data", "application/pdf")],
                task_queue="bulk",
            )
        )
    finally:
        p.undo()

    assert result.material_id == 4242
    assert result.files_saved == 1
    assert any(item[0] == "drain_once_attempt" for item in events)
    assert any(
        item[0] == "execute" and "INSERT INTO outbox_events" in item[1]
        for item in events
    )
    failed_updates = [
        item for item in events if item[0] == "execute" and "status = 'failed'" in item[1]
    ]
    assert not failed_updates, f"при outbox материал не должен переводиться в failed: {failed_updates}"


def test_minio_upload_failure_returns_503_not_zero() -> None:
    """Сбой MinIO при отсутствии дублей выбрасывает HTTP 503 вместо `material_id=0`."""
    events: list = []
    p = Patcher()
    try:
        _patch_create(p, events, upload_error=RuntimeError("minio unavailable"))
        try:
            asyncio.run(
                materials_service.create_material_record(
                    _FakeDb(events),
                    title="Конспект",
                    files=[("lecture.pdf", b"%PDF-1.4 data", "application/pdf")],
                )
            )
            raise AssertionError("ожидался HTTPException(503)")
        except HTTPException as exc:
            assert exc.status_code == 503, exc.status_code
    finally:
        p.undo()


def test_celery_visibility_timeout_is_15_minutes() -> None:
    assert "DEFAULT_VISIBILITY_TIMEOUT = 900" in WORKER_SOURCE
    assert "VISIBILITY_TIMEOUT = _resolve_visibility_timeout()" in WORKER_SOURCE
    assert 'broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT}' in WORKER_SOURCE


def test_index_time_limits_fit_visibility_timeout() -> None:
    """Таймауты задачи индексации строго меньше `visibility_timeout`."""
    assert "INDEX_SOFT_TIME_LIMIT = min(" in WORKER_SOURCE
    assert "VISIBILITY_TIMEOUT - 60" in WORKER_SOURCE
    assert "VISIBILITY_TIMEOUT - 20" in WORKER_SOURCE
    assert 'index_task_soft_time_limit", 840)' in WORKER_SOURCE
    assert 'index_task_time_limit", 880)' in WORKER_SOURCE

    visibility_timeout = 900
    soft = min(visibility_timeout - 60, max(60, 1800))
    hard = min(visibility_timeout - 20, max(soft + 20, 2100))
    assert soft == 840, soft
    assert hard == 880, hard
    assert soft < hard < visibility_timeout


def test_reprocess_stages_outbox_before_commit() -> None:
    """Обе ручки `reprocess` пишут `stage_index_material` ДО `db.commit()` и дренируют после."""
    ingest_source = (APP_DIR / "repositories" / "ingest_repo.py").read_text(encoding="utf-8")
    ingest_router_source = (APP_DIR / "routers" / "ingest.py").read_text(encoding="utf-8")
    materials_source = (APP_DIR / "repositories" / "materials_repo.py").read_text(encoding="utf-8")
    materials_router_source = (APP_DIR / "routers" / "materials.py").read_text(encoding="utf-8")
    for name, repo_src, rtr_src in (
        ("ingest", ingest_source, ingest_router_source),
        ("materials", materials_source, materials_router_source),
    ):
        status_pos = repo_src.index('status = "processing"')
        stage_pos = repo_src.index("await stage_index_material(", status_pos)
        commit_pos = repo_src.index("await db.commit()", stage_pos)
        assert status_pos < stage_pos < commit_pos, name
        assert (
            "await drain_outbox_best_effort()" in rtr_src
            or "await drain_outbox_after_tx()" in rtr_src
        ), f"{name}: нет drain_outbox_best_effort/after_tx"
        assert "enqueue_process_document" not in repo_src, f"{name}: остался прямой enqueue"
        assert "enqueue_process_document" not in rtr_src, f"{name}: остался прямой enqueue"
    delivery_src = (APP_DIR / "services" / "material_delivery.py").read_text(encoding="utf-8")
    assert "drain_outbox_best_effort()" in delivery_src
    assert "stage_index_material(" in MODULE_SOURCE
    assert "enqueue_process_document" not in MODULE_SOURCE


def main() -> int:
    checks = [
        ("outbox_staged_before_commit", test_outbox_staged_before_commit_and_drained_after),
        ("redis_failure_keeps_processing_in_outbox", test_redis_failure_keeps_material_processing_in_outbox),
        ("minio_upload_failure_returns_503", test_minio_upload_failure_returns_503_not_zero),
        ("celery_visibility_timeout", test_celery_visibility_timeout_is_15_minutes),
        ("index_limits_fit_visibility", test_index_time_limits_fit_visibility_timeout),
        ("reprocess_stages_outbox_before_commit", test_reprocess_stages_outbox_before_commit),
    ]
    ok = True
    for name, check in checks:
        try:
            check()
            passed = True
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            passed = False
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
        ok = ok and passed
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
