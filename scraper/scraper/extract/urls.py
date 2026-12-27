"""Канонизация URL: защита от дублей и циклов в краулере за O(1)."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

FILE_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".zip", ".7z", ".txt", ".md",
    # Фаза 8: ноутбуки/LaTeX/DjVu из студенческих архивов МАИ.
    ".ipynb", ".tex", ".djvu",
}

#: Изображения-материалы (фото конспектов, сканы, схемы) — отдельный allowlist.
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

TRACKING_PARAMS = {
    "fbclid", "yclid", "gclid", "from", "ref", "ref_src", "_openstat",
    "mc_cid", "mc_eid", "spm", "utm", "gclsrc", "dclid",
}

_UNRESERVED = re.compile(r"%([0-9A-Fa-f]{2})")


def _decode_unreserved(text: str) -> str:
    def repl(match: re.Match) -> str:
        char = chr(int(match.group(1), 16))
        return char if re.match(r"[A-Za-z0-9\-._~]", char) else match.group(0)

    return _UNRESERVED.sub(repl, text)


def canonicalize_url(url: str, base: str | None = None, *, keep_trailing_slash: bool = False) -> str:
    """Приводит URL к единому виду.

    - только http/https; убирает fragment и трекинг-параметры (utm_*, fbclid...);
    - сортирует query, нормализует регистр схемы/хоста и слэши, снимает трейлинг '/';
    - IDN → punycode. Возвращает "" для невалидных/неподдерживаемых ссылок.
    """
    if not url:
        return ""
    url = url.strip()
    if base:
        url = urljoin(base, url)

    try:
        parts = urlsplit(url)
    except ValueError:
        return ""

    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        return ""

    host = (parts.hostname or "").lower()
    if not host:
        return ""
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return ""

    try:
        port = parts.port
    except ValueError:
        return ""

    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"

    path = _decode_unreserved(parts.path or "/")
    had_trailing_slash = path.endswith("/")
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
        if keep_trailing_slash and had_trailing_slash:
            path += "/"
    if not path.startswith("/"):
        path = "/" + path

    pairs = []
    for key, value in parse_qsl(parts.query, keep_blank_values=False):
        lower_key = key.lower()
        if lower_key.startswith("utm_") or lower_key in TRACKING_PARAMS:
            continue
        pairs.append((key, value))
    pairs.sort()
    query = urlencode(pairs, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def file_extension(url: str) -> str:
    path = urlsplit(url).path.lower()
    for ext in FILE_EXTENSIONS:
        if path.endswith(ext):
            return ext
    return ""


def any_extension(url: str) -> str:
    """Расширение любого разрешённого вложения — документа ИЛИ изображения.

    `file_extension()` намеренно остаётся «документной»: `is_file_url()` не
    должен превращать `<a href="x.jpg">` в обычный файл веб-краулера.
    """
    path = urlsplit(url).path.lower()
    for ext in tuple(FILE_EXTENSIONS) + tuple(IMAGE_EXTENSIONS):
        if path.endswith(ext):
            return ext
    return ""


def is_file_url(url: str) -> bool:
    return bool(file_extension(url))


def is_image_url(url: str) -> bool:
    """URL указывает на изображение-материал (не иконку — это отдельный фильтр)."""
    path = urlsplit(str(url or "")).path.lower()
    return any(path.endswith(ext) for ext in IMAGE_EXTENSIONS)


def filename_from_url(url: str) -> str:
    from urllib.parse import unquote

    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "file"
    return name[:280]


def same_site(url: str, allowed_domains: list[str], *, allow_local: bool = False) -> bool:
    """Жёсткое ограничение по allowed_domains (чтобы не уползти в весь интернет)."""
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    if allow_local and (host in {"localhost", "127.0.0.1", "::1"}):
        return True
    for domain in allowed_domains or []:
        domain = domain.lower().lstrip(".").strip()
        if not domain:
            continue
        if host == domain or host.endswith("." + domain):
            return True
    return False
