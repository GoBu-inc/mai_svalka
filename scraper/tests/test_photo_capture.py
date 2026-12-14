"""Захват фото/альбомов/серий в Telegram и антишум (офлайн, без Telethon)."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from scraper.tg.harvester import TgPost, select_post
from scraper.tg.types import KIND_ALBUM, KIND_PHOTO
from scraper.extract.page_grouping import group_photo_series


def _post(
    message_id: int,
    *,
    kind: str = KIND_PHOTO,
    grouped_id: int | None = None,
    sender_id: int | None = 1,
    minutes: int = 0,
    text: str = "",
    mime: str = "",
    size: int = 0,
    name: str = "",
) -> TgPost:
    return TgPost(
        message_id=message_id,
        kind=kind,
        grouped_id=grouped_id,
        sender_id=sender_id,
        text=text,
        document_mime=mime,
        document_name=name,
        document_size=size,
        date=datetime(2026, 12, 13, 10, 0) + timedelta(minutes=minutes),
        raw_view=SimpleNamespace(),
    )


def test_album_grouped_id_is_one_material():
    posts = [_post(11, grouped_id=900), _post(12, grouped_id=900), _post(13, grouped_id=900)]
    groups = group_photo_series(posts, max_pages=40)
    assert len(groups) == 1
    assert [item.message_id for item in groups[0]] == [11, 12, 13]


def test_series_same_sender_within_window_merges_in_order():
    posts = [_post(21, minutes=0), _post(22, minutes=3), _post(23, minutes=11)]
    groups = group_photo_series(posts, window_minutes=12)
    assert len(groups) == 1
    assert [item.message_id for item in groups[0]] == [21, 22, 23]


def test_series_breaks_on_time_gap_and_other_sender():
    posts = [
        _post(31, minutes=0, sender_id=1),
        _post(32, minutes=5, sender_id=1),
        _post(33, minutes=40, sender_id=1),
        _post(34, minutes=41, sender_id=2),
    ]
    groups = group_photo_series(posts, window_minutes=12)
    assert [[item.message_id for item in group] for group in groups] == [
        [31, 32],
        [33],
        [34],
    ]


def test_two_albums_are_not_merged():
    posts = [
        _post(41, grouped_id=1),
        _post(42, grouped_id=1),
        _post(43, grouped_id=2),
        _post(44, grouped_id=2),
    ]
    groups = group_photo_series(posts, window_minutes=60)
    assert len(groups) == 2


def test_long_series_is_split_into_parts_without_losing_pages():
    posts = [_post(100 + index, minutes=index) for index in range(9)]
    groups = group_photo_series(posts, window_minutes=60, max_pages=4)
    assert [len(group) for group in groups] == [4, 4, 1]
    flat = [item.message_id for group in groups for item in group]
    assert flat == [100 + index for index in range(9)]


def test_select_post_accepts_photo_and_image_document():
    ok, reason, kind = select_post(_post(1))
    assert (ok, reason, kind) == (True, "", "photo")
    image_doc = _post(2, kind="document", mime="image/jpeg", size=50_000, name="scan.jpg")
    assert select_post(image_doc)[2] == "photo"


def test_select_post_rejects_advertisement_and_tiny_image():
    ad = _post(3, text="Подпишись на канал, промокод и скидки")
    assert select_post(ad)[0] is False
    tiny = _post(4, kind="document", mime="image/jpeg", size=100, name="avatar.jpg")
    assert select_post(tiny)[1] == "tiny_image"
