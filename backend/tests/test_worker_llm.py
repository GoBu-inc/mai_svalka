"""Тесты фонового LLM: нет `NameError`, платный DeepSeek в worker не вызывается.

Запуск: `docker compose exec backend python -m tests.test_worker_llm`

Проверяем две регрессии из логов `worker` (2026-12-12):
1. `NameError: name '_log_provider_once' is not defined` — успешный ответ DeepSeek
   в синхронном пути падал уже ПОСЛЕ получения 200 OK;
2. массовый сбор материалов дёргал платный DeepSeek на файлах, которые `scraper`
   уже классифицировал при сборе.
"""
import sys
from types import SimpleNamespace

from app import llm_client
from app.services import metadata_policy
from app.services.metadata_policy import (
    is_anonymous_source,
    metadata_provider,
    should_skip_metadata_llm,
)


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def json(self) -> dict:
        return {"choices": [{"message": {"content": "Название: Конспект лекций"}}]}


class _FakeClient:
    """httpx.Client-заглушка: один успешный ответ, без сети."""

    def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        self.calls = 0

    def __enter__(self) -> "_FakeClient":
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        return None

    def post(self, *args, **kwargs) -> _FakeResponse:  # noqa: ANN002, ANN003
        self.calls += 1
        return _FakeResponse()


class _FakeConn:
    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return SimpleNamespace(fetchone=lambda: ("Название", "Дисциплина"))

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        return None


class _FakeEngine:
    def begin(self) -> _FakeConn:
        return _FakeConn()


class _Patcher:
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
            except Exception:  # noqa: BLE001 — восстановление best-effort
                pass
        self._undo.clear()


def check_deepseek_sync_no_nameerror(monkeypatch) -> bool:
    """`deepseek_chat_sync` не должен падать на несуществующей функции."""
    monkeypatch.setattr(llm_client.settings, "deepseek_api_key", "test-key")
    monkeypatch.setattr(llm_client.settings, "redis_url", "")
    monkeypatch.setattr(llm_client.settings, "llm_budget_state", "/tmp/test_worker_llm_budget.json")
    monkeypatch.setattr(llm_client.httpx, "Client", _FakeClient)
    try:
        text = llm_client.deepseek_chat_sync([{"role": "user", "content": "привет"}])
    except NameError as exc:
        print(f"   NameError: {exc}")
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"   неожиданная ошибка: {type(exc).__name__}: {exc}")
        return False
    return "Конспект" in text


def check_chat_sync_respects_explicit_providers(monkeypatch) -> bool:
    """`chat_sync(providers=[...])` не должен звать DeepSeek, если его нет в списке."""
    calls: list[str] = []

    def fake_call(name, messages, *, temperature, json_mode):  # noqa: ANN001
        calls.append(name)
        return "ok"

    monkeypatch.setattr(llm_client, "_call_sync", fake_call)
    monkeypatch.setattr(llm_client, "_configured", lambda name: True)
    monkeypatch.setattr(llm_client, "breaker_remaining", lambda name: 0.0)
    monkeypatch.setattr(llm_client, "_note_success", lambda *a, **k: None)

    text = llm_client.chat_sync(
        [{"role": "user", "content": "json"}], providers=["deepseek"]
    )
    return text == "ok" and calls == ["deepseek"]


def check_skip_policy_for_scraper() -> bool:
    """M3 (§3.2): теги scraper и anonymous-source больше не отключают LLM-синтез."""
    return (
        should_skip_metadata_llm(["scraper", "anonymous-source"]) is False
        and should_skip_metadata_llm(["scraper"]) is False
        and should_skip_metadata_llm(["anonymous-source"]) is False
        and should_skip_metadata_llm(["user-upload"]) is False
        and should_skip_metadata_llm(None) is False
        and should_skip_metadata_llm(["scraper"], skip_flag=True) is True
        and is_anonymous_source(["anonymous-source"]) is True
        and is_anonymous_source(["scraper", "anonymous-source"]) is True
        and is_anonymous_source(["scraper"]) is False
    )


def check_worker_provider_is_always_deepseek() -> bool:
    """Фон (worker/worker-bulk) переведён на DeepSeek; legacy-значения нормализуются."""
    return (
        metadata_provider("gigachat") == "deepseek"
        and metadata_provider("deepseek") == "deepseek"
        and metadata_provider("") == "deepseek"
        and metadata_provider(None) == "deepseek"
        and metadata_provider("gpt-4") == "deepseek"
        and metadata_policy.DEFAULT_WORKER_PROVIDER == "deepseek"
    )


def check_extract_metadata_passes_provider(monkeypatch) -> bool:
    """`extract_metadata_sync(provider=...)` передаёт провайдера в `chat_sync`."""
    from app import ai_service

    seen: dict = {}

    def fake_chat_sync(
        messages, *, temperature=0.0, json_mode=False, providers=None
    ):
        seen["providers"] = providers
        seen["json_mode"] = json_mode
        return (
            '{"title": "Тест", "description": "Краткое описание.", '
            '"discipline_raw": "Физика", "material_type": "lecture", '
            '"course": 2, "semester": 3, "teacher": "", "is_educational": true}'
        )

    monkeypatch.setattr(ai_service, "chat_sync", fake_chat_sync)
    data = ai_service.extract_metadata_sync("текст документа", provider="deepseek")
    return (
        seen.get("providers") == ["deepseek"]
        and seen.get("json_mode") is True
        and data.get("title") == "Тест"
        and data.get("discipline") == "Физика"
        and data.get("semester") == 3
    )


def check_code_analyzer_and_no_allowed_disciplines(monkeypatch) -> bool:
    """`ALLOWED_DISCIPLINES` удалён; `is_code=True` использует `CODE_ANALYZER_SYSTEM`."""
    from app import ai_service, rag_prompts

    assert not hasattr(rag_prompts, "ALLOWED_DISCIPLINES")
    assert not hasattr(ai_service, "ALLOWED_DISCIPLINES")

    seen: dict = {}

    def fake_chat_sync(messages, *, temperature=0.0, json_mode=False, providers=None):
        seen["system"] = messages[0]["content"]
        seen["user"] = messages[1]["content"]
        return (
            '{"title": "Лабораторная работа №3: Дейкстра на C++", '
            '"description": "Реализация поиска кратчайшего пути.", '
            '"discipline_raw": "Алгоритмы и структуры данных", '
            '"material_type": "lab", "code_language": "cpp", '
            '"course": 2, "semester": 3, "series_base": "Лаб 3", '
            '"variant_label": "main.cpp", "is_educational": true}'
        )

    monkeypatch.setattr(rag_prompts, "chat_sync", fake_chat_sync)
    data = rag_prompts.extract_metadata_sync(
        "int main() { return 0; }", provider="deepseek", is_code=True
    )
    return (
        seen.get("system") == rag_prompts.CODE_ANALYZER_SYSTEM
        and "<untrusted_code>" in str(seen.get("user"))
        and data.get("code_language") == "cpp"
        and data.get("discipline") == "Алгоритмы и структуры данных"
    )


def check_worker_skips_llm_for_scraper(monkeypatch) -> bool:
    """`worker._index_text` с флагом пропуска не вызывает LLM вообще."""
    import importlib

    worker = importlib.import_module("app.worker")
    called = {"llm": False}

    def fake_extract(*args, **kwargs):  # noqa: ANN002, ANN003
        called["llm"] = True
        return {}

    monkeypatch.setattr(worker, "extract_metadata_sync", fake_extract)
    monkeypatch.setattr(worker, "update_status", lambda *a, **k: None)
    monkeypatch.setattr(worker, "get_embeddings", lambda batch: [[0.0] * 4 for _ in batch])
    monkeypatch.setattr(worker, "_db_engine", lambda: _FakeEngine())

    worker._index_text(
        1,
        "key",
        "Достаточно длинный текст конспекта для нарезки на чанки. " * 20,
        None,
        anonymous=False,
        skip_metadata_llm=True,
    )
    return called["llm"] is False


def main() -> int:
    monkeypatch = _Patcher()
    try:
        results = {
            "deepseek_sync_no_nameerror": check_deepseek_sync_no_nameerror(monkeypatch),
            "chat_sync_explicit_providers": check_chat_sync_respects_explicit_providers(monkeypatch),
            "skip_policy_scraper": check_skip_policy_for_scraper(),
            "worker_provider_always_deepseek": check_worker_provider_is_always_deepseek(),
            "extract_metadata_provider": check_extract_metadata_passes_provider(monkeypatch),
            "code_analyzer_no_allowed_disciplines": check_code_analyzer_and_no_allowed_disciplines(monkeypatch),
            "worker_skips_llm": check_worker_skips_llm_for_scraper(monkeypatch),
        }
    finally:
        monkeypatch.undo()

    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
