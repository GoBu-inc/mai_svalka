"""Фаза 21 (часть 2/2): приоритет Vision-метаданных в `_index_text`, reprocess и верификация преподавателей."""
from __future__ import annotations

import importlib


class Patcher:
    """Мини-аналог `monkeypatch`."""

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


class _IndexResult:
    def __init__(self, rows: list | None = None) -> None:
        self._rows = rows or []

    def fetchall(self) -> list:
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return self._rows[0] if self._rows else None


class _IndexConn:
    """Эмулятор SQL для `_index_text`: хранит строки `document_chunks` и мету."""

    def __init__(self, engine: "_IndexEngine") -> None:
        self.engine = engine

    def execute(self, stmt, params=None):  # noqa: ANN001
        sql = str(stmt)
        upper = " ".join(sql.upper().split())
        if isinstance(params, (list, tuple)):
            batch = [dict(item) for item in params]
            self.engine.statements.append((sql, batch[0] if batch else {}))
            if "INSERT INTO DOCUMENT_CHUNKS" in upper:
                for p in batch:
                    self.engine.chunks.setdefault(int(p.get("mid") or 0), []).append(str(p.get("content") or ""))
            return _IndexResult()
        p = dict(params or {})
        self.engine.statements.append((sql, p))
        if upper.startswith("DELETE FROM DOCUMENT_CHUNKS"):
            self.engine.chunks.pop(p.get("id"), None)
            return _IndexResult()
        if "INSERT INTO DOCUMENT_CHUNKS" in upper:
            self.engine.chunks.setdefault(int(p.get("mid") or 0), []).append(str(p.get("content") or ""))
            return _IndexResult()
        if upper.startswith("SELECT TITLE, DISCIPLINE FROM MATERIALS"):
            return _IndexResult([(self.engine.meta[0], self.engine.meta[1])])
        if upper.startswith("SELECT"):
            return _IndexResult([])
        if upper.startswith("UPDATE MATERIALS"):
            if p.get("vision_priority"):
                if p.get("vision_title"):
                    self.engine.meta = (str(p["vision_title"]), str(p.get("vision_subject") or self.engine.meta[1]))
                elif p.get("vision_subject"):
                    self.engine.meta = (self.engine.meta[0], str(p["vision_subject"]))
            return _IndexResult()
        return _IndexResult()

    def __enter__(self) -> "_IndexConn":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _IndexEngine:
    def __init__(self) -> None:
        self.statements: list[tuple[str, dict]] = []
        self.chunks: dict[int, list[str]] = {}
        self.meta = ("Ветка: Физика (форум)", "Старая дисциплина")

    def begin(self) -> _IndexConn:
        return _IndexConn(self)


class SimpleTeacherEngine:
    """Мини-движок с одной таблицей `teachers` для `_resolve_vision_teacher`."""

    def __init__(self, rows: list[tuple[int, str]]) -> None:
        self.rows = rows

    def begin(self) -> "_TeacherConn":
        return _TeacherConn(self.rows)


class _TeacherConn:
    def __init__(self, rows: list[tuple[int, str]]) -> None:
        self.rows = rows

    def execute(self, stmt, params=None):  # noqa: ANN001
        return _IndexResult(self.rows)

    def __enter__(self) -> "_TeacherConn":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _run_index_text(
    worker,  # noqa: ANN001
    engine: _IndexEngine,
    *,
    vision_meta: dict | None,
    text: str = "Формулы кинематики и законы Ньютона. " * 40,
    approve_moderation: bool | None = None,
    context: dict | None = None,
) -> None:
    p = Patcher()
    context = context or {
        "title": "Ветка: Физика (форум)",
        "description": "Фото из ветки форума, добавлено ботом",
        "discipline": "Старая дисциплина",
        "type": "other",
        "course": 1,
        "subject_id": 1,
        "filename": "IMG_0001.jpg",
    }
    try:
        p.setattr(worker, "_db_engine", lambda: engine)
        p.setattr(worker, "_material_context", lambda mid: dict(context))
        p.setattr(worker, "update_status", lambda *a, **k: None)
        p.setattr(worker, "extract_metadata_sync", lambda *a, **k: {"title": "", "discipline": "", "teacher": "", "course": None})
        p.setattr(worker, "get_embeddings", lambda batch: [[0.0] * 4 for _ in batch])
        p.setattr(worker, "_resolve_vision_teacher", lambda hint, anonymous=False: (str(hint), 77) if hint else (None, None))
        worker._index_text(
            901, "tests/img.jpg", text, None, anonymous=False, skip_metadata_llm=True,
            vision_meta=vision_meta, approve_moderation=(bool(vision_meta) if approve_moderation is None else approve_moderation),
        )
    finally:
        p.undo()


def _update_params(engine: _IndexEngine) -> dict:
    for sql, params in engine.statements:
        if sql.strip().upper().startswith("UPDATE MATERIALS"):
            return params
    raise AssertionError("UPDATE materials не выполнялся")


def test_vision_priority_threshold() -> None:
    worker = importlib.import_module("app.worker")
    assert worker.VISION_META_MIN_CONFIDENCE == 0.55
    assert worker.vision_meta_priority({"is_educational": True, "confidence": 0.55}) is True
    assert worker.vision_meta_priority({"is_educational": True, "confidence": 0.9}) is True
    assert worker.vision_meta_priority({"is_educational": True, "confidence": 0.54}) is False
    assert worker.vision_meta_priority({"is_educational": True}) is False
    assert worker.vision_meta_priority({"is_educational": False, "confidence": 0.99}) is False
    assert worker.vision_meta_priority(None) is False


def test_vision_overrides_scraper_metadata() -> None:
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True, "reject_reason": "", "title": "Конспект по кинематике",
        "summary": "Краткий конспект: скорость, ускорение, законы Ньютона.",
        "db_type": "lecture", "subject_id": 5, "subject_name": "Физика",
        "teacher_hint": "Иванов Иван Иванович", "confidence": 0.88,
    }
    _run_index_text(worker, engine, vision_meta=vision_meta)

    params = _update_params(engine)
    assert params.get("vision_priority") is True
    assert params.get("vision_title") == "Конспект по кинематике"
    assert params.get("replace_title") is True
    assert params.get("new_title") == "Конспект по кинематике"
    assert params.get("replace_description") is True
    assert params.get("new_desc") == vision_meta["summary"]
    assert params.get("vision_subject") == "Физика"
    assert params.get("vision_subject_id") == 5
    assert params.get("vision_db_type") == "lecture"
    assert params.get("vision_teacher_set") is True
    assert params.get("vision_teacher") == "Иванов Иван Иванович"
    assert params.get("vision_teacher_id") == 77
    assert params.get("approve_moderation") is True

    sql_all = "\n".join(sql for sql, _ in engine.statements)
    assert "WHEN :vision_priority" in sql_all
    assert "teacher_id = CASE" in sql_all
    delete_pos = next(i for i, (sql, _) in enumerate(engine.statements) if sql.strip().upper().startswith("DELETE FROM DOCUMENT_CHUNKS"))
    insert_pos = [i for i, (sql, _) in enumerate(engine.statements) if "INSERT INTO DOCUMENT_CHUNKS" in sql.upper()]
    assert insert_pos and delete_pos < insert_pos[0]


def test_vision_low_confidence_keeps_old_metadata() -> None:
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True, "reject_reason": "", "title": "Может быть физика, а может и нет",
        "summary": "Неуверенное описание.", "db_type": "lecture", "subject_id": 5,
        "subject_name": "Физика", "teacher_hint": "Петров Пётр Петрович", "confidence": 0.4,
    }
    _run_index_text(worker, engine, vision_meta=vision_meta)

    params = _update_params(engine)
    assert params.get("vision_priority") is False
    assert params.get("replace_title") is False
    assert params.get("new_title") is None
    assert params.get("replace_description") is False
    assert params.get("new_desc") is None
    assert params.get("vision_teacher_set") is False
    assert params.get("vision_teacher_id") is None
    assert any(":vision_priority" in sql for sql, _ in engine.statements)


def test_vision_api_error_keeps_old_metadata() -> None:
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    _run_index_text(worker, engine, vision_meta=None, approve_moderation=False)

    params = _update_params(engine)
    assert params.get("vision_priority") is False
    assert params.get("replace_title") is False
    assert params.get("replace_description") is False
    assert params.get("vision_teacher_set") is False
    assert params.get("vision_db_type") is None
    assert params.get("vision_subject_id") is None
    assert params.get("approve_moderation") is False


def test_reprocess_does_not_duplicate_chunks() -> None:
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True, "reject_reason": "", "title": "Конспект по кинематике",
        "summary": "Описание Vision.", "db_type": "lecture", "subject_id": 5,
        "subject_name": "Физика", "confidence": 0.9,
    }
    _run_index_text(worker, engine, vision_meta=vision_meta)
    first = list(engine.chunks.get(901, []))
    assert len(first) > 1

    _run_index_text(worker, engine, vision_meta=vision_meta)
    second = list(engine.chunks.get(901, []))
    assert len(second) == len(first)


def test_vision_teacher_verification() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        p.setattr(worker, "_db_engine", lambda: SimpleTeacherEngine([(7, "Иванов Иван Иванович")]))
        verified = worker._resolve_vision_teacher("Иванов И.И.", anonymous=True)
        unverified = worker._resolve_vision_teacher("Петров Пётр Петрович", anonymous=True)
        free_text = worker._resolve_vision_teacher("Петров Пётр Петрович", anonymous=False)
    finally:
        p.undo()
    assert verified == ("Иванов Иван Иванович", 7)
    assert unverified == (None, None)
    assert free_text == ("Петров Пётр Петрович", None)


def test_vision_audit_loop_guard_markers() -> None:
    worker = importlib.import_module("app.worker")
    assert worker.VISION_PDF_REVIEW_NOTE.startswith("AI Vision:")
    engine = _IndexEngine()
    _run_index_text(
        worker, engine,
        vision_meta={
            "is_educational": True, "reject_reason": "", "title": "Конспект по физике",
            "summary": "Формулы кинематики", "db_type": "lecture", "subject_id": 5,
            "subject_name": "Физика", "confidence": 0.9,
        },
    )
    params = _update_params(engine)
    assert params.get("approve_moderation") is True
    assert str(params.get("approve_note") or "").startswith("AI Vision:")


def main() -> int:
    checks = [
        ("vision_priority_threshold", test_vision_priority_threshold),
        ("vision_overrides_scraper_metadata", test_vision_overrides_scraper_metadata),
        ("vision_low_confidence_keeps_metadata", test_vision_low_confidence_keeps_old_metadata),
        ("vision_api_error_keeps_metadata", test_vision_api_error_keeps_old_metadata),
        ("reprocess_no_chunk_duplicates", test_reprocess_does_not_duplicate_chunks),
        ("vision_teacher_verification", test_vision_teacher_verification),
        ("vision_audit_loop_guard_markers", test_vision_audit_loop_guard_markers),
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
    print(f"ИТОГ part2: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
