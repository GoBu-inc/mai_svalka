"""Жёсткий антишум для изображений GitHub и веб-страниц.

GitHub: бейджи (`shields.io`), логотипы, иконки UI, фавиконки, скриншоты
интерфейса, «аватарки» и картинки из `assets/`, `img/logo`, `icons/` — это не
учебные материалы. Учебное фото должно лежать в осмысленном пути
(`lections/lec_04/1.jpg`, `kr1/2.png`, `конспект/скан.jpg`) либо в папке, где
несколько таких фото (галерея конспекта).

Веб: элементы вёрстки, баннеры, логотипы сайтов, иконки соцсетей и мелкие
превью отбрасываются по URL/alt/размеру ещё до скачивания.
"""
from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlsplit

from .image_utils import IMAGE_EXT, image_extension
from .urls import canonicalize_url

#: Папки, содержимое которых почти всегда оформление, а не учебный материал.
ASSET_DIRS = frozenset(
    {
        "assets", "asset", "static", "media", "img", "image", "images", "img_assets",
        "icons", "icon", "logo", "logos", "brand", "branding", "badges", "badge",
        "screenshots", "screens", "screenshot", "avatars", "avatar", "emoji",
        "emojis", "fonts", "font", "css", "js", "scripts", "vendor", "third_party",
        ".github", "docs/_static", "_static", "node_modules",
    }
)

#: Папки галерей, разрешённые при учебном контексте в родителях или `by_dir >= 2`.
GALLERY_ASSET_DIRS = frozenset({"images", "img", "media"})

#: Имена/фрагменты путей-оформления (логотипы, иконки, баннеры, фото преподавателей).
NOISE_PATH_MARKERS: tuple[str, ...] = (
    "logo", "favicon", "icon", "badge", "shields", "sprite", "banner", "screenshot",
    "avatar", "emoji", "preview", "cover", "thumbnail", "placeholder", "spacer",
    "pixel", "tracking", "arrow", "button", "loader", "spinner", "background",
    "pattern", "divider", "header", "footer", "social", "share", "advert",
    "promo", "qr_", "ui_", "prepods_",
    # Русские подписи в alt/путях сайтов МАИ.
    "логотип", "иконка", "баннер", "аватар", "эмблема", "превью",
)
#: Короткие токены опасны как подстроки (`upload` содержит «ad»), поэтому — по границам.
NOISE_TOKEN_RE = re.compile(r"(?:^|[/_.\-])(?:ad|ads|adv|bg|ui|nav|menu)(?:[/_.\-]|$)")

#: Учебные маркеры пути: конспект/лекция/лаба/билет/скан доски/курсовая/отчёт.
EDU_IMAGE_MARKERS_RE = re.compile(
    r"(?:лекц|лек\b|конспект|семинар|лаб|лр\b|кр\b|контрольн|экзамен|билет|задач"
    r"|вариант|тетрад|доск|скан|фото|notes?\b|lecture|lection|lab\b|labs?\b|exam"
    r"|ticket|homework|hw\b|assignment|solution|board|whiteboard|scan|photo"
    r"|tasks?|practice|seminar|test|kr\d|lec[_\-\s]?\d"
    r"|coursework|diplom|report|otchet|диплом|отч[её]т|тема"
    r"|учебн|пособ|методич|дисциплин|семестр)",
    re.IGNORECASE,
)

#: Мусорные имена файлов (без учёта расширения).
NOISE_NAME_RE = re.compile(
    r"^(?:logo|icon|favicon|badge|banner|sprite|avatar|emoji|preview|cover|thumb"
    r"|thumbnail|placeholder|spacer|pixel|arrow|button|loader|spinner|background"
    r"|bg|pattern|divider|header|footer|social|share|ad|promo|qr|screenshot)"
    r"[\s_\-.]*(?:\d{1,3})?$",
    re.IGNORECASE,
)

#: Порог «мелкого превью» для веб-картинок (атрибуты width/height в HTML).
MIN_WEB_SIDE = 200


def _parts(path: str) -> list[str]:
    return [part for part in str(path or "").lower().replace("\\", "/").split("/") if part]


def has_edu_marker(text: str | None) -> bool:
    return bool(EDU_IMAGE_MARKERS_RE.search(str(text or "")))


def is_noise_image_path(path: str, *, allow_gallery_asset_dir: bool = False) -> bool:
    """Путь изображения — оформление/ассет, а не страница конспекта."""
    parts = _parts(path)
    if not parts:
        return True
    lower = "/".join(parts)
    name = parts[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if NOISE_NAME_RE.match(stem):
        return True
    for marker in NOISE_PATH_MARKERS:
        # Границы сегмента: `logo.png`, `icon_1.png`, `banner2.jpg` — да;
        # `discovery/1.jpg` (внутри «cover») — нет.
        if re.search(
            rf"(?:^|[/_.\-\s]){re.escape(marker)}(?:[/_.\-\s]|\d|$)", lower
        ):
            return True
    if NOISE_TOKEN_RE.search(lower):
        return True
    dirs = parts[:-1]
    if any(part in ASSET_DIRS for part in dirs):
        # `lections/lec_04/img/1.jpg`, `coursework/images/1.jpg` — учебный контекст.
        edu_context = has_edu_marker("/".join(dirs))
        if not edu_context:
            has_non_gallery = any(
                part in ASSET_DIRS and part not in GALLERY_ASSET_DIRS for part in dirs
            )
            if has_non_gallery or not allow_gallery_asset_dir:
                return True
    return False


def is_educational_image_path(path: str) -> bool:
    """Изображение похоже на учебный материал (конспект/билет/схема/доска)."""
    if not image_extension(path):
        return False
    if is_noise_image_path(path):
        return False
    return has_edu_marker(path)


def filter_github_images(
    paths: Iterable[str],
    *,
    min_group: int = 2,
) -> list[str]:
    """Оставляет учебные изображения: по маркеру пути или по соседям в папке.

    Одиночная картинка без учебного маркера (`1.png` в корне репозитория) — это
    почти всегда оформление; галерея из 2+ фото в одной папке (в т.ч. `images/`,
    `img/`, `media/` без явного шума) принимается.
    """
    candidates: list[str] = []
    by_dir: dict[str, int] = {}
    for path in paths:
        clean = str(path or "").replace("\\", "/").strip()
        if not image_extension(clean) or is_noise_image_path(clean, allow_gallery_asset_dir=True):
            continue
        directory = clean.rsplit("/", 1)[0] if "/" in clean else "."
        by_dir[directory] = by_dir.get(directory, 0) + 1
        candidates.append(clean)
    threshold = max(2, int(min_group))
    accepted: list[str] = []
    for path in candidates:
        directory = path.rsplit("/", 1)[0] if "/" in path else "."
        if by_dir.get(directory, 0) >= threshold or is_educational_image_path(path):
            accepted.append(path)
    return accepted


def _srcset_url(value: str) -> str:
    """Из `srcset` берёт самый крупный вариант (последний с наибольшим w/x)."""
    best = ""
    best_width = -1
    for part in str(value or "").split(","):
        chunk = part.strip()
        if not chunk:
            continue
        pieces = chunk.split()
        url = pieces[0] if pieces else ""
        width = 0
        for piece in pieces[1:]:
            if piece.endswith("w") and piece[:-1].isdigit():
                width = int(piece[:-1])
            elif piece.endswith("x"):
                try:
                    width = int(float(piece[:-1] or 0) * 1000)
                except ValueError:
                    width = 0
        if width > best_width:
            best, best_width = url, width
    return best


def is_web_noise_image(
    url: str,
    *,
    width: int | None = None,
    height: int | None = None,
    alt: str = "",
) -> bool:
    """Веб-картинка — логотип/баннер/иконка/мелкое превью (не учебный материал)."""
    ext = image_extension(url)
    if ext not in IMAGE_EXT:
        return True
    if width and width < MIN_WEB_SIDE:
        return True
    if height and height < MIN_WEB_SIDE:
        return True
    path = urlsplit(url).path
    haystack = f"{path} {alt}".lower()
    return is_noise_image_path(haystack)


def _int_attr(value: str | None) -> int | None:
    try:
        return int(str(value).strip()) if value and str(value).strip().isdigit() else None
    except (TypeError, ValueError):
        return None


def collect_image_links(soup, base_url: str, *, limit: int = 60) -> list[str]:
    """URL учебных изображений страницы в порядке DOM (без иконок/баннеров)."""
    if soup is None:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def add(raw: str, *, width: int | None = None, height: int | None = None, alt: str = "") -> None:
        if not raw or len(found) >= limit:
            return
        candidate = str(raw).strip()
        if not candidate or candidate.lower().startswith(("data:", "mailto:", "javascript:")):
            return
        url = canonicalize_url(candidate, base_url)
        if not url or url in seen:
            return
        if is_web_noise_image(url, width=width, height=height, alt=alt):
            return
        seen.add(url)
        found.append(url)

    for node in soup.find_all(["img", "a"]):
        if len(found) >= limit:
            break
        if node.name == "img":
            raw = node.get("src") or node.get("data-src") or node.get("data-original")
            srcset = node.get("srcset") or node.get("data-srcset")
            if srcset:
                raw = _srcset_url(str(srcset)) or raw
            add(
                str(raw or ""),
                width=_int_attr(node.get("width")),
                height=_int_attr(node.get("height")),
                alt=str(node.get("alt") or ""),
            )
            continue
        href = str(node.get("href") or "")
        if image_extension(href):
            add(href, alt=node.get_text(" ", strip=True)[:200])
    return found


__all__ = [
    "ASSET_DIRS",
    "EDU_IMAGE_MARKERS_RE",
    "GALLERY_ASSET_DIRS",
    "MIN_WEB_SIDE",
    "NOISE_NAME_RE",
    "NOISE_PATH_MARKERS",
    "collect_image_links",
    "filter_github_images",
    "has_edu_marker",
    "is_educational_image_path",
    "is_noise_image_path",
    "is_web_noise_image",
]

