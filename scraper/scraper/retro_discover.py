"""Фасад обратной совместимости для пакета `scraper.retro_discover_pkg`."""
from __future__ import annotations

from .logging_setup import get_logger
from .retro_discover_pkg.db_scanner import DatabaseLinkScanner, scan_database
from .retro_discover_pkg.extract import (
    MAX_URL_LENGTH,
    URL_RE,
    UrlExtractor,
    _accept_finding,
    collect_links,
    extract_urls_from_text,
)
from .retro_discover_pkg.readme_scanner import (
    ETAG_CACHE_FILE,
    KIND_PRIORITY,
    GithubReadmeScanner,
    _etag_path,
    _load_etags,
    _save_etags,
    _scan_root_md,
    _seed_repos,
    run_retro_discover,
    scan_github_readmes,
)

logger = get_logger("retro_discover")

__all__ = [
    "DatabaseLinkScanner",
    "ETAG_CACHE_FILE",
    "GithubReadmeScanner",
    "KIND_PRIORITY",
    "MAX_URL_LENGTH",
    "URL_RE",
    "UrlExtractor",
    "_accept_finding",
    "_etag_path",
    "_load_etags",
    "_save_etags",
    "_scan_root_md",
    "_seed_repos",
    "collect_links",
    "extract_urls_from_text",
    "logger",
    "run_retro_discover",
    "scan_database",
    "scan_github_readmes",
]
