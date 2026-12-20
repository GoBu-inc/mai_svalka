"""Тесты W1-01b для scraper: полное удаление GigaChat и гигиена requirements.txt."""
from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

from scraper.ai import client as ai_client
from scraper.settings import Settings, get_settings

SCRAPER_ROOT = Path(__file__).resolve().parents[1]
SCRAPER_PKG = SCRAPER_ROOT / "scraper"

REMOVED_GIGACHAT_FIELDS = (
    "gigachat_credentials",
    "gigachat_scope",
    "gigachat_model",
    "gigachat_base_url",
    "gigachat_fallback_base_url",
    "gigachat_timeout",
    "gigachat_verify_ssl",
)


def test_settings_has_no_gigachat_fields():
    field_names = {f.name for f in dataclasses.fields(Settings)}
    for name in REMOVED_GIGACHAT_FIELDS:
        assert name not in field_names, f"поле {name} осталось в Settings"
    get_settings.cache_clear()
    loaded = get_settings()
    for name in REMOVED_GIGACHAT_FIELDS:
        assert not hasattr(loaded, name), f"атрибут {name} остался в get_settings()"


def test_ai_client_has_no_gigachat_alias():
    assert not hasattr(ai_client, "GigaChatJSON")
    assert "GigaChatJSON" not in ai_client.__all__
    assert hasattr(ai_client, "DeepSeekJSON")


def test_no_gigachat_alias_or_fields_in_scraper_code():
    violations: list[str] = []
    for py_file in sorted(SCRAPER_PKG.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        if "GigaChatJSON" in source:
            violations.append(f"{py_file}: содержит GigaChatJSON")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in REMOVED_GIGACHAT_FIELDS:
                violations.append(f"{py_file}:{node.lineno}: обращение к .{node.attr}")
    assert not violations, "\n".join(violations)


def test_requirements_txt_hygiene():
    req_path = SCRAPER_ROOT / "requirements.txt"
    text = req_path.read_text(encoding="utf-8")
    lines = [line.strip() for line in text.splitlines()]

    in_tests_section = False
    pypdf_prod = False
    certifi_prod = False
    for line in lines:
        if not line:
            continue
        if line.startswith("#"):
            low = line.lower()
            if "тест" in low:
                in_tests_section = True
            continue
        if line.startswith("pypdf"):
            assert not in_tests_section, "pypdf должен быть в продовых зависимостях, а не в тестах"
            pypdf_prod = True
        if line.startswith("certifi"):
            assert not in_tests_section, "certifi должен быть в продовых зависимостях"
            certifi_prod = True

    assert pypdf_prod, "pypdf отсутствует в scraper/requirements.txt"
    assert certifi_prod, "certifi отсутствует в scraper/requirements.txt"
