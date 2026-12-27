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


class TeacherReviewsAdapter(UniversalWebAdapter):
    name = "teacher_reviews"

    def __init__(self, source: dict[str, Any], settings) -> None:
        super().__init__(source, settings)
        self._detail_re: re.Pattern[str] | None = None
        # карточка (канонический URL) → anchor-текст ссылки на неё.
        self._link_titles: dict[str, str] = {}
        self._compile_detail_regex()

    # --- конфигурация ---
    def _compile_detail_regex(self) -> None:
        pattern = self.config.get("detail_link_regex")
        if not pattern:
            return
        try:
            self._detail_re = re.compile(str(pattern))
        except re.error as exc:  # битый конфиг не должен ронять обход
            logger.warning("Некорректный detail_link_regex %r: %s", pattern, exc)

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
        """Стартовые страницы обходим всегда, остальные — только по detail_link_regex."""
        if not super().should_follow(url):
            return False
        if self._detail_re is None:
            return True
        canonical = self._canonical(url)
        if canonical in self._seed_set():
            return True
        path = urlsplit(canonical).path or "/"
        return bool(self._detail_re.search(path))
    # --- разбор страницы ---
    def parse(self, page, markdown: str):
        self._remember_link_titles(page.soup, page.final_url)
        return super().parse(page, markdown)

    def _remember_link_titles(self, soup, base_url: str) -> None:
        """Запоминает «ссылка на карточку → ФИО из списка» (список парсится раньше)."""
        if soup is None or self._detail_re is None:
            return
        for anchor in soup.find_all("a", href=True):
            text = self._clean_name(anchor.get_text(" ", strip=True))
            if not text or len(text) > MAX_FIO_CHARS or not FIO_LIKE_RE.match(text):
                continue
            url = canonicalize_url(str(anchor.get("href") or ""), base_url)
            if not url or url in self._link_titles:
                continue
            if self._detail_re.search(urlsplit(url).path or "/"):
                self._link_titles[url] = text

    def extract_reviews(self, soup, url: str) -> list[ReviewItem]:
        if soup is None:
            return []
        if str(self.config.get("review_mode") or "containers").lower() == "meta_blocks":
            return self._extract_meta_blocks(soup, url)

        selectors = self._selectors()
        if str(self.config.get("name_mode") or "").lower() == "table":
            return self._extract_from_table(soup, url, selectors)
        return self._extract_from_containers(soup, url, selectors)

    def _extract_from_containers(
        self, soup, url: str, selectors: dict[str, str]
    ) -> list[ReviewItem]:
        container_selector = selectors.get("review_container")
        containers = safe_select(soup, container_selector)
        if container_selector and not containers:
            logger.warning("Селектор %s не найден на %s", container_selector, url)
            return []

        page_name = self._page_teacher_name(soup, url)
        min_chars = self._min_text_chars()
        items = containers or [soup]
        reviews: list[ReviewItem] = []

        for container in items[:MAX_REVIEWS_PER_PAGE]:
            raw_teacher = safe_text(container, selectors.get("teacher_name"))
            teacher_name = (self._clean_name(raw_teacher) if raw_teacher else "") or page_name
            text = safe_text(container, selectors.get("text"))
            if not teacher_name or len(text) < min_chars:
                continue

            date_raw = safe_attr(container, selectors.get("date"), "datetime") or safe_text(
                container, selectors.get("date")
            )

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
            logger.warning("Не удалось определить ФИО на %s — отзывы пропущены", url)
            return []

        department_code = self._page_department_code(soup)
        tag = str(self.config.get("meta_block_tag") or "small")
        blocks = [node for node in soup.find_all(tag) if self._has_label(node, labels)]
        if not blocks:
            logger.warning("Блоки отзывов (meta_blocks) не найдены на %s", url)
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
                    found = re.search(str(date_regex), block.get_text(" ", strip=True))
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
    def _has_label(node, labels: tuple[str, ...]) -> bool:
        """Есть ли внутри узла жирная метка «Автор:» / «Опубликовано:» и т. п."""
        for bold in node.find_all(["b", "strong"]):
            text = _WS_RE.sub(" ", bold.get_text(" ", strip=True)).strip(" :")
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
                chunk = str(sibling).strip()
                if chunk:
                    parts.append(chunk)
                continue
            if name in META_STOP_TAGS:
                break
            if self._has_label(sibling, labels):
                break
            chunk = sibling.get_text(" ", strip=True)
            if chunk:
                parts.append(chunk)
        return _WS_RE.sub(" ", " ".join(parts)).strip()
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
            text = self._clean_name(node.get_text(" ", strip=True))
            if not text or len(text) > MAX_FIO_CHARS:
                continue
            if not fallback:
                fallback = text
            if FIO_LIKE_RE.match(text):
                return self._order_name(text)
        return self._order_name(fallback) if fallback else ""

    def _order_name(self, text: str) -> str:
        """На legacy-сайтах ФИО печатают как «Имя Отчество Фамилия»."""
        order = str(self.config.get("page_teacher_name_order") or "as_is").lower()
        tokens = text.split()
        if order == "surname_last" and len(tokens) >= 3:
            return " ".join([tokens[-1], *tokens[:-1]])
        return text

    @staticmethod
    def _clean_name(raw: str) -> str:
        """Убирает прозвища в скобках и разделяет CamelCase ФИО."""
        cleaned = re.sub(r"([а-яё])([А-ЯЁ])", r"\1 \2", raw or "")
        return _WS_RE.sub(" ", _PARENS_RE.sub(" ", cleaned)).strip(" ,;")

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
            found = regex.search(node.get_text(" ", strip=True))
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
        digits = "".join(ch for ch in raw.replace(",", ".") if ch.isdigit() or ch == ".")
        try:
            rating = float(digits) if digits else None
        except ValueError:
            return None
        if rating is not None and not (1 <= rating <= 5):
            return None
        return rating