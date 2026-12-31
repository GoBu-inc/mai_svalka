"""Группировка фотографий в «монолитные» материалы и порядок страниц.

Правила (по источникам):

* Telegram — альбом (`grouped_id`) + серии подряд идущих фото одного автора в
  коротком окне (10–15 минут). Порядок — по `message_id` (в чате он монотонен),
  поэтому альбом никогда не перемешивается;
* GitHub — изображения одной логической папки (`lections/lec_04/`, `kr1/`),
  порядок — естественная сортировка имён (`1, 2, …, 10`), EXIF только когда
  имена бессмысленные (`IMG_1234.jpg`);
* веб — изображения одной учебной страницы/галереи в порядке появления в DOM.

Модуль чистый (без сети/БД), поэтому проверяется офлайн-тестами.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Sequence

from .image_utils import natural_key, order_image_items


def _attr(item: Any, name: str, default: Any = None) -> Any:
    """Достаёт поле у dataclass-объекта или ключ словаря (для тестов)."""
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _message_id(item: Any) -> int:
    try:
        return int(_attr(item, "message_id", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _date(item: Any) -> datetime | None:
    value = _attr(item, "date", None)
    return value if isinstance(value, datetime) else None


def _grouped_id(item: Any) -> int | None:
    value = _attr(item, "grouped_id", None)
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _sender(item: Any) -> int | None:
    value = _attr(item, "sender_id", None)
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _topic_id(item: Any) -> int | None:
    value = _attr(item, "topic_id", None)
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _kind(item: Any) -> str:
    return str(_attr(item, "kind", "") or "")


def is_photo_item(item: Any) -> bool:
    """Фото/альбом или изображение, присланное документом."""
    if _kind(item) in ("photo", "album"):
        return True
    mime = str(_attr(item, "mime", "") or _attr(item, "document_mime", "") or "").lower()
    return mime.startswith("image/")


def split_pages(pages: Sequence[Any], max_pages: int) -> list[list[Any]]:
    """Делит длинную серию на части по `max_pages` (без потери страниц)."""
    limit = max(1, int(max_pages or 1))
    items = list(pages)
    if not items:
        return []
    return [items[index : index + limit] for index in range(0, len(items), limit)]


def group_by_grouped_id(posts: Sequence[Any]) -> list[list[Any]]:
    """Склеивает подряд идущие сообщения с одинаковым `grouped_id` (альбом)."""
    groups: list[list[Any]] = []
    current: list[Any] = []
    current_gid: int | None = None
    for post in sorted(posts, key=_message_id):
        gid = _grouped_id(post)
        if gid and gid == current_gid:
            current.append(post)
            continue
        if current:
            groups.append(current)
        current = [post]
        current_gid = gid
    if current:
        groups.append(current)
    return groups


def group_photo_series(
    posts: Sequence[Any],
    *,
    window_minutes: int = 12,
    max_pages: int = 40,
) -> list[list[Any]]:
    """Альбомы + серии подряд идущих фото одного автора в окне 10–15 минут.

    Возвращает готовые группы страниц. Если группа длиннее `max_pages`, она
    делится на части (источник добавит «часть K» в заголовок), поэтому ни одна
    страница не теряется.
    """
    window = timedelta(minutes=max(1, int(window_minutes or 12)))
    units = group_by_grouped_id(posts)

    merged: list[list[Any]] = []
    for unit in units:
        if not unit:
            continue
        head = unit[0]
        if merged and all(is_photo_item(item) for item in unit) and all(
            is_photo_item(item) for item in merged[-1]
        ):
            previous = merged[-1]
            # Отдельные альбомы НЕ сливаем между собой: это разные конспекты.
            same_album = (
                _grouped_id(head) is not None
                and _grouped_id(previous[-1]) == _grouped_id(head)
            )
            both_single = _grouped_id(head) is None and _grouped_id(previous[-1]) is None
            sender_ok = True
            left_sender, right_sender = _sender(previous[-1]), _sender(head)
            if left_sender and right_sender and left_sender != right_sender:
                sender_ok = False
            left_topic, right_topic = _topic_id(previous[-1]), _topic_id(head)
            topic_ok = (
                left_topic is None
                or right_topic is None
                or left_topic == right_topic
            )
            left_date, right_date = _date(previous[-1]), _date(head)
            time_ok = True
            if left_date and right_date and right_date >= left_date:
                time_ok = (right_date - left_date) <= window
            if same_album or (both_single and sender_ok and topic_ok and time_ok):
                if len(previous) + len(unit) <= max(1, int(max_pages)):
                    previous.extend(unit)
                    continue
        merged.append(list(unit))

    result: list[list[Any]] = []
    for group in merged:
        result.extend(split_pages(group, max_pages))
    return result


@dataclass(slots=True)
class ImageGroup:
    """Группа изображений одного материала (папка/страница) + номер части."""

    key: str
    paths: list[str] = field(default_factory=list)
    part: int = 1
    parts: int = 1
    exif_dates: dict[str, datetime | None] = field(default_factory=dict)

    @property
    def page_count(self) -> int:
        return len(self.paths)

    def ordered_paths(self) -> list[str]:
        """Порядок страниц: линейный по умолчанию, EXIF — для безымянных фото."""
        pairs = [(path, self.exif_dates.get(path)) for path in self.paths]
        return order_image_items(pairs)


def _dir_of(path: str) -> str:
    clean = str(path or "").replace("\\", "/").strip("/")
    return clean.rsplit("/", 1)[0] if "/" in clean else ""


def group_images_by_dir(
    paths: Iterable[str],
    *,
    max_pages: int = 30,
) -> list[ImageGroup]:
    """Группирует изображения репозитория по логической папке (не по всему репо)."""
    buckets: dict[str, list[str]] = {}
    for path in paths:
        clean = str(path or "").replace("\\", "/").strip()
        if not clean:
            continue
        buckets.setdefault(_dir_of(clean), []).append(clean)

    groups: list[ImageGroup] = []
    for directory in sorted(buckets, key=natural_key):
        ordered = sorted(buckets[directory], key=natural_key)
        chunks = split_pages(ordered, max_pages)
        for index, chunk in enumerate(chunks, start=1):
            groups.append(
                ImageGroup(
                    key=directory or ".",
                    paths=list(chunk),
                    part=index,
                    parts=len(chunks),
                )
            )
    return groups


def group_images_by_page(
    page_url: str,
    image_urls: Iterable[str],
    *,
    max_pages: int = 25,
) -> list[ImageGroup]:
    """Изображения одной страницы/галереи — один материал (порядок DOM сохранён)."""
    unique: list[str] = []
    seen: set[str] = set()
    for url in image_urls:
        value = str(url or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        unique.append(value)
    chunks = split_pages(unique, max_pages)
    return [
        ImageGroup(key=str(page_url or ""), paths=list(chunk), part=index, parts=len(chunks))
        for index, chunk in enumerate(chunks, start=1)
    ]


__all__ = [
    "ImageGroup",
    "group_by_grouped_id",
    "group_images_by_dir",
    "group_images_by_page",
    "group_photo_series",
    "is_photo_item",
    "split_pages",
]

