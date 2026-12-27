"""Пакет синхронизации открытых справочников МАИ (`staff`, `sveden/employees`, `obrazovanie_5`)."""
from __future__ import annotations

from .employees_programs import (
    EMPLOYEES_URL,
    PROGRAMS_URL,
    SvedenEmployeesParser,
    SvedenProgramsParser,
    normalize_person_name,
    parse_employees_table,
    parse_programs_table,
    sync_sveden_employees,
    sync_sveden_programs,
)
from .staff import (
    SITEMAP_URL,
    MaiStaffSyncer,
    SvedenStats,
    parse_department_name,
    parse_staff_rows,
    sync_mai_staff,
)

__all__ = [
    "EMPLOYEES_URL",
    "MaiStaffSyncer",
    "PROGRAMS_URL",
    "SITEMAP_URL",
    "SvedenEmployeesParser",
    "SvedenProgramsParser",
    "SvedenStats",
    "normalize_person_name",
    "parse_department_name",
    "parse_employees_table",
    "parse_programs_table",
    "parse_staff_rows",
    "sync_mai_staff",
    "sync_sveden_employees",
    "sync_sveden_programs",
]
