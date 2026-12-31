"""Фаза 19: DeepSeek-only backend, стоп-кран, Vision-триггер/сжатие/формат.

Запуск: `docker compose exec backend python -m tests.test_deepseek_policy`
Без torch и без реальной сети/ключей.
"""
from __future__ import annotations

import asyncio
import base64
import io
import tempfile
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app import llm_budget
from app import llm_client as llm
from app.services import vision
from app.services.metadata_policy import DEFAULT_WORKER_PROVIDER, metadata_provider


class Patcher:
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


class FakeResponse:
    def __init__(self, content: str, usage: dict | None = None, data: dict | None = None):
        self._content = content
        self._usage = usage or {
            "prompt_tokens": 120,
            "prompt_cache_hit_tokens": 60,
            "completion_tokens": 30,
        }
        self._data = data

    @property
    def status_code(self) -> int:
        return 200

    def json(self) -> dict:
        if self._data is not None:
            return self._data
        return {
            "choices": [{"message": {"content": self._content}}],
            "usage": self._usage,
        }


class FakeSyncClient:
    captured: dict = {}
    calls = 0
    fail = False

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, *, json=None, headers=None):
        FakeSyncClient.calls += 1
        if FakeSyncClient.fail:
            raise AssertionError("сеть не должна вызываться")
        FakeSyncClient.captured = {"url": url, "payload": json, "headers": headers}
        return FakeResponse('{"ok": true}')


class FakeAsyncClient:
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, *, json=None, headers=None):
        FakeAsyncClient.calls += 1
        return FakeResponse("живой ответ")


def _reset_budget(settings, tmpdir: str) -> None:
    settings.redis_url = ""
    settings.llm_budget_state = str(Path(tmpdir) / "llm_budget.json")
    llm_budget.reset_state_for_tests(settings)


def check_gigachat_disabled(p: Patcher) -> bool:
    p.setattr(llm.settings, "llm_provider", "gigachat")
    p.setattr(llm.settings, "llm_fallback_provider", "gigachat")
    return (
        llm.provider() == "deepseek"
        and llm.provider_chain() == ["deepseek"]
        and llm.fallback_provider() is None
        and metadata_provider("gigachat") == "deepseek"
        and DEFAULT_WORKER_PROVIDER == "deepseek"
        and not hasattr(llm, "gigachat_chat")
        and not hasattr(llm, "gigachat_chat_sync")
        and not hasattr(llm.settings, "gigachat_credentials")
    )


def check_sync_payload_and_budget(p: Patcher) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        _reset_budget(llm.settings, tmp)
        p.setattr(llm.settings, "deepseek_api_key", "test-key")
        p.setattr(llm.settings, "deepseek_base_url", "https://deepseek.test")
        p.setattr(llm.settings, "deepseek_model", "deepseek-flash")
        p.setattr(llm.settings, "deepseek_autoheal_reasoning_effort", "none")
        p.setattr(llm.settings, "llm_max_output_tokens", 400)
        p.setattr(llm.httpx, "Client", FakeSyncClient)
        FakeSyncClient.calls = 0
        FakeSyncClient.fail = False
        text = llm.deepseek_chat_sync(
            [{"role": "user", "content": "json"}], json_mode=True, retries=1
        )
        payload = FakeSyncClient.captured.get("payload") or {}
        snap = llm_budget.snapshot(llm.settings)
        return (
            text == '{"ok": true}'
            and payload.get("model") == "deepseek-flash"
            and payload.get("reasoning_effort") == "none"
            and payload.get("max_tokens") == 400
            and payload.get("response_format") == {"type": "json_object"}
            and snap["text_calls"] == 1
            and snap["prompt_cache_hit_tokens"] == 60
            and snap["yuan"] > 0
        )


def check_stop_cock_background_and_live(p: Patcher) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        _reset_budget(llm.settings, tmp)
        p.setattr(llm.settings, "llm_max_daily_yuan", 0.000001)
        llm_budget.record_usage(
            llm.settings,
            {"prompt_tokens": 100000, "completion_tokens": 100000},
            kind="text",
        )
        allowed, reason = llm_budget.check_budget(llm.settings, "text")
        if allowed or "LLM_MAX_DAILY_YUAN" not in reason:
            return False
        FakeSyncClient.fail = True
        FakeSyncClient.calls = 0
        p.setattr(llm.httpx, "Client", FakeSyncClient)
        blocked = False
        try:
            llm.deepseek_chat_sync([{"role": "user", "content": "q"}], retries=1)
        except llm.LLMUnavailable as exc:
            blocked = "лимит" in str(exc)
        finally:
            FakeSyncClient.fail = False
        # Живой запрос пользователя не блокируется стоп-краном.
        p.setattr(llm.httpx, "AsyncClient", FakeAsyncClient)
        FakeAsyncClient.calls = 0
        live = asyncio.run(llm.deepseek_chat([{"role": "user", "content": "q"}], retries=1))
        return blocked and FakeSyncClient.calls == 0 and live == "живой ответ" and FakeAsyncClient.calls == 1


def check_vision_double_trigger() -> bool:
    settings = SimpleNamespace(vision_enabled=True, vision_min_ocr_chars=80)
    cases = [
        (vision.vision_trigger(settings, is_image=True, is_scanned_pdf=False, ocr_text="абв", subject_id=None), True),
        (vision.vision_trigger(settings, is_image=True, is_scanned_pdf=False, ocr_text="а" * 100, subject_id=None), False),
        (vision.vision_trigger(settings, is_image=True, is_scanned_pdf=False, ocr_text="", subject_id=5), False),
        (vision.vision_trigger(settings, is_image=False, is_scanned_pdf=False, ocr_text="", subject_id=None), False),
        (vision.vision_trigger(settings, is_image=False, is_scanned_pdf=True, ocr_text="--- Страница 1 ---\n12", subject_id=None), True),
    ]
    return all(
        (result[0] == expected) for result, expected in cases
    ) and vision.meaningful_chars("--- Страница 1 ---\nПривет, 42!") == 8


def check_noisy_ocr_trigger() -> bool:
    """Фаза 20: OCR-кракозябры («ПЕ ми 3 tere т)») не обходят триггер Vision."""
    settings = SimpleNamespace(vision_enabled=True, vision_min_ocr_chars=80)
    garbage = "«ПЕ ми 3 tere т)»"
    long_garbage = " ".join([garbage] * 40)
    normal = "§4. Ранг матрицы, обратные матрицы, СЛАУ"
    return (
        vision.is_noisy_ocr(garbage)
        and vision.is_noisy_ocr(long_garbage)
        and not vision.is_noisy_ocr(normal)
        and not vision.is_noisy_ocr("а" * 100)
        and vision.meaningful_chars(long_garbage) >= 80
        and vision.vision_trigger(
            settings, is_image=True, is_scanned_pdf=False, ocr_text=garbage, subject_id=None
        )[0]
        and vision.vision_trigger(
            settings, is_image=False, is_scanned_pdf=True, ocr_text=long_garbage, subject_id=None
        )[0]
        and not vision.vision_trigger(
            settings, is_image=True, is_scanned_pdf=False, ocr_text=long_garbage, subject_id=5
        )[0]
    )


def check_vision_resize_1280() -> bool:
    buffer = io.BytesIO()
    Image.new("RGB", (3000, 1000), (240, 240, 240)).save(buffer, format="PNG")
    pages = vision.prepare_page_images(
        buffer.getvalue(), max_pages=1, max_px=1280, quality=75, is_pdf=False
    )
    if len(pages) != 1:
        return False
    with Image.open(io.BytesIO(pages[0])) as image:
        return image.format == "JPEG" and max(image.size) == 1280 and image.size[1] <= 1280


def check_vision_payload(p: Patcher) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        _reset_budget(llm.settings, tmp)
        p.setattr(llm.settings, "deepseek_api_key", "test-key")
        p.setattr(llm.settings, "deepseek_base_url", "https://deepseek.test")
        p.setattr(llm.settings, "deepseek_model", "deepseek-flash")
        p.setattr(llm.settings, "deepseek_autoheal_reasoning_effort", "none")
        p.setattr(llm.settings, "llm_max_output_tokens", 400)
        p.setattr(llm.settings, "vision_max_output_tokens", 800)
        p.setattr(llm.settings, "vision_max_calls_per_day", 100)
        p.setattr(llm.httpx, "Client", FakeSyncClient)
        FakeSyncClient.calls = 0
        FakeSyncClient.fail = False
        encoded = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
        text = llm.deepseek_vision_sync(
            vision.VISION_SYSTEM, "Опиши", [encoded], retries=1
        )
        payload = FakeSyncClient.captured.get("payload") or {}
        messages = payload.get("messages") or []
        user_content = messages[-1].get("content") if messages else []
        image_parts = [
            part for part in (user_content or []) if isinstance(part, dict) and part.get("type") == "image_url"
        ]
        snap = llm_budget.snapshot(llm.settings)
        return (
            text == '{"ok": true}'
            and payload.get("model") == "deepseek-flash"
            and payload.get("reasoning_effort") == "none"
            and payload.get("max_tokens") == 800
            and bool(image_parts)
            and image_parts[0]["image_url"].get("detail") == "auto"
            and image_parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
            and snap["vision_calls"] == 1
            and snap["text_calls"] == 0
        )


def check_vision_parse_strict_json() -> bool:
    parsed = vision.parse_vision_json(
        '```json\n{"title": "Конспект", "subject_hint": "Физика", "teacher_hint": "", '
        '"material_type": "конспект", "summary": "Формулы кинематики", '
        '"is_educational": true, "confidence": 0.81}\n```'
    )
    old_missing_flag = vision.parse_vision_json(
        '{"title": "Конспект", "subject_hint": "Физика", "material_type": "конспект", '
        '"summary": "Формулы кинематики", "confidence": 0.81}'
    )
    str_flag = vision.parse_vision_json(
        '{"title": "Конспект", "is_educational": "true", "summary": "Формулы", "confidence": 0.8}'
    )
    truncated = vision.parse_vision_json(
        '{"title": "Чертёж детали", "subject_hint": "Инженерная графика", '
        '"is_educational": true, "confidence": 0.9, "summary": "Обрезанный текст формулы'
    )
    return (
        parsed.get("title") == "Конспект"
        and parsed.get("db_type") == "lecture"
        and parsed.get("summary") == "Формулы кинематики"
        and parsed.get("confidence") == 0.81
        and parsed.get("is_educational") is True
        and parsed.get("reject_reason") == ""
        and truncated.get("is_educational") is True
        and truncated.get("title") == "Чертёж детали"
        # W1-02 (P1-22): отсутствие is_educational или не-bool значение → fail-closed ({}).
        and old_missing_flag == {}
        and str_flag == {}
    )


def check_vision_force_media_gate() -> bool:
    """Фаза 21: force_media игнорирует subject_id и длинный OCR."""
    settings = SimpleNamespace(vision_enabled=True, vision_min_ocr_chars=80)
    long_ocr = "Конспект лекций по физике. Ранг матрицы и СЛАУ. " * 10
    forced = vision.vision_trigger(
        settings,
        is_image=True,
        is_scanned_pdf=False,
        ocr_text=long_ocr,
        subject_id=7,
        force_media=True,
    )
    default = vision.vision_trigger(
        settings,
        is_image=True,
        is_scanned_pdf=False,
        ocr_text=long_ocr,
        subject_id=7,
    )
    disabled = vision.vision_trigger(
        SimpleNamespace(vision_enabled=False, vision_min_ocr_chars=80),
        is_image=True,
        is_scanned_pdf=False,
        ocr_text=long_ocr,
        subject_id=7,
        force_media=True,
    )
    return (
        forced == (True, "forced_media_gate")
        and default[0] is False
        and disabled[0] is False
    )


def check_vision_non_educational_json() -> bool:
    """Фаза 21: is_educational=false + reject_reason разбираются и не бракуются."""
    parsed = vision.parse_vision_json(
        '{"is_educational": false, "reject_reason": "мем с котом", '
        '"title": "", "summary": "", "confidence": 0.9}'
    )
    if parsed.get("is_educational") is not False:
        return False
    if parsed.get("reject_reason") != "мем с котом":
        return False

    def fake_call(system, user, images, retries=1):
        return (
            '{"is_educational": false, "reject_reason": "скриншот переписки", '
            '"title": "", "summary": "", "confidence": 0.95}'
        )

    result = vision.describe_pages([b"\xff\xd8\xff\xd9"], call=fake_call)
    if not result or result.get("is_educational") is not False:
        return False
    if result.get("reject_reason") != "скриншот переписки":
        return False
    # Валидный «учебный» JSON без title/summary по-прежнему бракуется.
    empty_edu = vision.describe_pages(
        [b"\xff\xd8\xff\xd9"],
        call=lambda system, user, images, retries=1: (
            '{"is_educational": true, "title": "", "summary": ""}'
        ),
    )
    return empty_edu is None


def main() -> int:
    p = Patcher()
    try:
        results = {
            "gigachat_disabled": check_gigachat_disabled(p),
            "sync_payload_budget": check_sync_payload_and_budget(p),
            "stop_cock_background_live": check_stop_cock_background_and_live(p),
            "vision_double_trigger": check_vision_double_trigger(),
            "noisy_ocr_trigger": check_noisy_ocr_trigger(),
            "vision_resize_1280": check_vision_resize_1280(),
            "vision_payload": check_vision_payload(p),
            "vision_parse_json": check_vision_parse_strict_json(),
            "vision_force_media_gate": check_vision_force_media_gate(),
            "vision_non_educational_json": check_vision_non_educational_json(),
        }
    finally:
        p.undo()

    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
