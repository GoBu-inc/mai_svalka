"""Пакет D: рекурсивный обход публичной папки Яндекс.Диска (моки, без сети)."""
import httpx

from scraper.tg.cloud import yandex
from scraper.tg.cloud.detect import classify_cloud_url

TREE: dict[str, list[dict]] = {
    "": [
        {"type": "dir", "name": "2 курс", "path": "disk:/2 курс"},
        {"type": "file", "name": "root.pdf", "path": "disk:/root.pdf", "size": 1000, "md5": "m0"},
        {"type": "file", "name": "video.mp4", "path": "disk:/video.mp4", "size": 1000},
    ],
    "disk:/2 курс": [
        {"type": "dir", "name": "Матан", "path": "disk:/2 курс/Матан"},
    ],
    "disk:/2 курс/Матан": [
        {
            "type": "file",
            "name": "Билеты.pdf",
            "path": "disk:/2 курс/Матан/Билеты.pdf",
            "size": 2048,
            "md5": "m1",
            "sha256": "s1",
        },
        {
            "type": "file",
            "name": "Огромный.pdf",
            "path": "disk:/2 курс/Матан/Огромный.pdf",
            "size": 999_999_999,
            "md5": "m2",
        },
        {"type": "dir", "name": "Глубже", "path": "disk:/2 курс/Матан/Глубже"},
    ],
    "disk:/2 курс/Матан/Глубже": [
        {
            "type": "file",
            "name": "Слишком глубоко.pdf",
            "path": "disk:/2 курс/Матан/Глубже/Слишком глубоко.pdf",
            "size": 100,
            "md5": "m3",
        }
    ],
}


def _handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    params = dict(request.url.params)
    if "public/resources/download" in url:
        path = params.get("path", "")
        return httpx.Response(200, json={"href": f"https://downloader.disk.yandex.ru/file{path}"})
    path = params.get("path", "")
    return httpx.Response(200, json={"_embedded": {"items": TREE.get(path, [])}})


def test_yandex_recursive_folder_with_guards() -> None:
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        files, meta = yandex.resolve_folder(
            client,
            "https://disk.yandex.ru/d/folder-key",
            limit=yandex.MAX_TOTAL_FILES,
            max_depth=2,
            max_file_bytes=10 * 1024 * 1024,
            allowed_ext=(".pdf",),
        )
    names = {item.filename_hint for item in files}
    assert names == {"root.pdf", "Билеты.pdf"}, names
    # мусорные расширения/огромные файлы/слишком глубокая папка отсечены
    assert meta["skipped_ext"] >= 1
    assert meta["skipped_large"] >= 1
    assert "Огромный.pdf" not in names and "Слишком глубоко.pdf" not in names
    # путь подпапки — контекст предмета и названия материала
    by_name = {item.filename_hint: item for item in files}
    assert by_name["Билеты.pdf"].folder_path == "/2 курс/Матан"
    assert by_name["Билеты.pdf"].md5 == "m1" and by_name["Билеты.pdf"].sha256 == "s1"
    assert meta["folders"] >= 2 and meta["sample_names"]


def test_yandex_folder_depth_limit_zero_only_root() -> None:
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        files, meta = yandex.resolve_folder(
            client, "https://disk.yandex.ru/d/folder-key", max_depth=0, allowed_ext=(".pdf",)
        )
    assert [item.filename_hint for item in files] == ["root.pdf"]
    assert meta["folders"] == 1


def test_yandex_folder_respects_max_files_cap() -> None:
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        files, _meta = yandex.resolve_folder(
            client,
            "https://disk.yandex.ru/d/folder-key",
            limit=1,
            max_files=1,
            max_depth=1,
            allowed_ext=(".pdf",),
        )
    assert len(files) == 1


def test_yandex_single_file_resolve_unchanged() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"href": "https://downloader.disk.yandex.ru/disk/abc/file.pdf"}
        )

    link = classify_cloud_url("https://disk.yandex.ru/d/file-key")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        files = yandex.resolve(client, link)
    assert len(files) == 1 and files[0].url.endswith("file.pdf")
