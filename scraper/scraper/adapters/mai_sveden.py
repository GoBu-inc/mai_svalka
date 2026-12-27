"""Фасад обратной совместимости для пакета `scraper.adapters.sveden`."""
from __future__ import annotations

from ..logging_setup import get_logger
from .sveden.employees_programs import (
    _PROGRAM_LINK_KINDS,
    EMPLOYEES_URL,
    PROGRAMS_URL,
    SvedenEmployeesParser,
    SvedenProgramsParser,
    _absolute_link,
    _clean_program_name,
    _subjects_from_cell,
    normalize_person_name,
    parse_employees_table,
    parse_programs_table,
    sync_sveden_employees,
    sync_sveden_programs,
)
from .sveden.staff import (
    _DEPARTMENT_H1_RE,
    _GUID_RE,
    _STAFF_CODE_RE,
    SITEMAP_URL,
    MaiStaffSyncer,
    SvedenStats,
    _client,
    _department_code,
    _department_page_url,
    _get,
    _pause,
    _staff_pages,
    parse_department_name,
    parse_staff_rows,
    sync_mai_staff,
)

logger = get_logger("mai_sveden")

__all__ = [
    "EMPLOYEES_URL",
    "MaiStaffSyncer",
    "PROGRAMS_URL",
    "SITEMAP_URL",
    "SvedenEmployeesParser",
    "SvedenProgramsParser",
    "SvedenStats",
    "logger",
    "normalize_person_name",
    "parse_department_name",
    "parse_employees_table",
    "parse_programs_table",
    "parse_staff_rows",
    "sync_mai_staff",
    "sync_sveden_employees",
    "sync_sveden_programs",
]
