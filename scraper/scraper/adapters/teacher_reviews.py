"""Конфигурируемый адаптер сайтов с отзывами о преподавателях.

Правила задаются в `config_json` источника, поэтому подключение нового сайта
отзывов не требует правки кода. Поддерживаются два режима извлечения:

* `review_mode: containers` (по умолчанию) — каждый отзыв в своём контейнере
  (`selectors.review_container`), поля читаются CSS-селекторами;
* `review_mode: meta_blocks` — для legacy-вёрстки без классов (mai-sten.online):
  блок начинается с `<small>`, внутри которого есть `<b>Автор:</b>` /
  `<b>Источник:</b>` / `<b>Опубликовано:</b>`, а текст отзыва идёт следующими
  sibling-узлами до начала следующего блока.

Двухуровневый обход «список → карточка»: `detail_link_regex` ограничивает, какие
дочерние ссылки обходятся (стартовые URL из `list_urls` проходят всегда); ФИО для
отзывов берётся из anchor-текста ссылки на карточку (там привычный порядок
«Фамилия Имя Отчество»), а если карточка пришла не из списка — из
`page_teacher_selector`.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bs4 import Comment

from ..extract.dates import parse_date
from ..extract.urls import canonicalize_url
from ..logging_setup import get_logger
from .base import ReviewItem
from .selectors import safe_attr, safe_select, safe_text
from .universal import UniversalWebAdapter

logger = get_logger("adapter.reviews")

MAX_REVIEWS_PER_PAGE = 100
MIN_TEXT_CHARS = 15
MAX_FIO_CHARS = 80
DEFAULT_META_LABELS = ("Автор", "Источник", "Опубликовано")

# «Фамилия Имя Отчество» / «Имя Отчество Фамилия» / «Фамилия И.О.»
FIO_LIKE_RE = re.compile(
    r"^[А-ЯЁ][а-яё\-]+\s+(?:[А-ЯЁ][а-яё\-]+|[А-ЯЁ]\.)"
    r"(?:\s+(?:[А-ЯЁ][а-яё\-]+|[А-ЯЁ]\.))?$"
)
_WS_RE = re.compile(r"\s+")
_PARENS_RE = re.compile(r"\([^)]*\)")
# Теги, на которых текст отзыва гарантированно заканчивается.
META_STOP_TAGS = frozenset(
    {"hr", "noindex", "table", "big", "img", "h1", "h2", "h3", "h4", "form", "iframe"}
)
_NON_FIO_RE = re.compile(
    r"(?:факультет|институт|кафедр|список|отзыв|рейтинг|преподов|про\s+преподов|маи[♥\s]*стэн)",
    re.I,
)
_EMPTY_CARD_MARKERS = (
    "отзывы о преподавателе (0)",
    "отзывов пока нет",
    "будь первым, кто расскажет",
)
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
        "dt", "dd", "blockquote", "section", "article", "header", "footer", "hr", "option",
    }
)
_RATING_RE = re.compile(r"\b([1-5](?:[.,]\d)?)\b")
_FALLBACK_CONTAINER_SELECTORS = ("div.ks-review", ".ks-review", ".box-comment .comment", ".review-item")
_FALLBACK_TEXT_SELECTORS = (".ks-text", ".comment-text", ".review-text", ".text")
_FALLBACK_DATE_SELECTORS = (".ks-review-meta", ".review-meta", ".date")
_FIRST_NAMES_CACHE: frozenset[str] | None = None


def _russian_first_names() -> frozenset[str]:
    global _FIRST_NAMES_CACHE
    if _FIRST_NAMES_CACHE is not None:
        return _FIRST_NAMES_CACHE
    try:
        if "mai_common" not in sys.modules:
            for parent in Path(__file__).resolve().parents:
                shared = parent / "shared"
                if (shared / "mai_common" / "__init__.py").is_file():
                    sys.path.insert(0, str(shared))
                    break
        from mai_common.privacy_core.names_dict import _FIRST_NAME_SPEC

        _FIRST_NAMES_CACHE = frozenset(
            str(name).strip().lower().replace("ё", "е") for name, _kind in _FIRST_NAME_SPEC
        )
    except Exception:  # noqa: BLE001
        _FIRST_NAMES_CACHE = frozenset(
            {
                "александр", "алексей", "анатолий", "андрей", "антон", "аркадий", "артем",
                "борис", "вадим", "валерий", "василий", "виктор", "виталий", "владимир",
                "вячеслав", "геннадий", "георгий", "григорий", "давид", "денис", "дмитрий",
                "евгений", "егор", "иван", "игорь", "илья", "кирилл", "константин",
                "лев", "леонид", "максим", "михаил", "никита", "николай", "олег",
                "павел", "петр", "роман", "руслан", "сергей", "станислав", "степан",
                "тимофей", "федор", "юрий", "яков", "ярослав",
                "алла", "анна", "валентина", "валерия", "вера", "виктория", "галина",
                "дарья", "екатерина", "елена", "ирина", "карина", "ксения", "лариса",
                "любовь", "людмила", "маргарита", "марина", "мария", "надежда", "наталья",
                "наталия", "нина", "оксана", "ольга", "полина", "светлана", "татьяна",
                "юлия", "яна",
            }
        )
    return _FIRST_NAMES_CACHE


def _collect_block_aware(node: Any, parts: list[str]) -> None:
    if isinstance(node, Comment):
        return
    name = getattr(node, "name", None)
    if name is None:
        parts.append(str(node))
        return
    tag = str(name).lower()
    if tag in {"script", "style", "noscript"}:
        return
    if tag == "br":
        parts.append(" ")
        return
    is_block = tag in _BLOCK_TAGS
    if is_block:
        parts.append(" ")
    for child in getattr(node, "children", ()):
        _collect_block_aware(child, parts)
    if is_block:
        parts.append(" ")


def _block_aware_text(node: Any) -> str:
    if node is None:
        return ""
    parts: list[str] = []
    _collect_block_aware(node, parts)
    return _WS_RE.sub(" ", "".join(parts)).strip()


class TeacherReviewsAdapter(UniversalWebAdapter):
    name = "teacher_reviews"

    def __init__(self, source: dict[str, Any], settings) -> None:
        super().__init__(source, settings)
        self._detail_re: re.Pattern[str] | None = None
        self._pagination_re: re.Pattern[str] | None = None
        # карточка (канонический URL) → anchor-текст ссылки на неё.
        self._link_titles: dict[str, str] = {}
        self._compile_detail_regex()

    # --- конфигурация ---
    def _compile_detail_regex(self) -> None:
        pattern = self.config.get("detail_link_regex")
        if pattern:
            try:
                self._detail_re = re.compile(str(pattern))
            except re.error as exc:  # битый конфиг не должен ронять обход
                logger.warning("Некорректный detail_link_regex %r: %s", pattern, exc)
        pag_pattern = self.config.get("pagination_link_regex")
        if pag_pattern:
            try:
                self._pagination_re = re.compile(str(pag_pattern))
            except re.error as exc:
                logger.warning("Некорректный pagination_link_regex %r: %s", pag_pattern, exc)

    def _selectors(self) -> dict[str, str]:
        return self.config.get("selectors") or {}

    def _meta_labels(self) -> tuple[str, ...]:
        labels = self.config.get("meta_labels") or DEFAULT_META_LABELS
        return tuple(str(label) for label in labels)

    def _min_text_chars(self) -> int:
        try:
            return int(self.config.get("min_text_chars", MIN_TEXT_CHARS))
        except (TypeError, ValueError):
            return MIN_TEXT_CHARS

    # --- URL ---
    def seed_urls(self) -> list[str]:
        urls = self.config.get("list_urls") or []
        page_limit = int(self.config.get("page_limit", 1))
        seeds: list[str] = []
        for pattern in urls:
            pattern = str(pattern)
            if "{n}" in pattern:
                seeds.extend(pattern.replace("{n}", str(page)) for page in range(1, page_limit + 1))
            else:
                seeds.append(pattern)
        if not seeds:
            seeds = [self.source["base_url"]]
        return seeds

    def should_follow(self, url: str) -> bool:
        """Стартовые страницы и пагинация обходятся всегда, остальные — только по detail_link_regex."""
        if not super().should_follow(url):
            return False
        if self._detail_re is None:
            return True
        canonical = self._canonical(url)
        if canonical in self._seed_set():
            return True
        parsed = urlsplit(canonical)
        path = parsed.path or "/"
        if self._detail_re.search(path):
            return True
        if self._pagination_re is not None:
            path_with_q = f"{path}?{parsed.query}" if parsed.query else path
            if self._pagination_re.search(path_with_q) or self._pagination_re.search(path):
                return True
        return False

    def _list_seed_set(self) -> set[str]:
        urls = self.config.get("list_urls") or []
        if not urls:
            return set()
        page_limit = int(self.config.get("page_limit", 1))
        expanded: list[str] = []
        for pattern in urls:
            pat = str(pattern)
            if "{n}" in pat:
                expanded.extend(pat.replace("{n}", str(page)) for page in range(1, page_limit + 1))
            else:
                expanded.append(pat)
        return {c for c in (self._canonical(u) for u in expanded) if c}

    def _is_list_page(self, url: str) -> bool:
        """True для индексных страниц/пагинации списков преподавателей (двухуровневый обход)."""
        if self._detail_re is None:
            return False
        canonical = self._canonical(url)
        if canonical in self._list_seed_set():
            return True
        parsed = urlsplit(canonical)
        path = parsed.path or "/"
        if not self._detail_re.search(path):
            return True
        if self._pagination_re is not None:
            path_with_q = f"{path}?{parsed.query}" if parsed.query else path
            if self._pagination_re.search(path_with_q) or self._pagination_re.search(path):
                return True
        return False
    # --- разбор страницы ---
    def parse(self, page, markdown: str):
        self._remember_link_titles(page.soup, page.final_url)
        return super().parse(page, markdown)

    def _remember_link_titles(self, soup, base_url: str) -> None:
        """Запоминает «ссылка на карточку → ФИО из списка» (список парсится раньше)."""
        if soup is None or self._detail_re is None:
            return
        for anchor in soup.find_all("a", href=True):
            text = self._clean_name(_block_aware_text(anchor))
            if not text or len(text) > MAX_FIO_CHARS or not FIO_LIKE_RE.match(text):
                continue
            url = canonicalize_url(str(anchor.get("href") or ""), base_url)
            if not url or url in self._link_titles:
                continue
            if self._detail_re.search(urlsplit(url).path or "/"):
                self._link_titles[url] = text

    def extract_reviews(self, soup, url: str) -> list[ReviewItem]:
        if soup is None or self._is_list_page(url):
            return []
        if str(self.config.get("review_mode") or "containers").lower() == "meta_blocks":
            return self._extract_meta_blocks(soup, url)

        selectors = self._selectors()
        if str(self.config.get("name_mode") or "").lower() == "table":
            return self._extract_from_table(soup, url, selectors)
        return self._extract_from_containers(soup, url, selectors)

    @staticmethod
    def _first_nonempty_text(node, candidates: tuple[str | None, ...]) -> str:
        for sel in candidates:
            if sel:
                txt = safe_text(node, sel)
                if txt:
                    return txt
        return ""

    @staticmethod
    def _is_empty_reviews_card(soup) -> bool:
        text_low = _block_aware_text(soup).lower()
        return any(marker in text_low for marker in _EMPTY_CARD_MARKERS)

    def _extract_from_containers(
        self, soup, url: str, selectors: dict[str, str]
    ) -> list[ReviewItem]:
        container_selector = selectors.get("review_container")
        containers = safe_select(soup, container_selector)
        if not containers:
            for fallback_sel in _FALLBACK_CONTAINER_SELECTORS:
                if fallback_sel != container_selector:
                    containers = safe_select(soup, fallback_sel)
                    if containers:
                        break
        if container_selector and not containers:
            if self._is_empty_reviews_card(soup):
                logger.debug("Карточка без отзывов на %s", url)
            else:
                logger.warning("Селектор %s не найден на %s", container_selector, url)
            return []

        page_name = self._page_teacher_name(soup, url)
        min_chars = self._min_text_chars()
        items = containers or [soup]
        reviews: list[ReviewItem] = []

        text_sels = (selectors.get("text"), *_FALLBACK_TEXT_SELECTORS)
        date_sels = (selectors.get("date"), *_FALLBACK_DATE_SELECTORS)
        for container in items[:MAX_REVIEWS_PER_PAGE]:
            raw_teacher = safe_text(container, selectors.get("teacher_name"))
            teacher_name = (self._clean_name(raw_teacher) if raw_teacher else "") or page_name
            text = self._first_nonempty_text(container, text_sels)
            if not teacher_name or len(text) < min_chars:
                continue

            date_raw = ""
            for d_sel in date_sels:
                if not d_sel:
                    continue
                date_raw = safe_attr(container, d_sel, "datetime") or safe_text(container, d_sel)
                if date_raw:
                    break

            reviews.append(
                ReviewItem(
                    teacher_name=teacher_name,
                    text=text[:4000],
                    rating=self._parse_rating(safe_text(container, selectors.get("rating"))),
                    review_date=parse_date(date_raw),
                    url=url,
                    department_code=safe_text(container, selectors.get("department")) or None,
                    subject=safe_text(container, selectors.get("subject")) or None,
                )
            )
        return reviews
    def _extract_from_table(
        self, soup, url: str, selectors: dict[str, str]
    ) -> list[ReviewItem]:
        """Режим таблицы: строка = преподаватель (ФИО + агрегаты), без текста отзыва."""
        reviews: list[ReviewItem] = []
        row_selector = selectors.get("row") or "tr"
        for row in safe_select(soup, row_selector)[:MAX_REVIEWS_PER_PAGE]:
            teacher_name = self._clean_name(safe_text(row, selectors.get("teacher_name")))
            if not teacher_name:
                continue
            text = safe_text(row, selectors.get("text"))
            reviews.append(
                ReviewItem(
                    teacher_name=teacher_name,
                    text=(text or "Агрегированные данные без текста отзыва")[:4000],
                    url=url,
                    department_code=safe_text(row, selectors.get("department")) or None,
                )
            )
        return reviews

    # --- legacy-режим meta_blocks (mai-sten.online) ---
    def _extract_meta_blocks(self, soup, url: str) -> list[ReviewItem]:
        labels = self._meta_labels()
        teacher_name = self._page_teacher_name(soup, url)
        if not teacher_name:
            logger.debug("ФИО не определено на %s — отзывы пропущены", url)
            return []

        department_code = self._page_department_code(soup)
        tag = str(self.config.get("meta_block_tag") or "small")
        blocks = [
            node for node in soup.find_all(tag)
            if self._has_label(node, labels) and not self._is_noise_meta_block(node)
        ]
        if not blocks:
            for alt_tag in ("p", "div", "font"):
                if alt_tag == tag:
                    continue
                candidates = [
                    node for node in soup.find_all(alt_tag)
                    if not node.find(tag)
                    and self._has_label(node, labels)
                    and not self._is_noise_meta_block(node)
                ]
                if candidates:
                    blocks = candidates
                    break
        if not blocks:
            logger.debug("Блоки отзывов (meta_blocks) отсутствуют на %s", url)
            return []

        min_chars = self._min_text_chars()
        date_regex = self.config.get("meta_date_regex")
        rating_selector = self.config.get("meta_rating_selector")
        reviews: list[ReviewItem] = []

        for block in blocks[:MAX_REVIEWS_PER_PAGE]:
            text = self._text_after(block, labels)
            if len(text) < min_chars:
                continue

            date_raw = ""
            if date_regex:
                try:
                    found = re.search(str(date_regex), _block_aware_text(block))
                except re.error:
                    found = None
                if found:
                    date_raw = found.group(0)

            reviews.append(
                ReviewItem(
                    teacher_name=teacher_name,
                    text=text[:4000],
                    rating=self._parse_rating(safe_text(block, rating_selector)),
                    review_date=parse_date(date_raw),
                    url=url,
                    department_code=department_code,
                )
            )
        return reviews

    @staticmethod
    def _is_noise_meta_block(node) -> bool:
        txt = _block_aware_text(node).lower()
        return "вы здесь:" in txt or "маёвский цитатник" in txt or "маевский цитатник" in txt

    @staticmethod
    def _has_label(node, labels: tuple[str, ...]) -> bool:
        """Есть ли внутри узла жирная метка «Автор:» / «Опубликовано:» и т. п."""
        for bold in node.find_all(["b", "strong"]):
            text = _block_aware_text(bold).strip(" :")
            if not text:
                continue
            lowered = text.lower()
            if any(lowered.startswith(label.lower()) for label in labels):
                return True
        return False

    def _text_after(self, block, labels: tuple[str, ...]) -> str:
        """Текст отзыва = текст sibling-узлов после блока метаданных."""
        parts: list[str] = []
        for sibling in block.next_siblings:
            if isinstance(sibling, Comment):
                continue
            name = getattr(sibling, "name", None)
            if name is None:
                parts.append(str(sibling))
                continue
            if name in META_STOP_TAGS:
                break
            if self._has_label(sibling, labels):
                break
            tag = str(name).lower()
            if tag in META_STOP_TAGS:
                break
            if tag == "br":
                parts.append(" ")
                continue
            _collect_block_aware(sibling, parts)
        return _WS_RE.sub(" ", "".join(parts)).strip()
    # --- поля страницы-карточки ---
    def _page_teacher_name(self, soup, url: str) -> str:
        cached = self._link_titles.get(self._canonical(url))
        if cached:
            return cached
        selector = self.config.get("page_teacher_selector")
        if not selector:
            return ""
        fallback = ""
        for node in safe_select(soup, selector):
            text = self._clean_name(_block_aware_text(node))
            if not text or len(text) > MAX_FIO_CHARS or _NON_FIO_RE.search(text):
                continue
            if any(ch in text for ch in ("№", "«", "»", ":")):
                continue
            if len(text.split()) > 5:
                continue
            if not fallback:
                fallback = text
            if FIO_LIKE_RE.match(text):
                return self._order_name(text)
        return self._order_name(fallback) if fallback else ""

    def _order_name(self, text: str) -> str:
        """На legacy-сайтах ФИО печатают как «Имя Отчество Фамилия» (и «Имя Фамилия»)."""
        order = str(self.config.get("page_teacher_name_order") or "as_is").lower()
        tokens = text.split()
        if order == "surname_last":
            if len(tokens) >= 3:
                return " ".join([tokens[-1], *tokens[:-1]])
            if len(tokens) == 2:
                first_names = _russian_first_names()
                first_low = tokens[0].lower().replace("ё", "е")
                second_low = tokens[1].lower().replace("ё", "е")
                if first_low in first_names and second_low not in first_names:
                    return f"{tokens[1]} {tokens[0]}"
        return text

    @staticmethod
    def _clean_name(raw: str) -> str:
        """Убирает прозвища в скобках, разделяет CamelCase и склеивает рваные буквы."""
        cleaned = re.sub(r"([а-яё])([А-ЯЁ])", r"\1 \2", raw or "")
        cleaned = _WS_RE.sub(" ", _PARENS_RE.sub(" ", cleaned)).strip(" ,;")
        cleaned = re.sub(
            r"(?<![А-ЯЁа-яё])([А-ЯЁ])\s+([а-яё])\s+([а-яё]+)",
            r"\1\2\3",
            cleaned,
        )
        cleaned = re.sub(r"([А-ЯЁа-яё]+)\s+([а-яё])\s+([а-яё]+)", r"\1\2\3", cleaned)
        cleaned = re.sub(r"(?<![А-ЯЁа-яё])([А-ЯЁ])\s+([а-яё]{2,})", r"\1\2", cleaned)
        return _WS_RE.sub(" ", cleaned).strip(" ,;")

    def _page_department_code(self, soup) -> str | None:
        """Код кафедры со страницы-карточки.

        Перебираем ВСЕ узлы по `page_department_selector`: на legacy-страницах
        первый `<small><font>` обычно принадлежит навигации, а нужный блок
        («Кафедра: 806») идёт ниже.
        """
        selector = self.config.get("page_department_selector")
        pattern = self.config.get("department_code_regex")
        if not selector or not pattern:
            return None
        try:
            regex = re.compile(str(pattern))
        except re.error:
            return None
        for node in safe_select(soup, selector):
            found = regex.search(_block_aware_text(node))
            if not found:
                continue
            for value in found.groups() or (found.group(0),):
                if value:
                    return str(value).upper()
        return None

    @staticmethod
    def _parse_rating(raw: str) -> float | None:
        if not raw:
            return None
        match = _RATING_RE.search(str(raw))
        if not match:
            return None
        try:
            rating = float(match.group(1).replace(",", "."))
        except ValueError:
            return None
        if not (1.0 <= rating <= 5.0):
            return None
        return rating