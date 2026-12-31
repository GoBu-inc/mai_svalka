"""Тонкая обёртка над единым stdlib-ядром `mai_common.tls_ca` (scraper, W1-01a)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

from mai_common.tls_ca import (  # noqa: E402, F401
    DEFAULT_TRUSTED_MAI_TLS_DOMAINS,
    RUSSIAN_CERT_NAMES,
    SYSTEM_CERT_DIR,
    SYSTEM_CERT_NAMES,
    TLS_POLICIES,
    combined_ca_bundle,
    configure_ca_env,
    is_trusted_mai_tls_domain,
    russian_ca_files,
    russian_ca_pem,
    ssl_context,
    verify_value,
)

CERT_DIR = Path(__file__).resolve().parent.parent / "certs"
REPO_CERT_DIR = Path(__file__).resolve().parents[2] / "deploy" / "certs"
ENV_OVERRIDE = "SCRAPER_RUSSIAN_CA_BUNDLE"
ENV_VARS: tuple[str, ...] = (ENV_OVERRIDE, "RUSSIAN_CA_BUNDLE")

__all__ = [
    "CERT_DIR",
    "DEFAULT_TRUSTED_MAI_TLS_DOMAINS",
    "ENV_OVERRIDE",
    "ENV_VARS",
    "REPO_CERT_DIR",
    "RUSSIAN_CERT_NAMES",
    "SYSTEM_CERT_DIR",
    "SYSTEM_CERT_NAMES",
    "TLS_POLICIES",
    "combined_ca_bundle",
    "configure_ca_env",
    "is_trusted_mai_tls_domain",
    "russian_ca_files",
    "russian_ca_pem",
    "ssl_context",
    "verify_value",
]
