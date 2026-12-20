"""Общий stdlib-пакет mai_common для сервисов mai_svalka.

Пакет намеренно не выполняет eager-импорты подмодулей и содержит
исключительно чистый Python stdlib (за исключением опционального
`import certifi` с stdlib-фолбэком в `mai_common.tls_ca`).
"""
from __future__ import annotations

__all__: list[str] = []
