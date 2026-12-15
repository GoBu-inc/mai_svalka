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
    worker = importlib.import_module("app.worker")
    log: list = []
    removed: list[str] = []
    p = Patcher()
    try:
        p.setattr(worker, "_db_engine", lambda: _FakeEngine(log))
        p.setattr(worker.storage, "remove", lambda key: removed.append(str(key)))
        worker._reject_non_educational(42, "мем с котом")
    finally:
        p.undo()

    sql_all = "\n".join(sql for sql, _ in log)
    assert "DELETE FROM material_files WHERE material_id" in sql_all
    assert "DELETE FROM document_chunks WHERE material_id" in sql_all
    assert "DELETE FROM material_phashes WHERE material_id" in sql_all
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
    assert removed == ["tests/meme.pdf"]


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
    # note передаётся 4-м позиционным аргументом `_index_text`.
    positional = state["indexed"][0].get("positional") or ()
    note = str(positional[3] if len(positional) > 3 else "")
    assert "[Vision:" in note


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


def main() -> int:
    checks = [
        ("reject_non_educational_cleanup", test_reject_non_educational_deletes_and_marks),
        ("process_rejects_non_educational", test_process_rejects_non_educational_photo),
        ("process_pending_without_vision", test_process_keeps_pending_when_vision_unavailable),
        ("process_approves_educational", test_process_approves_educational_photo),
        ("vision_force_media_gate", test_vision_for_material_forces_media_gate),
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
