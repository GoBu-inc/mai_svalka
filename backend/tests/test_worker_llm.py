"""Тесты фонового LLM: нет `NameError`, платный DeepSeek в worker не вызывается.

Запуск: `docker compose exec backend python -m tests.test_worker_llm`

Проверяем две регрессии из логов `worker` (2026-12-12):
1. `NameError: name '_log_provider_once' is not defined` — успешный ответ DeepSeek
   в синхронном пути падал уже ПОСЛЕ получения 200 OK;
2. массовый сбор материалов дёргал платный DeepSeek на файлах, которые `scraper`
   уже классифицировал на бесплатном GigaChat.
"""
import sys
from types import SimpleNamespace

from app import llm_client
from app.services import metadata_policy
from app.services.metadata_policy import metadata_provider, should_skip_metadata_llm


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
    """Материалы scraper и anonymous-source не должны доходить до LLM."""
    return (
        should_skip_metadata_llm(["scraper", "anonymous-source"]) is True
        and should_skip_metadata_llm(["scraper"]) is True
        and should_skip_metadata_llm(["anonymous-source"]) is True
        and should_skip_metadata_llm(["user-upload"]) is False
        and should_skip_metadata_llm(None) is False
    )


def check_worker_provider_is_always_deepseek() -> bool:
    """Фон (worker/worker-bulk) переведён на DeepSeek; GigaChat не принимается."""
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

    def fake_chat_sync(messages, *, temperature=0.0, json_mode=False, providers=None):
        seen["providers"] = providers
        return "Название: Тест\nПредмет: Физика\nПреподаватель: \nКурс: 2"

    monkeypatch.setattr(ai_service, "chat_sync", fake_chat_sync)
    data = ai_service.extract_metadata_sync("текст документа", provider="deepseek")
    return seen.get("providers") == ["deepseek"] and data.get("title") == "Тест"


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
