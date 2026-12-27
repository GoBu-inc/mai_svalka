"""Фаза 21 (часть 1/2): Vision-гейт для фото/сканов, отказ не-учебных и rescue многостраничных PDF."""
from __future__ import annotations

import importlib
import json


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


def _patch_process_mocks(p: Patcher, worker, *, vision_meta):  # noqa: ANN001
    state = {"moderation": [], "indexed": [], "rejected": [], "vision_calls": []}
    p.setattr(worker, "update_status", lambda *a, **k: None)
    p.setattr(worker, "_material_tags", lambda mid: ["scraper", "photo-material"])
    p.setattr(worker, "_download", lambda key: b"fake-image-bytes")
    p.setattr(worker.extractors, "detect_kind", lambda *a, **k: worker.extractors.KIND_IMAGE)
    p.setattr(
        worker.image_ocr,
        "extract_image_text",
        lambda data, lang="rus+eng": ("--- Страница 1 ---\nКонспект лекций", None),
    )
    p.setattr(worker, "_material_context", lambda mid: {"title": "Тест", "subject_id": 5})

    def fake_vision(material_id, data, kind, text, context, **kwargs):  # noqa: ANN001
        state["vision_calls"].append(kwargs)
        return vision_meta

    p.setattr(worker, "_vision_for_material", fake_vision)
    p.setattr(worker, "_set_moderation_status", lambda mid, status, note=None, **k: state["moderation"].append((status, note)))
    p.setattr(worker, "_reject_non_educational", lambda mid, reason: state["rejected"].append(reason))
    p.setattr(worker, "_index_text", lambda *a, **k: state["indexed"].append({**k, "positional": a}))
    return state


def test_reject_non_educational_deletes_and_marks() -> None:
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

    note_values = [params.get("note") for sql, params in log if "UPDATE materials" in sql and params.get("note")]
    assert note_values and note_values[0] == "AI Vision: мем с котом"
    outbox_rows = [params for sql, params in log if "INSERT INTO outbox_events" in sql]
    assert len(outbox_rows) == 1
    assert outbox_rows[0]["event_type"] == "delete_minio_object"
    assert json.loads(outbox_rows[0]["payload"])["storage_key"] == "tests/meme.pdf"
    assert direct_removed == [], f"прямой storage.remove запрещён: {direct_removed}"
    assert drained == [True], "ожидался drain_outbox_sync_best_effort после commit"


def test_process_rejects_non_educational_photo() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_process_mocks(
            p, worker,
            vision_meta={"is_educational": False, "reject_reason": "мем с котом", "title": "", "summary": "", "confidence": 0.95},
        )
        worker._process(7, "tests/meme.pdf")
    finally:
        p.undo()

    assert state["vision_calls"]
    assert state["vision_calls"][0].get("force_media") is True
    assert state["rejected"] == ["мем с котом"]
    assert state["indexed"] == []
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
    assert "pending" in statuses
    assert any("Vision" in str(note) for note in notes)
    assert state["indexed"]
    assert state["indexed"][0].get("approve_moderation") is False
    assert state["rejected"] == []


def test_process_approves_educational_photo() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_process_mocks(
            p, worker,
            vision_meta={
                "is_educational": True, "reject_reason": "", "title": "Конспект по физике",
                "summary": "Формулы кинематики", "db_type": "lecture", "confidence": 0.9,
                "subject_id": None, "subject_name": "",
            },
        )
        worker._process(9, "tests/lekture.pdf")
    finally:
        p.undo()

    assert state["indexed"]
    assert state["indexed"][0].get("approve_moderation") is True
    assert state["rejected"] == []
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
        return {"is_educational": True, "reject_reason": "", "title": "Конспект", "summary": "Формулы", "db_type": "lecture", "confidence": 0.9}

    p.setattr(worker.settings, "vision_enabled", True)
    p.setattr(worker.settings, "vision_min_ocr_chars", 80)
    p.setattr(worker, "_resolve_vision_subject", lambda hint: (None, ""))
    p.setattr(worker.vision, "prepare_page_images", lambda *a, **k: [b"img"])
    p.setattr(worker.vision, "describe_pages", fake_describe)
    try:
        long_ocr = "Конспект лекций по физике. Ранг матрицы и СЛАУ. " * 10
        result = worker._vision_for_material(1, b"img", worker.extractors.KIND_IMAGE, long_ocr, {"subject_id": 5, "title": "Тест"}, force_media=True)
        forced_called = called["describe"]
        worker._vision_for_material(2, b"img", worker.extractors.KIND_IMAGE, long_ocr, {"subject_id": 5, "title": "Тест"})
        default_called = called["describe"]
    finally:
        p.undo()

    assert result and result.get("is_educational") is True
    assert forced_called == 1
    assert default_called == 1


def test_parse_vision_json_old_format_not_educational() -> None:
    worker = importlib.import_module("app.worker")
    vision = worker.vision
    old_photo = vision.parse_vision_json(
        '{"title": "Фото: обезьяна со снежным комом (не учебный материал)", "summary": "", "confidence": 0.8}'
    )
    assert old_photo.get("is_educational") is False
    assert old_photo.get("reject_reason")

    explicit_true = vision.parse_vision_json(
        '{"title": "Мем (не учебный материал)", "is_educational": true, "summary": "шутка", "confidence": 0.9}'
    )
    assert explicit_true.get("is_educational") is False

    normal = vision.parse_vision_json(
        '{"title": "Конспект по физике", "summary": "Формулы кинематики", "is_educational": true, "confidence": 0.9}'
    )
    assert normal.get("is_educational") is True


def _patch_pdf_vision(p, worker, *, describe_results, page_count):  # noqa: ANN001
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
    "is_educational": False, "reject_reason": "Декоративная иллюстрация/логотип МАИ",
    "title": "", "summary": "", "db_type": "other", "confidence": 0.93,
}
_EDUCATIONAL = {
    "is_educational": True, "reject_reason": "", "title": "Лекции по физике: кинематика",
    "summary": "Определения скорости, ускорения, законы Ньютона и примеры задач.",
    "db_type": "lecture", "confidence": 0.88,
}


def test_multipage_pdf_cover_rescued_by_second_page() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_pdf_vision(p, worker, describe_results=[_NOT_EDUCATIONAL, _EDUCATIONAL], page_count=5)
        result = worker._vision_for_material(
            803, b"%PDF-1.4 fake", worker.extractors.KIND_PDF, "--- Страница 1 ---\nМАИ",
            {"title": "Лекции (PDF) [Фото]", "subject_id": None}, force_media=True, is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result and result.get("is_educational") is True
    assert result.get("pdf_cover_rescue") is True
    assert state["describe_calls"] == 2
    assert state["prepare_calls"][-1]["first_page"] == 3


def test_multipage_pdf_cover_text_rescue_stays_pending() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        _patch_pdf_vision(p, worker, describe_results=[_NOT_EDUCATIONAL, _NOT_EDUCATIONAL], page_count=5)
        tail = (
            "--- Страница 1 ---\nМАИ\n\n--- Страница 2 ---\n"
            + "Определение предела последовательности и свойства сходящихся последовательностей. "
            "Теорема Вейерштрасса о монотонной ограниченной последовательности, примеры вычисления пределов. "
            "Формулы и обозначения: lim, epsilon, delta. " * 3
        )
        result = worker._vision_for_material(
            803, b"%PDF-1.4 fake", worker.extractors.KIND_PDF, tail,
            {"title": "Лекции (PDF) [Фото]", "subject_id": None}, force_media=True, is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result and result.get("is_educational") is False
    assert result.get("needs_review") is True
    assert str(result.get("review_note") or "").startswith("AI Vision:")

    p2 = Patcher()
    try:
        mocks = _patch_process_mocks(p2, worker, vision_meta=dict(result))
        p2.setattr(worker.extractors, "detect_kind", lambda *a, **k: worker.extractors.KIND_PDF)
        note_text = (
            "--- Страница 1 ---\nМАИ\n\n--- Страница 2 ---\n"
            + "Определение предела последовательности и свойства сходящихся последовательностей. "
            "Теорема Вейерштрасса, примеры и формулы. " * 4
        )
        p2.setattr(worker.image_ocr, "extract_pdf_text", lambda data, **k: (note_text, None))
        p2.setattr(worker.image_ocr, "pdf_is_scan", lambda data, **k: True)
        worker._process(803, "tests/lecture-cover.pdf")
    finally:
        p2.undo()

    assert mocks["rejected"] == []
    statuses = [status for status, _ in mocks["moderation"]]
    assert "pending" in statuses
    assert any(status == "pending" and str(note or "").startswith("AI Vision:") for status, note in mocks["moderation"])
    assert mocks["indexed"] == []


def test_single_page_pdf_logo_still_rejected() -> None:
    worker = importlib.import_module("app.worker")
    p = Patcher()
    try:
        state = _patch_pdf_vision(p, worker, describe_results=[_NOT_EDUCATIONAL], page_count=1)
        result = worker._vision_for_material(
            1658, b"%PDF-1.4 fake", worker.extractors.KIND_PDF, "--- Страница 1 ---\nМАИ",
            {"title": "Логотип", "subject_id": None}, force_media=True, is_scanned_pdf=True,
        )
    finally:
        p.undo()

    assert result is not None
    assert result.get("is_educational") is False
    assert not result.get("needs_review")
    assert state["describe_calls"] == 1


def main() -> int:
    checks = [
        ("reject_non_educational_cleanup", test_reject_non_educational_deletes_and_marks),
        ("process_rejects_non_educational", test_process_rejects_non_educational_photo),
        ("process_pending_without_vision", test_process_keeps_pending_when_vision_unavailable),
        ("process_approves_educational", test_process_approves_educational_photo),
        ("vision_force_media_gate", test_vision_for_material_forces_media_gate),
        ("vision_old_format_not_educational", test_parse_vision_json_old_format_not_educational),
        ("vision_pdf_cover_rescue_second_page", test_multipage_pdf_cover_rescued_by_second_page),
        ("vision_pdf_cover_text_review_pending", test_multipage_pdf_cover_text_rescue_stays_pending),
        ("vision_pdf_single_page_rejected", test_single_page_pdf_logo_still_rejected),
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
    print(f"ИТОГ part1: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
