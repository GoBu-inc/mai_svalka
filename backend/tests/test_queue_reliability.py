"""Фаза 23 (Пакет A, P1-1/P1-2): надёжность очереди Celery и транзакций БД.

Запуск: `docker compose exec backend python -m tests.test_queue_reliability`

Проверяем без сети, БД и torch:
* `create_material_record` ставит задачу Celery только ПОСЛЕ `db.commit()`;
* при недоступном Redis материал не остаётся `processing` — пишется
  `status='failed'`, `error_message='enqueue_failed: …'`;
* в конфиге Celery задан `broker_transport_options.visibility_timeout = 900`.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from app.services import materials_service

APP_DIR = Path(__file__).resolve().parents[1] / "app"
MODULE_SOURCE = (APP_DIR / "services" / "materials_service.py").read_text(encoding="utf-8")
WORKER_SOURCE = (APP_DIR / "worker.py").read_text(encoding="utf-8")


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
    """Мини-сессия: пишет события (`flush`/`execute`/`commit`) в общий журнал."""

    def __init__(self, events: list) -> None:
        self.events = events
        self.added: list = []
        self.deleted: list = []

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


def _patch_create(p: Patcher, events: list, *, enqueue_error: Exception | None) -> None:
    from app.services import extractors as extractors_mod
    from app.services import privacy as privacy_mod

    async def fake_resolve(db, **kwargs):  # noqa: ANN001
        return materials_service.ResolvedLinks()

    async def fake_find_duplicate(db, *hashes):  # noqa: ANN001
        return None

    async def fake_enqueue(material_id: int, storage_key: str, *, queue: str) -> None:
        events.append(("enqueue", int(material_id), storage_key, queue))
        if enqueue_error is not None:
            raise enqueue_error

    p.setattr(materials_service, "resolve_material_links", fake_resolve)
    p.setattr(materials_service, "find_duplicate_file", fake_find_duplicate)
    p.setattr(materials_service, "_enqueue_document", fake_enqueue)
    p.setattr(materials_service.storage, "upload", lambda key, data, ct: None)
    p.setattr(materials_service.storage, "remove", lambda key: None)
    p.setattr(extractors_mod, "detect_kind", lambda *a, **k: extractors_mod.KIND_PDF)
    p.setattr(privacy_mod, "clean_placeholder", lambda value: str(value or "").strip())


def test_enqueue_happens_after_commit() -> None:
    events: list = []
    p = Patcher()
    try:
        _patch_create(p, events, enqueue_error=None)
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

    kinds = [item[0] for item in events]
    assert "commit" in kinds and "enqueue" in kinds
    commit_index = kinds.index("commit")
    enqueue_index = kinds.index("enqueue")
    assert commit_index < enqueue_index, f"enqueue должен идти после commit: {events!r}"
    enqueue_event = events[enqueue_index]
    assert enqueue_event[1] == result.material_id == 4242
    assert enqueue_event[3] == "bulk"
    assert result.files_saved == 1


def test_redis_failure_marks_material_failed() -> None:
    events: list = []
    p = Patcher()
    try:
        _patch_create(p, events, enqueue_error=RuntimeError("redis connection refused"))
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
    commits = [i for i, item in enumerate(events) if item[0] == "commit"]
    assert len(commits) >= 2, f"ожидался commit с status=failed: {events!r}"
    failed_updates = [
        item for item in events if item[0] == "execute" and "status = 'failed'" in item[1]
    ]
    assert failed_updates, "материал должен получить status='failed' при сбое очереди"
    error_text = str(failed_updates[-1][2].get("err") or "")
    assert error_text.startswith("enqueue_failed:"), error_text
    assert "redis connection refused" in error_text
    failed_index = events.index(failed_updates[-1])
    assert commits[0] < failed_index


def test_celery_visibility_timeout_is_15_minutes() -> None:
    assert "VISIBILITY_TIMEOUT = 900" in WORKER_SOURCE
    assert 'broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT}' in WORKER_SOURCE


def test_index_time_limits_fit_visibility_timeout() -> None:
    """Фаза 24 (P1-1): таймауты задачи индексации меньше `visibility_timeout`.

    В `.env`/compose мог остаться старый `INDEX_TASK_SOFT_TIME_LIMIT=1800`, поэтому
    воркер жёстко зажимает лимиты через `min(VISIBILITY_TIMEOUT - 60, …)`: задача
    обязана завершиться до того, как Redis переотдаст её второму воркеру.
    """
    assert "INDEX_SOFT_TIME_LIMIT = min(" in WORKER_SOURCE
    assert "VISIBILITY_TIMEOUT - 60" in WORKER_SOURCE
    assert "VISIBILITY_TIMEOUT - 20" in WORKER_SOURCE
    assert 'index_task_soft_time_limit", 840)' in WORKER_SOURCE
    assert 'index_task_time_limit", 880)' in WORKER_SOURCE

    # Численно повторяем формулу воркера при «старых» значениях env (1800/2100).
    visibility_timeout = 900
    soft = min(visibility_timeout - 60, max(60, 1800))
    hard = min(visibility_timeout - 20, max(soft + 20, 2100))
    assert soft == 840, soft
    assert hard == 880, hard
    assert soft < hard < visibility_timeout


def test_reprocess_commits_before_enqueue() -> None:
    """Ручки reprocess тоже сначала коммитят `processing`, потом ставят задачи."""
    ingest_source = (APP_DIR / "routers" / "ingest.py").read_text(encoding="utf-8")
    materials_source = (APP_DIR / "routers" / "materials.py").read_text(encoding="utf-8")
    for name, source in (("ingest", ingest_source), ("materials", materials_source)):
        commit_pos = source.index('status = "processing"')
        # Вызов (`enqueue_process_document, mid/key, …`), а не строка импорта.
        enqueue_pos = source.index("enqueue_process_document,")
        assert commit_pos < enqueue_pos, f"{name}: processing должен коммититься до enqueue"
    assert MODULE_SOURCE.index("async def _enqueue_document") < MODULE_SOURCE.index(
        "await _enqueue_document("
    )


def main() -> int:
    checks = [
        ("enqueue_after_commit", test_enqueue_happens_after_commit),
        ("redis_failure_marks_failed", test_redis_failure_marks_material_failed),
        ("celery_visibility_timeout", test_celery_visibility_timeout_is_15_minutes),
        ("index_limits_fit_visibility", test_index_time_limits_fit_visibility_timeout),
        ("reprocess_commit_before_enqueue", test_reprocess_commits_before_enqueue),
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
