"""Выбор изображений GitHub и порядок страниц (select_files/group_images_by_dir)."""
from scraper.adapters.github_mai import select_files
from scraper.extract.page_grouping import group_images_by_dir


def _tree() -> list[dict]:
    return [
        {"type": "blob", "path": "lections/lec_04/10.jpg", "size": 80_000, "sha": "a" * 40},
        {"type": "blob", "path": "lections/lec_04/2.jpg", "size": 80_000, "sha": "b" * 40},
        {"type": "blob", "path": "lections/lec_04/1.jpg", "size": 80_000, "sha": "c" * 40},
        {"type": "blob", "path": "assets/logo.png", "size": 80_000, "sha": "d" * 40},
        {"type": "blob", "path": "img/icon_1.png", "size": 80_000, "sha": "e" * 40},
        {"type": "blob", "path": "lections/lec_04/notes.pdf", "size": 80_000, "sha": "f" * 40},
    ]


def test_select_files_returns_educational_images_only():
    selected = select_files(_tree(), {"max_files_per_repo": 10})
    paths = [item["path"] for item in selected]
    assert "lections/lec_04/1.jpg" in paths
    assert "lections/lec_04/2.jpg" in paths
    assert "assets/logo.png" not in paths
    assert "img/icon_1.png" not in paths
    kinds = {item["path"]: item.get("kind") for item in selected}
    assert kinds["lections/lec_04/1.jpg"] == "image"
    assert kinds["lections/lec_04/notes.pdf"] == "document"


def test_images_only_skips_documents_but_keeps_photos():
    selected = select_files(_tree(), {"max_files_per_repo": 10, "images_only": True})
    assert {item.get("kind") for item in selected} == {"image"}
    assert "lections/lec_04/notes.pdf" not in {item["path"] for item in selected}


def test_group_images_by_dir_natural_order():
    paths = ["lections/lec_04/10.jpg", "lections/lec_04/2.jpg", "lections/lec_04/1.jpg"]
    groups = group_images_by_dir(paths, max_pages=30)
    assert len(groups) == 1
    assert groups[0].key == "lections/lec_04"
    assert groups[0].ordered_paths() == [
        "lections/lec_04/1.jpg",
        "lections/lec_04/2.jpg",
        "lections/lec_04/10.jpg",
    ]
