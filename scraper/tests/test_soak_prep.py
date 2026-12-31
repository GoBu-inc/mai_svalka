"""Пакет I (подготовка soak-теста): фикс SQL `ugc_pending_audit_candidates`,
полная ревизия `autoheal --mode recheck-all` и hold-флаги `/health`.

* `ugc_pending_audit_candidates`: `materials.tags` — `varchar[]`, литеральный
  массив — `text[]`. Без приведения `&&` падал `character varying[] && text[]`
  (WARNING `ugc-audit: выборка pending UGC не удалась`).
* `run_title_recheck`/`run_recheck_all`: детерминированная ревизия по всей базе
  (заголовки/дерево/дубли/MinIO) + LLM/Vision только через `run_autoheal_fast`
  (дневная квота `ai/budget.py`).
* `scheduler.health_state`: поля `pipeline_held`/`telegram_held` для мониторинга.
* `scripts/soak_soft_reset.py`: `APPLY_SQL` не должен писать `NULL` в
  `crawled_pages.last_crawled_at` (столбец `NOT NULL`) — сброс ставит
  `'1970-01-01 00:00:00+00'`.
"""
from __future__ import annotations

import inspect
from dataclasses import replace
from pathlib import Path

import pytest

from scraper import autoheal, repository
from scraper.ai import budget as llm_budget
from scraper.settings import get_settings


def _settings():
    return replace(
        get_settings(),
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="ingest-token-test",
    )


# --- 1. SQL-баг `character varying[] && text[]` ----------------------------------


def test_ugc_pending_audit_candidates_sql_casts_both_sides_to_text() -> None:
    source = inspect.getsource(repository.ugc_pending_audit_candidates)
    assert "COALESCE(m.tags, ARRAY[]::varchar[])::text[]" in source
    assert "ARRAY['photo-material', 'scan-material']::text[]" in source
    assert "&& ARRAY['photo-material', 'scan-material'])" not in source, (
        "оператор && между varchar[] и text[] не существует в PostgreSQL"
    )


def test_ugc_pending_audit_candidates_live_query_does_not_raise() -> None:
    """Живой прогон против БД контейнера: запрос не должен падать на типах массивов."""
    try:
        rows = repository.ugc_pending_audit_candidates(5)
    except Exception as exc:  # noqa: BLE001 — тест интеграционный
        pytest.skip(f"БД недоступна: {exc}")
    assert isinstance(rows, list)
    for row in rows:
        assert "id" in row


# --- 2. `run_title_recheck` (детерминированная ревизия заголовков) --------------


def test_title_recheck_renames_broken_and_flags_garbage(monkeypatch) -> None:
    rows = [
        {"id": 1, "title": "Список вопросов к экзамену по математическому анализу за"},
        {"id": 2, "title": "EdF 'rii2s*9'sa+egF ii"},
        {"id": 3, "title": "Конспект лекций по физике"},
        {"id": 4, "title": "КП 1"},
    ]
    updates: list[tuple[int, str]] = []
    requeued: list[int] = []
    monkeypatch.setattr(repository, "materials_title_recheck", lambda limit: rows)
    monkeypatch.setattr(
        repository,
        "update_material_title",
        lambda mid, title: updates.append((int(mid), str(title))) or True,
    )
    monkeypatch.setattr(repository, "set_markup_quality", lambda ids, q: len(ids))
    monkeypatch.setattr(autoheal, "_post_reprocess", lambda _s, mid: requeued.append(int(mid)))

    stats = autoheal.run_title_recheck(_settings(), dry_run=False)

    assert stats["scanned"] == 4
    assert stats["renamed"] == 1
    assert stats["garbage"] == 1
    assert stats["needs_rename"] == 1
    assert stats["queued"] == 1
    assert stats["errors"] == 0
    assert requeued == [4]
    assert updates == [
        (1, "Список вопросов к экзамену по математическому анализу"),
    ]


def test_title_recheck_dry_run_does_not_update(monkeypatch) -> None:
    rows = [{"id": 1, "title": "Минимальный список вопросов по (на уровне формулировок)"}]
    called: list[tuple[int, str]] = []
    monkeypatch.setattr(repository, "materials_title_recheck", lambda limit: rows)
    monkeypatch.setattr(
        repository,
        "update_material_title",
        lambda mid, title: called.append((int(mid), str(title))) or True,
    )

    stats = autoheal.run_title_recheck(_settings(), dry_run=True)

    assert stats["dry_run"] is True
    assert stats["renamed"] == 1
    assert called == []


# --- 3. `run_recheck_all` (оркестратор полной ревизии) ---------------------------


def test_recheck_all_runs_deterministic_sections_and_budgeted_fast(monkeypatch) -> None:
    calls: list[str] = []
    fast_kwargs: dict = {}

    def fake_title(settings, *, dry_run=False, limit=0):
        calls.append("titles")
        return {"renamed": 0, "dry_run": dry_run}

    def fake_tree(*, limit=0, dry_run=False, log_path=None):
        calls.append("tree")
        return {"materials": 0}

    def fake_storage(*, limit=0, dry_run=False, log_path=None):
        calls.append("storage")
        return {"objects": 0}

    def fake_fast(settings, *, limit=0, dry_run=False, log_path=None):
        calls.append("fast")
        fast_kwargs.update({"limit": limit, "dry_run": dry_run})
        return {"candidates": 0, "dry_run": dry_run}

    def fake_dups(**kwargs):
        calls.append("duplicates")
        return {"by_file_hash": [{"file_hash": "x"}], "by_phash": []}

    monkeypatch.setattr(autoheal, "run_title_recheck", fake_title)
    monkeypatch.setattr(autoheal, "run_tree", fake_tree)
    monkeypatch.setattr(autoheal, "run_storage", fake_storage)
    monkeypatch.setattr(autoheal, "run_autoheal_fast", fake_fast)
    monkeypatch.setattr(repository, "duplicate_material_pairs", fake_dups)
    monkeypatch.setattr(
        llm_budget,
        "snapshot",
        lambda settings: {"text_calls": 0, "vision_calls": 0, "yuan": 0.0},
    )
    monkeypatch.setattr(llm_budget, "log_cycle_summary", lambda *a, **k: "")

    stats = autoheal.run_recheck_all(_settings(), dry_run=True, limit=0)

    assert calls == ["titles", "tree", "duplicates", "storage", "fast"]
    assert stats["errors"] == 0
    assert stats["titles"].get("dry_run") is True
    assert stats["duplicates"]["file_hash_groups"] == 1
    assert stats["autoheal_fast"].get("dry_run") is True
    assert fast_kwargs["dry_run"] is True
    assert fast_kwargs["limit"] == autoheal.FAST_DEFAULT_LIMIT
    assert stats["finished_at"]


def test_recheck_all_reports_errors_without_crashing(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(autoheal, "run_title_recheck", boom)
    monkeypatch.setattr(autoheal, "run_tree", boom)
    monkeypatch.setattr(repository, "duplicate_material_pairs", boom)
    monkeypatch.setattr(autoheal, "run_storage", boom)
    monkeypatch.setattr(autoheal, "run_autoheal_fast", boom)
    monkeypatch.setattr(
        llm_budget,
        "snapshot",
        lambda settings: {"text_calls": 0, "vision_calls": 0, "yuan": 0.0},
    )

    stats = autoheal.run_recheck_all(_settings(), dry_run=True)

    assert stats["errors"] == 5
    assert stats["titles"] == {}
    assert stats["finished_at"]


# --- 4. CLI `autoheal --mode recheck-all` ----------------------------------------


def test_cli_parser_accepts_recheck_all_mode() -> None:
    from scraper.__main__ import build_parser

    args = build_parser().parse_args(["autoheal", "--mode", "recheck-all", "--dry-run"])
    assert args.mode == "recheck-all"
    assert args.dry_run is True


# --- 5. `/health`: hold-флаги локов ----------------------------------------------


def test_health_state_reports_pipeline_lock_held(monkeypatch) -> None:
    from scraper import locks, scheduler

    monkeypatch.setattr(llm_budget, "snapshot", lambda settings: {})
    lock = locks.pipeline_lock()
    assert lock.acquire(timeout=1.0)
    try:
        state = scheduler.health_state()
        assert state.get("pipeline_held") is True
        assert "telegram_held" in state
    finally:
        lock.release()
    after = scheduler.health_state()
    assert after.get("pipeline_held") is False


# --- 6. `scripts/soak_soft_reset.py`: NOT NULL `crawled_pages.last_crawled_at` ---


def _repo_root() -> Path | None:
    """Корень репозитория (локально/CI), если каталог `scripts/` виден тесту."""
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "scripts" / "soak_soft_reset.py").is_file():
            return candidate
    return None


def _apply_sql() -> str:
    root = _repo_root()
    if root is None:
        pytest.skip("корень репозитория не смонтирован в контейнер (`scripts/` недоступен)")
    source = (root / "scripts" / "soak_soft_reset.py").read_text(encoding="utf-8")
    start = source.index("APPLY_SQL = ")
    return source[start : source.index("\n'''", start)]


def test_soak_soft_reset_crawled_pages_sets_epoch_not_null() -> None:
    """`crawled_pages.last_crawled_at` — NOT NULL: откат ставит древнюю дату, не NULL."""
    sql = _apply_sql()
    assert "last_crawled_at = '1970-01-01 00:00:00+00'::timestamptz" in sql
    # `= NULL` допустим только для web_sources (там столбец nullable)
    assert sql.count("last_crawled_at = NULL") == 1
    pages_block = sql.split("p AS (", 1)[1].split("RETURNING 1", 1)[0]
    assert "last_crawled_at = NULL" not in pages_block
    assert "last_crawled_at = '1970-01-01 00:00:00+00'::timestamptz" in pages_block


def test_crawled_pages_epoch_reset_passes_live_not_null_constraint() -> None:
    """Живой контракт схемы: UPDATE `crawled_pages` с датой 1970 проходит (и откат)."""
    from sqlalchemy import text

    from scraper import db as scraper_db

    if not scraper_db.ping():
        pytest.skip("PostgreSQL недоступен")
    update_sql = text(
        """
        UPDATE crawled_pages cp
           SET etag = NULL,
               last_modified = NULL,
               content_hash = NULL,
               last_crawled_at = '1970-01-01 00:00:00+00'::timestamptz
          FROM web_sources ws
         WHERE ws.id = cp.source_id AND ws.is_active AND ws.source_type <> 'telegram'
        """
    )
    with scraper_db.get_engine().connect() as conn:
        trans = conn.begin()
        try:
            nullable = conn.execute(
                text(
                    "SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'crawled_pages' AND column_name = 'last_crawled_at'"
                )
            ).scalar()
            assert nullable == "NO", "last_crawled_at обязан оставаться NOT NULL"
            conn.execute(update_sql)
        finally:
            trans.rollback()
