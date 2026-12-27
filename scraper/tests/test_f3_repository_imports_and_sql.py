"""Тесты Фазы F.3: реальные импорты в repository/*, SQL-контракты и full_sync._evaluate.

Офлайн: без живой БД, без моков `import`/`__import__` — вызываются реальные функции
модуля `scraper.repository` с подменой только DB-сессии (`session()`).
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from scraper import full_sync, repository
from scraper.repository import cleanup_repo, maintenance_repo, materials_repo, schedule_repo


class _FakeResult:
    def __init__(self, *, scalar: Any = 0, rows: list[Any] | None = None) -> None:
        self._scalar = scalar
        self._rows = list(rows or [])

    def scalar_one(self) -> Any:
        return self._scalar

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


def test_repository_lazy_imports_without_module_not_found(monkeypatch) -> None:
    """Вызов функций repository без моков импортов (проверка SCR-001)."""
    executed_sql: list[tuple[str, dict[str, Any]]] = []

    class _FakeSession:
        def execute(self, stmt, params=None):
            sql = " ".join(str(stmt).split())
            p = dict(params or {})
            executed_sql.append((sql, p))
            if "SELECT count(*)" in sql:
                return _FakeResult(scalar=3)
            if "FROM materials WHERE" in sql:
                return _FakeResult(rows=[{"id": 10, "title": "t", "description": "d"}])
            if "FROM document_chunks WHERE" in sql:
                return _FakeResult(rows=[{"id": 20, "material_id": 10, "content": "c"}])
            if "GROUP BY file_hash" in sql:
                return _FakeResult(rows=[("abc123", [1, 2])])
            if "FROM material_phashes a" in sql:
                return _FakeResult(
                    rows=[
                        (101, "0000000000000000", 102, "0000000000000001"),
                        (103, "0000000000000000", 104, "ffffffffffffffff"),
                    ]
                )
            if "FROM teachers WHERE normalized_name" in sql:
                return _FakeResult(rows=[(77,)])
            return _FakeResult(rows=[])

    @contextmanager
    def _fake_session():
        yield _FakeSession()

    for mod in (cleanup_repo, materials_repo, schedule_repo):
        monkeypatch.setattr(mod, "session", _fake_session)

    assert repository.count_materials_with_contacts() == 3
    assert repository.materials_with_contacts(limit=5) == [
        {"id": 10, "title": "t", "description": "d"}
    ]
    assert repository.count_chunks_with_contacts() == 3
    assert repository.chunks_with_contacts(limit=5) == [
        {"id": 20, "material_id": 10, "content": "c"}
    ]

    dups = repository.duplicate_material_pairs(max_distance=6, limit=10)
    assert dups["by_file_hash"] == [{"file_hash": "abc123", "material_ids": [1, 2]}]
    assert dups["by_phash"] == [{"left": 101, "right": 102, "distance": 1}]

    band_queries = [sql for sql, _p in executed_sql if "FROM material_phashes a" in sql]
    assert len(band_queries) == 1
    band_sql = band_queries[0]
    for band in ("b0", "b1", "b2", "b3", "b4", "b5", "b6"):
        assert f"a.{band} = b.{band}" in band_sql, f"Нет band-условия {band} в {band_sql}"

    tid, status = repository.resolve_schedule_teacher(
        full_name="Иванов Иван Иванович",
        guid=None,
        official_url="https://mai.ru/staff/1",
    )
    assert (tid, status) == (77, "matched")

    tid_bad, status_bad = repository.resolve_schedule_teacher(
        full_name="Республика Бурятия",
        guid=None,
        official_url=None,
    )
    assert (tid_bad, status_bad) == (None, "invalid")


def test_full_sync_evaluate_counts_module_error_as_failed() -> None:
    """SCR-001: ошибка внутри модуля autonomous_maintenance даёт status='failed'."""
    status, detail = full_sync._evaluate(
        "autonomous_maintenance",
        {"modules": {"pii": {"error": "Boom"}}},
    )
    assert status == "failed"
    assert "ошибок=1" in detail

    status_ok, _ = full_sync._evaluate(
        "autonomous_maintenance",
        {"modules": {"tree": {"errors": 0}, "pii": {"errors": 0}}},
    )
    assert status_ok == "ok"


def test_maintenance_sql_and_quarantine_contracts(monkeypatch) -> None:
    """SCR-003 / SCR-004: префиксы карантина, m.subject_id и исключение rejected."""
    assert "reports maintenance:" in maintenance_repo.LOCKED_QUARANTINE_NOTE_PREFIXES
    assert "reports maintenance:" in repository.LOCKED_QUARANTINE_NOTE_PREFIXES
    assert "NOT LIKE 'reports maintenance:%'" in maintenance_repo.VISION_AUDIT_CANDIDATES_SQL
    assert "moderation_status <> 'rejected'" in maintenance_repo.AUTOHEAL_FAST_CANDIDATES_SQL

    seen_sql: list[str] = []

    class _CaptureSession:
        def execute(self, stmt, params=None):
            seen_sql.append(" ".join(str(stmt).split()))
            return _FakeResult(rows=[{"report_id": 1, "subject_id": 42}])

    @contextmanager
    def _fake_session():
        yield _CaptureSession()

    monkeypatch.setattr(maintenance_repo, "session", _fake_session)
    rows = repository.open_report_rows(limit=5)
    assert rows == [{"report_id": 1, "subject_id": 42}]
    assert seen_sql and "m.subject_id" in seen_sql[0]
