"""Объединённый CA-бандл: `certifi`/системный store + сертификаты Минцифры РФ (W1-01a).

Единый модуль для `backend` и `scraper`: собирает и кеширует PEM-бандл
(`certifi.where()` либо системный CA-файл + официальные `Russian Trusted Root CA` /
`Russian Trusted Sub CA`) и прописывает `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`.

Чистый stdlib + опциональный `try: import certifi` с stdlib-фолбэком.
"""
from __future__ import annotations

import os
import ssl
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

try:
    import certifi as _certifi  # type: ignore[import-not-found]
except ImportError:
    _certifi = None

SYSTEM_CERT_DIR = Path("/usr/local/share/ca-certificates")
RUSSIAN_CERT_NAMES: tuple[str, ...] = (
    "russian_trusted_root_ca.pem",
    "russian_trusted_sub_ca.pem",
)
SYSTEM_CERT_NAMES: tuple[str, ...] = (
    "russian_trusted_root_ca.crt",
    "russian_trusted_sub_ca.crt",
)
DEFAULT_ENV_VARS: tuple[str, ...] = (
    "SCRAPER_RUSSIAN_CA_BUNDLE",
    "RUSSIAN_CA_BUNDLE",
)
DEFAULT_TRUSTED_MAI_TLS_DOMAINS: tuple[str, ...] = (
    "mai.ru",
    "institutes.mai.ru",
    "files.mai.ru",
    "strela.mai.ru",
    "mai904.ru",
)
TLS_POLICIES: frozenset[str] = frozenset(
    {"strict", "legacy_seclevel1", "insecure_trusted"}
)

_BEGIN = "-----BEGIN CERTIFICATE-----"
_END = "-----END CERTIFICATE-----"

_LOCK = threading.Lock()
_BUNDLE_CACHE: dict[tuple[tuple[str, ...], tuple[Path, ...]], tuple[str, tuple[tuple[str, float], ...]]] = {}
_CONTEXT_CACHE: dict[tuple[str, str], ssl.SSLContext] = {}


def _extract_host(host_or_url: str) -> str:
    raw = str(host_or_url or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        try:
            raw = (urlsplit(raw).hostname or "").strip().lower()
        except ValueError:
            return ""
    else:
        raw = raw.split("/", 1)[0].split(":", 1)[0].strip().lower()
    if any(ord(ch) > 127 for ch in raw):
        try:
            raw = raw.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return ""
    return raw.rstrip(".")


def is_trusted_mai_tls_domain(
    host_or_url: str,
    trusted_domains: Iterable[str] | None = None,
) -> bool:
    """True, если хост/URL входит в список доверенных доменов МАИ (поддержка `*.mai.ru`/`.mai.ru`)."""
    host = _extract_host(host_or_url)
    if not host:
        return False
    domains = tuple(trusted_domains) if trusted_domains is not None else DEFAULT_TRUSTED_MAI_TLS_DOMAINS
    for item in domains:
        pat = str(item or "").strip().lower().rstrip(".")
        if not pat:
            continue
        if pat.startswith("*."):
            base = pat[2:]
            if base and (host == base or host.endswith("." + base)):
                return True
        elif pat.startswith("."):
            base = pat[1:]
            if base and (host == base or host.endswith("." + base)):
                return True
        else:
            if host == pat or host.endswith("." + pat):
                return True
    return False


def _base_ca_file() -> str:
    """Путь к базовому CA-бандлу (`certifi` либо системный store из `ssl`)."""
    if _certifi is not None:
        return str(_certifi.where())
    paths = ssl.get_default_verify_paths()
    if paths.cafile and Path(paths.cafile).is_file():
        return str(paths.cafile)
    for candidate in (
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/cert.pem",
    ):
        if Path(candidate).is_file():
            return candidate
    return ""


def default_cert_dirs() -> tuple[Path, ...]:
    """Стандартные каталоги сертификатов Минцифры (контейнер, cwd и корень репо)."""
    dirs: list[Path] = []
    candidates: list[Path] = [Path("/app/certs"), Path.cwd() / "certs"]
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidates.append(parent / "deploy" / "certs")
        candidates.append(parent / "backend" / "certs")
        candidates.append(parent / "scraper" / "certs")
    for directory in candidates:
        if directory not in dirs:
            dirs.append(directory)
    return tuple(dirs)


def _resolve_cert_dirs(cert_dirs: tuple[Path, ...] | None) -> tuple[Path, ...]:
    return cert_dirs if cert_dirs is not None else default_cert_dirs()


def _resolve_env_vars(env_vars: tuple[str, ...] | None) -> tuple[str, ...]:
    return env_vars if env_vars is not None else DEFAULT_ENV_VARS


def russian_ca_files(
    *,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
) -> list[Path]:
    """Файлы с сертификатами Минцифры (env-override → cert_dirs → системный store)."""
    for var in _resolve_env_vars(env_vars):
        override = (os.getenv(var) or "").strip()
        if override:
            path = Path(override)
            return [path] if path.is_file() else []

    candidates: list[Path] = []
    for directory in _resolve_cert_dirs(cert_dirs):
        for name in RUSSIAN_CERT_NAMES:
            path = directory / name
            if path.is_file() and path not in candidates:
                candidates.append(path)
    for name in SYSTEM_CERT_NAMES:
        path = SYSTEM_CERT_DIR / name
        if path.is_file() and path not in candidates:
            candidates.append(path)
    return candidates


def _pem_blocks(text: str) -> list[str]:
    """Только корректно закрытые PEM-блоки (`BEGIN`…`END CERTIFICATE`)."""
    blocks: list[str] = []
    cursor = 0
    while True:
        start = text.find(_BEGIN, cursor)
        if start < 0:
            break
        end = text.find(_END, start)
        if end < 0:
            break
        end += len(_END)
        block = text[start:end].strip()
        if "\n" in block and len(block) > len(_BEGIN) + len(_END):
            blocks.append(block)
        cursor = end
    return blocks


def russian_ca_pem(
    *,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
) -> str:
    """Склеенные PEM-блоки сертификатов Минцифры (пусто, если файлов нет)."""
    blocks: list[str] = []
    for path in russian_ca_files(env_vars=env_vars, cert_dirs=cert_dirs):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for block in _pem_blocks(text):
            if block not in blocks:
                blocks.append(block)
    return "\n".join(blocks) + ("\n" if blocks else "")


def _stamp(
    base_file: str,
    *,
    env_vars: tuple[str, ...],
    cert_dirs: tuple[Path, ...],
) -> tuple[tuple[str, float], ...]:
    paths: list[Path] = []
    if base_file:
        paths.append(Path(base_file))
    paths.extend(russian_ca_files(env_vars=env_vars, cert_dirs=cert_dirs))
    items: list[tuple[str, float]] = []
    for path in paths:
        try:
            items.append((str(path), path.stat().st_mtime))
        except OSError:
            continue
    return tuple(items)


def combined_ca_bundle(
    *,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
    bundle_prefix: str = "mai_svalka_ca_bundle",
) -> str:
    """Путь к объединённому PEM (certifi/системный store + Минцифры)."""
    resolved_env = _resolve_env_vars(env_vars)
    resolved_dirs = _resolve_cert_dirs(cert_dirs)
    base_file = _base_ca_file()
    russian = russian_ca_pem(env_vars=resolved_env, cert_dirs=resolved_dirs)
    if not russian:
        return base_file

    cache_key = (resolved_env, resolved_dirs)
    stamp = _stamp(base_file, env_vars=resolved_env, cert_dirs=resolved_dirs)
    with _LOCK:
        cached = _BUNDLE_CACHE.get(cache_key)
        if cached and cached[1] == stamp and Path(cached[0]).is_file():
            return cached[0]

    base = ""
    if base_file:
        try:
            base = Path(base_file).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            base = ""
    payload = (base.rstrip() + "\n" + russian) if base else russian

    target = Path(tempfile.gettempdir()) / f"{bundle_prefix}_{os.getpid()}.pem"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f"{bundle_prefix}_{os.getpid()}_",
            suffix=".tmp",
            dir=str(target.parent),
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(payload)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        tmp_path = None
        bundle_path = str(target)
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return base_file

    with _LOCK:
        _BUNDLE_CACHE[cache_key] = (bundle_path, stamp)
    return bundle_path


def ssl_context(
    *,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
    bundle_prefix: str = "mai_svalka_ca_bundle",
    tls_policy: str = "strict",
) -> ssl.SSLContext:
    """`SSLContext` с объединённым бандлом (certifi/системный + Минцифры), кешируется."""
    policy = str(tls_policy or "strict").strip().lower()
    if policy not in {"strict", "legacy_seclevel1"}:
        policy = "strict"
    bundle = combined_ca_bundle(
        env_vars=env_vars,
        cert_dirs=cert_dirs,
        bundle_prefix=bundle_prefix,
    )
    cache_key = (bundle, policy)
    with _LOCK:
        cached = _CONTEXT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        ctx = ssl.create_default_context(cafile=bundle or None)
        if policy == "legacy_seclevel1":
            ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
            try:
                ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
            except ssl.SSLError:
                pass
        _CONTEXT_CACHE[cache_key] = ctx
        return ctx


def verify_value(
    verify: bool | None,
    *,
    settings_verify: bool = True,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
    bundle_prefix: str = "mai_svalka_ca_bundle",
    tls_policy: str = "strict",
) -> bool | ssl.SSLContext:
    """Значение для `httpx(verify=...)`: `False` — только при явном отключении."""
    policy = str(tls_policy or "strict").strip().lower()
    if policy == "insecure_trusted":
        return False
    enabled = settings_verify if verify is None else bool(verify)
    if not enabled:
        return False
    return ssl_context(
        env_vars=env_vars,
        cert_dirs=cert_dirs,
        bundle_prefix=bundle_prefix,
        tls_policy=policy,
    )


def configure_ca_env(
    *,
    env_vars: tuple[str, ...] | None = None,
    cert_dirs: tuple[Path, ...] | None = None,
    bundle_prefix: str = "mai_svalka_ca_bundle",
) -> str:
    """Прописать объединённый бандл в `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`."""
    bundle = combined_ca_bundle(
        env_vars=env_vars,
        cert_dirs=cert_dirs,
        bundle_prefix=bundle_prefix,
    )
    if bundle:
        os.environ["SSL_CERT_FILE"] = bundle
        os.environ["REQUESTS_CA_BUNDLE"] = bundle
    return bundle


__all__ = [
    "DEFAULT_ENV_VARS",
    "DEFAULT_TRUSTED_MAI_TLS_DOMAINS",
    "RUSSIAN_CERT_NAMES",
    "SYSTEM_CERT_DIR",
    "SYSTEM_CERT_NAMES",
    "TLS_POLICIES",
    "combined_ca_bundle",
    "configure_ca_env",
    "default_cert_dirs",
    "is_trusted_mai_tls_domain",
    "russian_ca_files",
    "russian_ca_pem",
    "ssl_context",
    "verify_value",
]
