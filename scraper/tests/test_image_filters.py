"""Антишум GitHub/Web для изображений и сбор картинок со страницы (офлайн)."""
from bs4 import BeautifulSoup

from scraper.extract.image_filters import (
    collect_image_links,
    filter_github_images,
    is_noise_image_path,
    is_web_noise_image,
)


def test_github_rejects_badges_logos_icons_and_assets():
    paths = [
        "assets/logo.png",
        "img/icon_1.png",
        "badges/ci.svg",
        "shields/build.png",
        "screenshot.png",
        "lections/lec_04/img/1.jpg",  # учебный контекст в родителе
        "лекции/скан.jpg",
    ]
    accepted = filter_github_images(paths)
    assert "lections/lec_04/img/1.jpg" in accepted
    assert "лекции/скан.jpg" in accepted
    for noisy in ("assets/logo.png", "img/icon_1.png", "badges/ci.svg",
                  "shields/build.png", "screenshot.png"):
        assert noisy not in accepted
        assert is_noise_image_path(noisy)


def test_github_group_of_photos_in_same_folder_is_accepted():
    paths = ["photos_from_board/1.jpg", "photos_from_board/2.jpg"]
    assert filter_github_images(paths) == paths


def test_github_single_meaningless_image_is_rejected():
    assert filter_github_images(["1.png"]) == []


def test_web_collects_educational_images_in_dom_order_and_filters_noise():
    html = """
    <html><body>
      <img src="/logo/logo.png" alt="логотип">
      <img src="/img/icon_vk.png" width="32" height="32">
      <img src="/upload/lections/1.jpg">
      <img src="/upload/lections/2.jpg" width="1200" height="1600">
      <a href="/upload/lections/10.png">скан</a>
      <img src="data:image/png;base64,AAAA">
      <img src="/upload/lections/3.jpg" srcset="/upload/lections/3_small.jpg 300w, /upload/lections/3.jpg 1200w">
    </body></html>
    """
    soup = BeautifulSoup(html, "html.parser")
    urls = collect_image_links(soup, "https://example.mai.ru/page")
    assert urls == [
        "https://example.mai.ru/upload/lections/1.jpg",
        "https://example.mai.ru/upload/lections/2.jpg",
        "https://example.mai.ru/upload/lections/10.png",
        "https://example.mai.ru/upload/lections/3.jpg",
    ]


def test_web_noise_image_by_size_and_markers():
    assert is_web_noise_image("https://x.ru/banner.png")
    assert is_web_noise_image("https://x.ru/a.jpg", width=100)
    assert not is_web_noise_image("https://x.ru/uploads/scan_1.jpg", width=800, height=1000)


def test_any_extension_detects_images_but_file_extension_stays_documents_only():
    from scraper.extract.urls import any_extension, file_extension

    url = "https://raw.githubusercontent.com/o/r/main/lections/1.jpg"
    assert any_extension(url) == ".jpg"
    assert file_extension(url) == ""
    assert any_extension("https://x.ru/a.PDF") == ".pdf"
