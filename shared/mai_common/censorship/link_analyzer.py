"""Анализ ссылок, защита от гомоглифных доменов и open-redirect."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlsplit

from . import HARD_CATEGORY, Match, SPAM_LINKS_CATEGORY
from .normalizer import _INVISIBLE_RE, _link_view, _low_view, _prepare

_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>'\"()\[\]]{1,500}", re.IGNORECASE)
_BARE_LINK_RE = re.compile(
    r"(?<![\w.\-/])(?:t\.me|telegram\.me|bit\.ly|tinyurl\.com|goo\.gl|is\.gd|cutt\.ly"
    r"|clck\.ru|vk\.cc|adf\.ly|u\.to|shorte\.st|rb\.gy|lc\.chat|t\.co|ow\.ly|tiny\.cc"
    r"|v\.gd|qps\.ru)/[^\s<>'\"()\[\]]{0,300}",
    re.IGNORECASE,
)
#: Ключи реферальных ссылок (`utm_*` — обычная аналитика, НЕ спам: P1-21).
_REFERRAL_KEYS = frozenset(
    {
        "ref", "ref_id", "ref_code", "referral", "referrer", "invite", "invite_code",
        "aff", "aff_id", "partner", "promo", "promocode",
    }
)
#: Git-ветки/теги в `?ref=` (GitHub/GitLab) — не рефералка.
_GIT_REF_RE = re.compile(
    r"(?:main|master|head|dev|develop|trunk|v\d[\w.-]*|\d+(?:\.\d+)+[\w.-]*)", re.IGNORECASE
)
#: Ключи редиректа для поиска open-redirect на белых доменах.
_REDIRECT_KEYS = frozenset(
    {
        "to", "url", "redirect", "redirect_uri", "redirect_url", "next", "target", "dest",
        "destination", "goto", "out", "away", "link", "return", "return_url", "returnurl",
        "continue",
    }
)
_HOSTLIKE_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[/:?#]|$)", re.IGNORECASE)
#: Домен без схемы (`site.ru/x?ref=42`): ловим, чтобы проверить хост/рефералку.
_BARE_DOMAIN_RE = re.compile(
    r"(?<![a-z0-9@./-])(?:[a-z0-9][a-z0-9-]{0,62}\.)+"
    r"(?:ru|com|net|org|io|me|cc|ly|gd|gl|to|su|xyz|info|site|online|app|dev|tv|co|biz|pro|shop)"
    r"(?:/[^\s<>'\"()\[\]]*)?",
    re.IGNORECASE,
)

_SHORTENER_HOSTS = frozenset(
    {
        "bit.ly", "tinyurl.com", "goo.gl", "is.gd", "cutt.ly", "clck.ru", "vk.cc",
        "adf.ly", "u.to", "shorte.st", "rb.gy", "lc.chat", "t.co", "ow.ly",
        "tiny.cc", "v.gd", "qps.ru", "b.link",
    }
)
_TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
_HARD_HOSTS: dict[str, tuple[str, ...]] = {
    "nsfw": (
        "pornhub.com", "xvideos.com", "xnxx.com", "brazzers.com", "onlyfans.com",
        "xhamster.com", "redtube.com", "porn.com",
    ),
    "gambling_spam": (
        "1xbet.com", "1win.com", "vavada.com", "joycasino.com", "mostbet.com",
        "betwinner.com", "melbet.com", "parimatch.com", "fonbet.com", "pokerdom.com",
        "pin-up.com", "pinup.com",
    ),
    "drugs": ("hydra.ru", "mega-darknet.com", "darknet-market.com"),
}

#: Безопасные учебные/справочные домены (точные хосты + `www.`/`m.`).
SAFE_LINK_DOMAINS: tuple[str, ...] = (
    "mai.ru", "mai904.ru", "github.com", "gist.github.com", "docs.github.com",
    "raw.githubusercontent.com", "gitlab.com", "habr.com", "stepik.org",
    "disk.yandex.ru", "yadi.sk", "drive.google.com", "docs.google.com",
    "colab.research.google.com", "wikipedia.org", "ru.wikipedia.org",
    "en.wikipedia.org", "wikimedia.org", "stackoverflow.com", "stackexchange.com",
    "python.org", "docs.python.org", "cyberforum.ru", "refactoring.guru",
    "cppreference.com", "en.cppreference.com", "ru.cppreference.com",
    "developer.mozilla.org", "learn.microsoft.com", "arxiv.org", "elibrary.ru",
    "cyberleninka.ru", "openedu.ru", "intuit.ru", "overleaf.com", "geogebra.org",
    "desmos.com", "wolframalpha.com", "mathprofi.ru", "kaggle.com",
    "huggingface.co", "pytorch.org", "numpy.org", "scipy.org",
    "pandas.pydata.org", "scikit-learn.org", "opencv.org", "docs.opencv.org",
    "rust-lang.org", "doc.rust-lang.org", "go.dev", "pkg.go.dev", "pypi.org",
    "npmjs.com", "leetcode.com", "codeforces.com", "youtube.com", "youtu.be",
    "rutube.ru",
)
#: Реальные поддомены МАИ (`phishing.mai.ru` и прочие — НЕ доверенные).
SAFE_MAI_SUBDOMAINS: frozenset[str] = frozenset(
    {
        "www", "institutes", "files", "lms", "public", "priem", "strela", "my",
        "library", "ucheb", "dev", "cdn",
    }
)
#: Домены, где доверяем ровно одному доп. уровню (языки/сайты сети).
_SAFE_ONE_LABEL_DOMAINS: frozenset[str] = frozenset(
    {"wikipedia.org", "wikimedia.org", "cppreference.com", "stackexchange.com"}
)
_SAFE_HOSTS: frozenset[str] = frozenset(SAFE_LINK_DOMAINS)
_HOST_CHARS_RE = re.compile(r"[a-z0-9.-]+")
_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")


def _host_of(url: str) -> str:
    value = str(url or "").strip().lower()
    scheme_pos = value.find("://")
    if scheme_pos != -1 and not any(sep in value[:scheme_pos] for sep in ("/", "?", "#")):
        value = value[scheme_pos + 3 :]
    value = value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    value = value.split("@")[-1].split(":")[0]
    return value.strip(".")


def _netloc_of(url: str) -> str:
    value = str(url or "").strip()
    value = value.split("://", 1)[1] if "://" in value else value
    return re.split(r"[/?#\\]", value, maxsplit=1)[0]


def _hard_host_category(host: str) -> str | None:
    for category, domains in _HARD_HOSTS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return category
    return None


@dataclass(frozen=True)
class _Link:
    url: str  # ссылка в латинизированном виде (схема/хост без гомоглифов)
    raw_host: str  # хост как написан (NFKC, без невидимых символов)
    host: str  # нормализованный хост (гомоглифы → латиница)
    kind: str
    start: int  # координаты в исходном тексте
    end: int
    fragment: str
    hard_category: str | None = None


def _split_url(url: str):
    try:
        return urlsplit(url if "://" in url else "http://" + url)
    except ValueError:
        return None


def _is_referral(url: str, *, safe_host: bool) -> bool:
    parts = _split_url(url)
    if parts is None:
        return False
    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return False
    for key, value in pairs:
        key = key.strip().lower()
        if key not in _REFERRAL_KEYS:
            continue
        if key == "ref" and (safe_host or _GIT_REF_RE.fullmatch(value.strip())):
            continue
        return True
    return False


def _open_redirect_target(url: str) -> str | None:
    """Хост внешнего редиректа в query (`?to=https://evil.com`) или `None`."""
    parts = _split_url(url)
    if parts is None:
        return None
    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    for key, value in pairs:
        if key.strip().lower() not in _REDIRECT_KEYS:
            continue
        target = unquote(value).strip().lower().replace("\\", "/")
        target = _INVISIBLE_RE.sub("", target)
        if target.startswith(("javascript:", "data:", "vbscript:")):
            return target.split(":", 1)[0]
        if "://" in target[:16] or target.startswith("//"):
            host = _host_of(target.lstrip("/") if target.startswith("//") else target)
        elif _HOSTLIKE_RE.match(target):
            host = _host_of(target)
        else:
            continue
        if not host or not is_safe_link_host(host):
            return host or "?"
    return None


def is_safe_link_host(host: str) -> bool:
    """Хост в белом списке учебных/справочных доменов.

    Не-ASCII/punycode-хосты (гомоглифы `mаi.ru`) — всегда `False`; из
    поддоменов `mai.ru` доверяем только `SAFE_MAI_SUBDOMAINS`.
    """
    value = str(host or "").strip().strip(".").lower()
    if not value or not value.isascii() or not _HOST_CHARS_RE.fullmatch(value):
        return False
    if value.startswith("xn--") or ".xn--" in value:
        return False
    if value in _SAFE_HOSTS:
        return True
    if value.endswith(".mai.ru"):
        return value[: -len(".mai.ru")] in SAFE_MAI_SUBDOMAINS
    for prefix in ("www.", "m."):
        if value.startswith(prefix) and value[len(prefix) :] in _SAFE_HOSTS:
            return True
    for domain in _SAFE_ONE_LABEL_DOMAINS:
        if value.endswith("." + domain):
            labels = value[: -len(domain) - 1].split(".")
            if len(labels) == 1 and _LABEL_RE.fullmatch(labels[0]):
                return True
            if (
                domain in ("wikipedia.org", "wikimedia.org")
                and len(labels) == 2
                and labels[1] == "m"
                and _LABEL_RE.fullmatch(labels[0])
            ):
                return True
    return False


def _classify_link(url: str, raw_host: str, host: str) -> tuple[str, str | None]:
    hard = _hard_host_category(host)
    if hard:
        return "hard", hard
    if host in _SHORTENER_HOSTS:
        return "shortener", None
    if "@" in _netloc_of(url):
        return "userinfo", None
    if raw_host != host and not raw_host.isascii() and host.isascii():
        return "homoglyph", None
    if host in _TELEGRAM_HOSTS or host.endswith(".t.me"):
        parts = _split_url(url)
        path = (parts.path if parts else "").lower()
        query = (parts.query if parts else "").lower()
        if (
            path.startswith(("/+", "/joinchat", "/addlist"))
            or re.search(r"(?:^|&)start(?:group|app)?=", query)
        ):
            return "invite", None
        return "telegram", None
    safe = is_safe_link_host(host)
    if _is_referral(url, safe_host=safe):
        return "referral", None
    if safe:
        if _open_redirect_target(url) is not None:
            return "open_redirect", None
        return "safe", None
    if "/invite" in url.lower():
        return "referral", None
    return "unknown", None


def _iter_links(raw: str) -> list[_Link]:
    base, idx = _prepare(raw)
    if not base:
        return []
    latin = _link_view(base)
    lower = _low_view(base)
    links: list[_Link] = []
    seen: set[tuple[int, int]] = set()
    # CORE-105: `_BARE_DOMAIN_RE` запускается по `latin = _link_view(base)` вместо `lower`,
    # чтобы голые гомоглифные домены (`pоrnhub.com/video`, `1хbet.com`, `mаi.ru/...`)
    # определялись с сохранением оригинального `raw_host = _host_of(lower[start:end])`.
    for pattern, view in ((_URL_RE, latin), (_BARE_LINK_RE, latin), (_BARE_DOMAIN_RE, latin)):
        for found in pattern.finditer(view):
            start, end = found.start(), found.end()
            if end <= start or (start, end) in seen:
                continue
            seen.add((start, end))
            url = latin[start:end]
            host = _host_of(url)
            if not host:
                continue
            raw_host = _host_of(lower[start:end])
            kind, hard = _classify_link(url, raw_host, host)
            raw_start, raw_end = idx[start], idx[end - 1] + 1
            links.append(
                _Link(
                    url=url,
                    raw_host=raw_host,
                    host=host,
                    kind=kind,
                    start=raw_start,
                    end=raw_end,
                    fragment=raw[raw_start:raw_end],
                    hard_category=hard,
                )
            )
    return links


#: Вид ссылки → правило `check_text` (`ACTION_PENDING`). `telegram` (каналы),
#: `safe` и `unknown` базовая цензура не блокирует (решают форум/отзывы).
_PENDING_LINK_RULES = {
    "shortener": None,
    "referral": None,
    "invite": None,
    "userinfo": "url_userinfo",
    "homoglyph": "homoglyph_host",
    "open_redirect": "open_redirect",
}


def _scan_links(raw: str) -> list[Match]:
    matches: list[Match] = []
    for link in _iter_links(raw):
        if link.kind == "hard":
            matches.append(
                Match(
                    category=HARD_CATEGORY,
                    subcategory=link.hard_category or "nsfw",
                    rule=f"link_hard:{link.host}",
                    fragment=link.fragment,
                    start=link.start,
                    end=link.end,
                )
            )
        elif link.kind in _PENDING_LINK_RULES:
            rule = _PENDING_LINK_RULES[link.kind] or f"link:{link.host or 'url'}"
            matches.append(
                Match(
                    category=SPAM_LINKS_CATEGORY,
                    subcategory="suspicious_link",
                    rule=rule,
                    fragment=link.fragment,
                    start=link.start,
                    end=link.end,
                )
            )
    return matches


def classify_links(text: object) -> dict[str, list[str]]:
    """Разбор ссылок текста для политики форума и отзывов (Пакет F1, W0-02a).

    Возвращает списки хостов:
    * `safe` — белый список без open-redirect;
    * `shorteners`, `referral` (рефералки и инвайты), `hard` (18+/казино/нарко)
      и их объединение `blocked`;
    * `telegram` (каналы `t.me/...`), `phishing` (`userinfo@host`,
      open-redirect, гомоглифные домены) и их объединение `suspicious`;
    * `unknown` — прочие внешние домены.
    """
    raw = str(text or "")
    result: dict[str, list[str]] = {
        key: []
        for key in (
            "safe", "shorteners", "referral", "hard", "unknown", "telegram", "phishing",
            "suspicious", "blocked",
        )
    }
    if not raw.strip():
        return result
    buckets = {
        "hard": ("hard", "blocked"),
        "shortener": ("shorteners", "blocked"),
        "referral": ("referral", "blocked"),
        "invite": ("referral", "blocked"),
        "telegram": ("telegram", "suspicious"),
        "userinfo": ("phishing", "suspicious"),
        "homoglyph": ("phishing", "suspicious"),
        "open_redirect": ("phishing", "suspicious"),
        "safe": ("safe",),
        "unknown": ("unknown",),
    }
    for link in _iter_links(raw):
        host = link.raw_host if link.kind == "homoglyph" else link.host
        for key in buckets.get(link.kind, ("unknown",)):
            if host not in result[key]:
                result[key].append(host)
    return result
