"""Фаза 21: обязательный Vision-гейт для фото/сканов (без сети, MinIO и torch).

Запуск: `docker compose exec backend python -m tests.test_media_vision_gate`

Проверяем:
* неучебное фото (`is_educational=false`) отклоняется в воркере как
  `moderation/reject_material` (чистка `material_files`/`document_chunks`/
  `material_phashes`, MinIO, `moderation_note='AI Vision: …'`, запись в
  `scraped_items_queue` не трогается);
* при недоступном Vision (None) фото/скан остаётся `pending` с понятной
  пометкой, а не авто-одобряется;
* учебное фото (`is_educational=true`) индексируется с `approve_moderation=True`;
* `_vision_for_material` передаёт `force_media=True` в `vision_trigger` даже при
  заполненном `subject_id` и длинном OCR.
"""
from __future__ import annotations

import importlib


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
    def __init__(self, rows: list | None = None) -> None:
        self._rows = rows or []

    def fetchall(self) -> list:
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self, log: list) -> None:
        self.log = log

    def execute(self, stmt, params=None):  # noqa: ANN001
        sql = str(stmt)
        self.log.append((sql, dict(params or {})))
        if sql.strip().upper().startswith("SELECT"):
            return _Result([("tests/meme.pdf",)])
        return _Result()

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class _FakeEngine:
    def __init__(self, log: list) -> None:
        self.log = log

    def begin(self) -> _FakeConn:
        return _FakeConn(self.log)


def test_reject_non_educational_deletes_and_marks() -> None:
    import json

    worker = importlib.import_module("app.worker")
    log: list = []
    drained: list[bool] = []
    direct_removed: list[str] = []
    p = Patcher()
    try:
        p.setattr(worker, "_db_engine", lambda: _FakeEngine(log))
        p.setattr(worker.storage, "remove", lambda key: direct_removed.append(str(key)))
        p.setattr(
            worker,
            "drain_outbox_sync_best_effort",
            lambda **kw: drained.append(True) or {"claimed": 1, "done": 1, "retried": 0, "dead": 0},
        )
        worker._reject_non_educational(42, "мем с котом")
    finally:
        p.undo()

    sql_all = "\n".join(sql for sql, _ in log)
    assert "DELETE FROM material_files WHERE material_id" in sql_all
    assert "DELETE FROM document_chunks WHERE material_id" in sql_all
    assert "DELETE FROM material_phashes WHERE material_id" in sql_all
    assert "INSERT INTO outbox_events" in sql_all
    assert "moderation_status = 'rejected'" in sql_all
    assert "status = 'ready'" in sql_all
    assert "moderated_at = now()" in sql_all
    assert "scraped_items_queue" not in sql_all

    note_values = [
        params.get("note")
        for sql, params in log
        if "UPDATE materials" in sql and params.get("note")
    ]
    assert note_values and note_values[0] == "AI Vision: мем с котом"
    outbox_rows = [
        params
        for sql, params in log
        if "INSERT INTO outbox_events" in sql
    ]
    assert len(outbox_rows) == 1
    assert outbox_rows[0]["event_type"] == "delete_minio_object"
    assert json.loads(outbox_rows[0]["payload"])["storage_key"] == "tests/meme.pdf"
    assert direct_removed == [], f"прямой storage.remove запрещён: {direct_removed}"
    assert drained == [True], "ожидался drain_outbox_sync_best_effort после commit"


def _patch_process_mocks(p: Patcher, worker, *, vision_meta):  # noqa: ANN001
    state = {"moderation": [], "indexed": [], "rejected": [], "vision_calls": []}
    p.setattr(worker, "update_status", lambda *a, **k: None)
    p.setattr(worker, "_material_tags", lambda mid: ["scraper", "photo-material"])
    p.setattr(worker, "_download", lambda key: b"fake-image-bytes")
    p.setattr(
        worker.extractors, "detect_kind", lambda *a, **k: worker.extractors.KIND_IMAGE
    )
    p.setattr(
        worker.image_ocr,
        "extract_image_text",
        lambda data, lang="rus+eng": ("--- Страница 1 ---\nКонспект лекций", None),
    )
    p.setattr(
        worker, "_material_context", lambda mid: {"title": "Тест", "subject_id": 5}
    )

    def fake_vision(material_id, data, kind, text, context, **kwargs):  # noqa: ANN001
        state["vision_calls"].append(kwargs)
        return vision_meta

    p.setattr(worker, "_vision_for_material", fake_vision)
    p.setattr(
        worker,
        "_set_moderation_status",
        lambda mid, status, note=None, **k: state["moderation"].append((status, note)),
    )
    p.setattr(
        worker,
        "_reject_non_educational",
        lambda mid, reason: state["rejected"].append(reason),
    )
    p.setattr(
        worker,
        "_index_text",
        lambda *a, **k: state["indexed"].append({**k, "positional": a}),
    )
    return state


def test_process_rejects_non_educational_photo() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_process_mocks(
            p,
            worker,
            vision_meta={
                "is_educational": False,
                "reject_reason": "мем с котом",
                "title": "",
                "summary": "",
                "confidence": 0.95,
            },
        )
        worker._process(7, "tests/meme.pdf")
    finally:
        p.undo()

    assert state["vision_calls"], "Vision должен вызываться для фото"
    assert state["vision_calls"][0].get("force_media") is True
    assert state["rejected"] == ["мем с котом"]
    assert state["indexed"] == [], "отклонённый мем не должен индексироваться"
    assert any(status == "pending" for status, _ in state["moderation"])


def test_process_keeps_pending_when_vision_unavailable() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_process_mocks(p, worker, vision_meta=None)
        worker._process(8, "tests/meme.pdf")
    finally:
        p.undo()

    statuses = [status for status, _ in state["moderation"]]
    notes = [note for _, note in state["moderation"] if note]
    assert "pending" in statuses, "без вердикта Vision материал не должен публиковаться"
    assert any("Vision" in str(note) for note in notes)
    assert state["indexed"], "индексация (скрытая) должна пройти"
    assert state["indexed"][0].get("approve_moderation") is False
    assert state["rejected"] == []


def test_process_approves_educational_photo() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_process_mocks(
            p,
            worker,
            vision_meta={
                "is_educational": True,
                "reject_reason": "",
                "title": "Конспект по физике",
                "summary": "Формулы кинематики",
                "db_type": "lecture",
                "confidence": 0.9,
                "subject_id": None,
                "subject_name": "",
            },
        )
        worker._process(9, "tests/lekture.pdf")
    finally:
        p.undo()

    assert state["indexed"], "_index_text должен вызваться"
    assert state["indexed"][0].get("approve_moderation") is True
    assert state["rejected"] == []
    # W2-03 (A.1, Баг 3): `[Vision: ...]` больше НЕ дописывается в `note`/`error_message`.
    positional = state["indexed"][0].get("positional") or ()
    note = str(positional[3] if len(positional) > 3 else "")
    assert "[Vision:" not in note
    assert state["indexed"][0].get("vision_meta") is not None


def test_vision_for_material_forces_media_gate() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    called = {"describe": 0}

    def fake_describe(*a, **k):  # noqa: ANN001
        called["describe"] += 1
        return {
            "is_educational": True,
            "reject_reason": "",
            "title": "Конспект",
            "summary": "Формулы",
            "db_type": "lecture",
            "confidence": 0.9,
        }

    p.setattr(worker.settings, "vision_enabled", True)
    p.setattr(worker.settings, "vision_min_ocr_chars", 80)
    p.setattr(worker, "_resolve_vision_subject", lambda hint: (None, ""))
    p.setattr(worker.vision, "prepare_page_images", lambda *a, **k: [b"img"])
    p.setattr(worker.vision, "describe_pages", fake_describe)
    try:
        long_ocr = "Конспект лекций по физике. Ранг матрицы и СЛАУ. " * 10
        result = worker._vision_for_material(
            1,
            b"img",
            worker.extractors.KIND_IMAGE,
            long_ocr,
            {"subject_id": 5, "title": "Тест"},
            force_media=True,
        )
        forced_called = called["describe"]
        # Без force_media тот же длинный OCR с предметом Vision не вызывает.
        worker._vision_for_material(
            2,
            b"img",
            worker.extractors.KIND_IMAGE,
            long_ocr,
            {"subject_id": 5, "title": "Тест"},
        )
        default_called = called["describe"]
    finally:
        p.undo()

    assert result and result.get("is_educational") is True
    assert forced_called == 1
    assert default_called == 1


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
                    self.engine.chunks.setdefault(int(p.get("mid") or 0), []).append(
                        str(p.get("content") or "")
                    )
            return _IndexResult()
        p = dict(params or {})
        self.engine.statements.append((sql, p))
        if upper.startswith("DELETE FROM DOCUMENT_CHUNKS"):
            self.engine.chunks.pop(p.get("id"), None)
            return _IndexResult()
        if "INSERT INTO DOCUMENT_CHUNKS" in upper:
            self.engine.chunks.setdefault(int(p.get("mid") or 0), []).append(
                str(p.get("content") or "")
            )
            return _IndexResult()
        if upper.startswith("SELECT TITLE, DISCIPLINE FROM MATERIALS"):
            return _IndexResult([(self.engine.meta[0], self.engine.meta[1])])
        if upper.startswith("SELECT"):
            return _IndexResult([])
        if upper.startswith("UPDATE MATERIALS"):
            if p.get("vision_priority"):
                if p.get("vision_title"):
                    self.engine.meta = (
                        str(p["vision_title"]),
                        str(p.get("vision_subject") or self.engine.meta[1]),
                    )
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
    """Запускает `_index_text` без сети/LLM/эмбеддингов на эмуляторе БД."""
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
        p.setattr(
            worker,
            "extract_metadata_sync",
            lambda *a, **k: {"title": "", "discipline": "", "teacher": "", "course": None},
        )
        p.setattr(worker, "get_embeddings", lambda batch: [[0.0] * 4 for _ in batch])
        p.setattr(
            worker,
            "_resolve_vision_teacher",
            lambda hint, anonymous=False: (str(hint), 77) if hint else (None, None),
        )
        worker._index_text(
            901,
            "tests/img.jpg",
            text,
            None,
            anonymous=False,
            skip_metadata_llm=True,
            vision_meta=vision_meta,
            approve_moderation=(
                bool(vision_meta) if approve_moderation is None else approve_moderation
            ),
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
    """Vision (is_educational=true, confidence>=0.55) главнее эвристик scraper."""
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True,
        "reject_reason": "",
        "title": "Конспект по кинематике",
        "summary": "Краткий конспект: скорость, ускорение, законы Ньютона.",
        "db_type": "lecture",
        "subject_id": 5,
        "subject_name": "Физика",
        "teacher_hint": "Иванов Иван Иванович",
        "confidence": 0.88,
    }
    _run_index_text(worker, engine, vision_meta=vision_meta)

    params = _update_params(engine)
    assert params.get("vision_priority") is True
    assert params.get("vision_title") == "Конспект по кинематике"
    assert params.get("replace_title") is True, "title заменяется даже поверх заполненного"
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
    delete_pos = next(
        i
        for i, (sql, _) in enumerate(engine.statements)
        if sql.strip().upper().startswith("DELETE FROM DOCUMENT_CHUNKS")
    )
    insert_pos = [
        i
        for i, (sql, _) in enumerate(engine.statements)
        if "INSERT INTO DOCUMENT_CHUNKS" in sql.upper()
    ]
    assert insert_pos and delete_pos < insert_pos[0]


def test_vision_low_confidence_keeps_old_metadata() -> None:
    """confidence < 0.55 — старые метаданные scraper не перезаписываются."""
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True,
        "reject_reason": "",
        "title": "Может быть физика, а может и нет",
        "summary": "Неуверенное описание.",
        "db_type": "lecture",
        "subject_id": 5,
        "subject_name": "Физика",
        "teacher_hint": "Петров Пётр Петрович",
        "confidence": 0.4,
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
    """Vision недоступен (None) — поля scraper и метаданные сохраняются."""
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
    """Повторный reprocess (`_index_text` дважды) не плодит дубликаты чанков."""
    worker = importlib.import_module("app.worker")
    engine = _IndexEngine()
    vision_meta = {
        "is_educational": True,
        "reject_reason": "",
        "title": "Конспект по кинематике",
        "summary": "Описание Vision.",
        "db_type": "lecture",
        "subject_id": 5,
        "subject_name": "Физика",
        "confidence": 0.9,
    }
    _run_index_text(worker, engine, vision_meta=vision_meta)
    first = list(engine.chunks.get(901, []))
    assert len(first) > 1, "ожидалось несколько чанков для текста-образца"

    _run_index_text(worker, engine, vision_meta=vision_meta)
    second = list(engine.chunks.get(901, []))
    assert len(second) == len(first), (
        f"после reprocess чанков {len(second)}, ожидалось {len(first)} (дубликаты?)"
    )


def test_vision_teacher_verification() -> None:
    """Для anonymous-source неподтверждённая подпись Vision не публикуется."""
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


def test_parse_vision_json_old_format_not_educational() -> None:
    """Старый формат (без `is_educational`) с «не учебный материал» — не approved."""
    worker = importlib.import_module("app.worker")
    vision = worker.vision
    old_photo = vision.parse_vision_json(
        '{"title": "Фото: обезьяна со снежным комом (не учебный материал)", '
        '"summary": "", "confidence": 0.8}'
    )
    assert old_photo.get("is_educational") is False
    assert old_photo.get("reject_reason"), "причина должна заполниться из текста"

    explicit_true = vision.parse_vision_json(
        '{"title": "Мем (не учебный материал)", "is_educational": true, '
        '"summary": "шутка", "confidence": 0.9}'
    )
    assert explicit_true.get("is_educational") is False

    normal = vision.parse_vision_json(
        '{"title": "Конспект по физике", "summary": "Формулы кинематики", '
        '"is_educational": true, "confidence": 0.9}'
    )
    assert normal.get("is_educational") is True


def _patch_pdf_vision(p, worker, *, describe_results, page_count):  # noqa: ANN001
    """Моки Vision для PDF: страницы 1–N и перепроверка следующих страниц."""
    state = {"prepare_calls": [], "describe_calls": 0}
    prepare_calls = state["prepare_calls"]

    def fake_prepare(data, *, max_pages=1, max_px=1280, quality=75, is_pdf=False, first_page=1):
        prepare_calls.append({"first_page": first_page, "max_pages": max_pages})
        available = max(0, int(page_count) - int(first_page) + 1)
        count = max(0, min(int(max_pages), available if page_count else int(max_pages)))
        return [f"page-{first_page + i}".encode() for i in range(count)]

    def fake_describe(images, *, user_text="", call=None):
        index = state["describe_calls"]
        state["describe_calls"] += 1
        return dict(describe_results[min(index, len(describe_results) - 1)])

    p.setattr(worker.settings, "vision_enabled", True)
    p.setattr(worker.settings, "vision_min_ocr_chars", 80)
    p.setattr(worker.settings, "vision_max_pages", 2)
    p.setattr(worker, "_resolve_vision_subject", lambda hint: (None, ""))
    p.setattr(worker.vision, "prepare_page_images", fake_prepare)
    p.setattr(worker.vision, "describe_pages", fake_describe)
    p.setattr(worker.vision, "pdf_page_count", lambda data: int(page_count))
    return state


_NOT_EDUCATIONAL = {
    "is_educational": False,
    "reject_reason": "Декоративная иллюстрация/логотип МАИ",
    "title": "",
    "summary": "",
    "db_type": "other",
    "confidence": 0.93,
}
_EDUCATIONAL = {
    "is_educational": True,
    "reject_reason": "",
    "title": "Лекции по физике: кинематика",
    "summary": "Определения скорости, ускорения, законы Ньютона и примеры задач.",
    "db_type": "lecture",
    "confidence": 0.88,
}


def test_multipage_pdf_cover_rescued_by_second_page() -> None:
    """Логотип на 1-й странице PDF + учебный текст на 2-й → не rejected."""
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_pdf_vision(
            p,
            worker,
            describe_results=[_NOT_EDUCATIONAL, _EDUCATIONAL],
            page_count=5,
        )
        result = worker._vision_for_material(
            803,
            b"%PDF-1.4 fake",
            worker.extractors.KIND_PDF,
            "--- Страница 1 ---\nМАИ",
            {"title": "Лекции (PDF) [Фото]", "subject_id": None},
            force_media=True,
            is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result, "Vision-результат должен вернуться"
    assert result.get("is_educational") is True
    assert result.get("pdf_cover_rescue") is True
    assert state["describe_calls"] == 2, "должна быть перепроверка страниц 2–3"
    assert state["prepare_calls"][-1]["first_page"] == 3, (
        "после страниц 1–2 перепроверяются следующие доступные страницы"
    )


def test_multipage_pdf_cover_text_rescue_stays_pending() -> None:
    """Vision по-прежнему видит логотип, но текст других страниц учебный → pending."""
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        _patch_pdf_vision(
            p,
            worker,
            describe_results=[_NOT_EDUCATIONAL, _NOT_EDUCATIONAL],
            page_count=5,
        )
        tail = (
            "--- Страница 1 ---\nМАИ\n\n"
            "--- Страница 2 ---\n"
            + "Определение предела последовательности и свойства сходящихся "
            "последовательностей. Теорема Вейерштрасса о монотонной "
            "ограниченной последовательности, примеры вычисления пределов. "
            "Формулы и обозначения: lim, epsilon, delta. " * 3
        )
        result = worker._vision_for_material(
            803,
            b"%PDF-1.4 fake",
            worker.extractors.KIND_PDF,
            tail,
            {"title": "Лекции (PDF) [Фото]", "subject_id": None},
            force_media=True,
            is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result and result.get("is_educational") is False
    assert result.get("needs_review") is True
    assert str(result.get("review_note") or "").startswith("AI Vision:")

    # `_process`: такой PDF не отклоняется, остаётся `pending`, approve_moderation=False.
    p2 = Patcher()
    try:
        mocks = _patch_process_mocks(p2, worker, vision_meta=dict(result))
        p2.setattr(
            worker.extractors,
            "detect_kind",
            lambda *a, **k: worker.extractors.KIND_PDF,
        )
        note_text = (
            "--- Страница 1 ---\nМАИ\n\n--- Страница 2 ---\n"
            + "Определение предела последовательности и свойства сходящихся "
            "последовательностей. Теорема Вейерштрасса, примеры и формулы. " * 4
        )
        p2.setattr(
            worker.image_ocr,
            "extract_pdf_text",
            lambda data, **k: (note_text, None),
        )
        p2.setattr(worker.image_ocr, "pdf_is_scan", lambda data, **k: True)
        worker._process(803, "tests/lecture-cover.pdf")
    finally:
        p2.undo()

    assert mocks["rejected"] == [], "PDF с учебным текстом нельзя удалять автоматически"
    statuses = [status for status, _ in mocks["moderation"]]
    assert "pending" in statuses
    assert any(
        status == "pending" and str(note or "").startswith("AI Vision:")
        for status, note in mocks["moderation"]
    )
    # W2-03 (P3-03): при `needs_review=True` материал остаётся в `pending` и НЕ тратит
    # CPU/RAM на индексацию чанков в карантине.
    assert mocks["indexed"] == [], "needs_review=True не должен индексировать чанки в карантине"


def test_single_page_pdf_logo_still_rejected() -> None:
    """Одностраничный PDF-логотип без учебного текста отклоняется как раньше."""
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_pdf_vision(
            p,
            worker,
            describe_results=[_NOT_EDUCATIONAL],
            page_count=1,
        )
        result = worker._vision_for_material(
            1658,
            b"%PDF-1.4 fake",
            worker.extractors.KIND_PDF,
            "--- Страница 1 ---\nМАИ",
            {"title": "Логотип", "subject_id": None},
            force_media=True,
            is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result is not None
    assert result.get("is_educational") is False
    assert not result.get("needs_review")
    assert state["describe_calls"] == 1, "для одностраничного PDF повторный вызов не нужен"


def test_vision_audit_loop_guard_markers() -> None:
    """Фаза 23: после прогона запись получает `AI Vision:` — цикла переобработки нет."""
    worker = importlib.import_module("app.worker")
    assert worker.VISION_PDF_REVIEW_NOTE.startswith("AI Vision:")
    engine = _IndexEngine()
    _run_index_text(
        worker,
        engine,
        vision_meta={
            "is_educational": True,
            "reject_reason": "",
            "title": "Конспект по физике",
            "summary": "Формулы кинематики",
            "db_type": "lecture",
            "subject_id": 5,
            "subject_name": "Физика",
            "confidence": 0.9,
        },
    )
    params = _update_params(engine)
    assert params.get("approve_moderation") is True
    assert str(params.get("approve_note") or "").startswith("AI Vision:"), (
        "маркер AI Vision: должен выставляться и для уже approved материалов"
    )


def main() -> int:
    checks = [
        ("reject_non_educational_cleanup", test_reject_non_educational_deletes_and_marks),
        ("process_rejects_non_educational", test_process_rejects_non_educational_photo),
        ("process_pending_without_vision", test_process_keeps_pending_when_vision_unavailable),
        ("process_approves_educational", test_process_approves_educational_photo),
        ("vision_force_media_gate", test_vision_for_material_forces_media_gate),
        ("vision_priority_threshold", test_vision_priority_threshold),
        ("vision_overrides_scraper_metadata", test_vision_overrides_scraper_metadata),
        (
            "vision_low_confidence_keeps_metadata",
            test_vision_low_confidence_keeps_old_metadata,
        ),
        ("vision_api_error_keeps_metadata", test_vision_api_error_keeps_old_metadata),
        ("reprocess_no_chunk_duplicates", test_reprocess_does_not_duplicate_chunks),
        ("vision_teacher_verification", test_vision_teacher_verification),
        ("vision_old_format_not_educational", test_parse_vision_json_old_format_not_educational),
        ("vision_pdf_cover_rescue_second_page", test_multipage_pdf_cover_rescued_by_second_page),
        (
            "vision_pdf_cover_text_review_pending",
            test_multipage_pdf_cover_text_rescue_stays_pending,
        ),
        ("vision_pdf_single_page_rejected", test_single_page_pdf_logo_still_rejected),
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
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
