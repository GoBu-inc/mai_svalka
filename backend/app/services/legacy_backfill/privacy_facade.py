"""Внутренний helper импорта `is_anonymous_material` (без циклических импортов)."""
from __future__ import annotations

from ..privacy import is_anonymous_material as is_anonymous_material_compat

__all__ = ["is_anonymous_material_compat"]
