"""Тесты Milestone 4B: URL-нормализация, TLS МАИ, NXDOMAIN-заморозка, реестр И1..И14 и pypdf._cmap."""
from __future__ import annotations

import logging
import socket
import ssl
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from scraper import crawler, crawler_links, crawler_media, fetching, privacy, ssrf, tls_ca
from scraper.adapters import mai_structure_discovery as msd
from scraper.extract.urls import canonicalize_url
from scraper.pipeline import censor_gate


def _settings(tmp_path, **overrides):
    base = dict(
        user_agent="TestBot/1.0",
        http_timeout=5.0,
        verify_ssl=True,
        allow_insecure_tls=False,
        allow_local_domains=False,
        trusted_mai_tls_domains=(
            "mai.ru",
            "institutes.mai.ru",
            "files.mai.ru",
            "strela.mai.ru",
            "mai904.ru",
            "*.mai.ru",
        ),
        trusted_domains=("mai.ru", "institutes.mai.ru", "files.mai.ru"),
        delay_min=0.0,
        delay_max=0.0,
        max_depth_default=1,
        max_pages_default=10,
        max_file_mb=10,
        max_file_bytes=10 * 1024 * 1024,
        max_ingest_per_run=5,
        max_processing_materials=3,
        auto_approve_confidence=0.75,
        auto_approve_confidence_official=0.6,
        image_hash_path=str(tmp_path / "hashes.json"),
        image_phash_distance=6,
        image_min_side=350,
        image_min_bytes=4096,
        web_max_images_per_page=10,
        tg_staging_dir=str(tmp_path / "staging"),
        tg_allowed_ext=(".pdf", ".docx", ".txt"),
        redis_url="",
        llm_provider="stub",
        llm_model="stub",
        deepseek_api_key="",
        deepseek_base_url="",
        deepseek_model="deepseek-flash",
        llm_cooldown_seconds=300.0,
        llm_timeout=5.0,
        llm_rps=1.0,
        llm_max_input_chars=3000,
        llm_max_output_tokens=400,
        llm_max_calls_per_day=100,
        vision_max_calls_per_day=50,
        llm_max_daily_yuan=5.0,
        llm_budget_state=str(tmp_path / "budget.json"),
        deepseek_price_cache_hit_per_m=0.1,
        deepseek_price_input_per_m=1.0,
        deepseek_price_output_per_m=4.0,
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="tok",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_normalize_fetch_url_cyrillic_spaces_and_gitlab_percent2f(monkeypatch):
    raw = "https://маи.рф/Учебные материалы/Лаба 1.pdf?тема=аэродинамика 2"
    norm = ssrf.normalize_fetch_url(raw)
    assert " " not in norm
    assert norm.startswith("https://xn--80aqk.xn--p1ai/")
    assert "%D0%A3%D1%87%D0%B5%D0%B1%D0%BD%D1%8B%D0%B5%20%D0%BC%D0%B0%D1%82%D0%B5%D1%80%D0%B8%D0%B0%D0%BB%D1%8B/" in norm
    assert "%20" in norm

    gitlab_api_url = "https://gitlab.com/api/v4/projects/mai-group%2Fcourse-labs/repository/tree?ref=main"
    assert ssrf.normalize_fetch_url(gitlab_api_url) == gitlab_api_url

    canon = canonicalize_url("https://files.mai.ru/Методичка по ТМ.pdf?v=1 2")
    assert " " not in canon
    assert "%D0%9C%D0%B5%D1%82%D0%BE%D0%B4%D0%B8%D1%87%D0%BA%D0%B0" in canon

    monkeypatch.setattr(ssrf, "resolve_public_ips", lambda host, port=None: ("93.184.215.14",))
    checked = ssrf.assert_public_url("https://files.mai.ru/Методичка 1.pdf")
    assert "%20" in checked

    # CRLF injection still rejected fail-closed.
    with pytest.raises(ssrf.SsrfError):
        ssrf.assert_public_url("https://example.com/a\rb")

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        robots = fetching.RobotsCache(client, "TestBot")
        assert robots.allowed("https://files.mai.ru/Учебное пособие/файл 1.pdf") is True


def test_trusted_mai_tls_domains_and_seclevel1():
    trusted = ("mai.ru", "institutes.mai.ru", "mai904.ru", "*.kaf.mai.ru")
    assert tls_ca.is_trusted_mai_tls_domain("https://mai.ru/education/", trusted) is True
    assert tls_ca.is_trusted_mai_tls_domain("https://sub.mai.ru/", trusted) is True
    assert tls_ca.is_trusted_mai_tls_domain("https://mai904.ru/literature.php", trusted) is True
    assert tls_ca.is_trusted_mai_tls_domain("https://fake-mai.ru/", trusted) is False
    assert tls_ca.is_trusted_mai_tls_domain("https://example.com/", trusted) is False

    ctx = tls_ca.ssl_context(tls_policy="legacy_seclevel1")
    assert isinstance(ctx, ssl.SSLContext)
    assert bool(ctx.options & getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4))

    assert tls_ca.verify_value(True, tls_policy="insecure_trusted") is False


def test_https_to_http_fallback_and_windows1251(monkeypatch, tmp_path):
    monkeypatch.setattr(ssrf, "resolve_public_ips", lambda host, port=None: ("93.184.215.14",))
    settings = _settings(tmp_path)
    cp1251_html = (
        '<html><head><meta charset="windows-1251"><title>Кафедра 305</title></head>'
        "<body>Методические указания</body></html>"
    ).encode("cp1251")
    assert "Кафедра 305" in fetching.decode_html(cp1251_html, "text/html")

    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.scheme == "https":
            raise httpx.ConnectError("TLS handshake failed", request=request)
        return httpx.Response(200, content=cp1251_html, headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        page = fetching.fetch_page(
            client, "https://kaf.mai.ru/study/", settings, retries=1, allow_http_fallback=True
        )
        assert page is not None
        assert page.final_url == "http://kaf.mai.ru/study/"
        assert page.title == "Кафедра 305"
        assert "Методические указания" in page.html

        # Untrusted domain must NOT fall back to HTTP.
        untrusted_page = fetching.fetch_page(
            client, "https://untrusted.example.com/study/", settings, retries=1, allow_http_fallback=True
        )
        assert untrusted_page is None
    assert "http://untrusted.example.com/study/" not in seen


def test_admin_document_markers_and_pypdf_cmap_suppression():
    assert crawler_links.is_admin_document("https://files.mai.ru/фгос_09.03.01.pdf") is True
    assert crawler_links.is_admin_document(
        "https://mai.ru/upload/%D0%A3%D1%81%D1%82%D0%B0%D0%B2.pdf"
    ) is True
    assert crawler_links.is_admin_document("https://mai.ru/doc.pdf", "Образовательный стандарт ВО") is True
    assert crawler_links.is_admin_document("https://mai.ru/doc.pdf", "Тарифы на общежитие") is True
    assert crawler_links.is_admin_document("https://mai.ru/doc.pdf", "Приказ ректора") is True
    assert crawler_links.is_admin_document("https://mai.ru/doc.pdf", "Инструкция охрана труда") is True
    assert crawler_links.is_admin_document("https://mai.ru/doc.pdf", "Свидетельство об аккредитации") is True
    assert crawler_links.is_admin_document(
        "https://mai.ru/doc.pdf", "Сведения об образовательной организации"
    ) is True
    assert crawler_links.is_admin_document("https://files.mai.ru/lab1_sopromat.pdf", "Лабораторная работа 1") is False

    # Reload/verify logger level suppression in privacy & censor_gate.
    assert privacy is not None and censor_gate is not None
    assert logging.getLogger("pypdf._cmap").level == logging.ERROR


def test_department_cloud_links_extracted_and_ingested(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    html = (
        '<html><head><title>Кафедра 802</title></head><body>'
        '<a href="https://disk.yandex.ru/d/abc123">Методичка по теормеху</a>'
        '<a href="https://drive.google.com/file/d/xyz999/view">Задачник</a>'
        "</body></html>"
    )
    from bs4 import BeautifulSoup

    page = fetching.FetchedPage(
        url="https://institutes.mai.ru/engineering/staff-802/",
        final_url="https://institutes.mai.ru/engineering/staff-802/",
        status=200,
        headers={},
        content_type="text/html",
        html=html,
        soup=BeautifulSoup(html, "lxml"),
        title="Кафедра 802",
    )
    ingested_calls: list[dict] = []
    staged_file = tmp_path / "staging" / "book.pdf"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_bytes(b"%PDF-1.4\ntest content")

    from scraper.tg.cloud.base import CloudFile, DownloadedCloud

    monkeypatch.setattr(crawler_media, "_cr", lambda: crawler)
    monkeypatch.setattr(
        "scraper.tg.cloud.resolve",
        lambda _c, link, **_k: [CloudFile(host=link.host, url=link.url, filename_hint="book.pdf")],
    )

    def _fake_download(_c, cf, dest_dir, **_k):
        p = Path(dest_dir) / f"{cf.host}.pdf"
        p.write_bytes(b"%PDF-1.4\ntest")
        return DownloadedCloud(
            url=cf.url, filename="book.pdf", path=str(p), size=14, sha256="a" * 64 + cf.host[:1], md5="b" * 32, mime="application/pdf"
        )

    monkeypatch.setattr("scraper.tg.cloud.download", _fake_download)
    monkeypatch.setattr(crawler.repository, "find_existing_file", lambda *_a: False)
    monkeypatch.setattr(crawler.repository, "find_queue_by_sha", lambda *_a: False)
    monkeypatch.setattr(crawler.repository, "insert_queue_item", lambda payload: 101)
    monkeypatch.setattr(crawler.repository, "mark_item_ingested", lambda *_a: None)
    monkeypatch.setattr(
        crawler,
        "classify_material",
        lambda *_a, **_k: {
            "is_educational": True,
            "auto_approve": True,
            "confidence": 0.9,
            "canonical_subject": "Теоретическая механика",
            "db_type": "lecture",
            "material_type": "конспект",
            "clean_title": "Методичка по теормеху",
            "course": 2,
            "institute_number": 9,
            "teacher_name": "",
        },
    )
    monkeypatch.setattr(
        "scraper.pipeline.materials.ingest_file",
        lambda *_a, **kw: ingested_calls.append(kw) or {"material_id": 777},
    )

    ctx = SimpleNamespace(
        settings=settings,
        source={"id": 10},
        source_id=10,
        run_id=1,
        deadline=None,
        stats=crawler.RunStats(),
        matcher=None,
        ai=None,
        subject_map={"Теоретическая механика": 5},
        anonymize_student=False,
        ingested=0,
        resolve_institute_id=lambda _c: 9,
    )
    cnt = crawler_media._handle_page_cloud_links(ctx, page, "Теоретическая механика")
    assert cnt == 2
    assert len(ingested_calls) == 2


def test_nxdomain_auto_freeze_and_replacement_lookup(monkeypatch, tmp_path, caplog):
    settings = _settings(tmp_path)

    def _gaierror(*_a, **_k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _gaierror)
    with pytest.raises(ssrf.DnsResolutionError) as exc_info:
        ssrf.resolve_public_ips("kaf309.mai.ru", 443)
    assert exc_info.value.is_nxdomain is True

    state = {"failures": 0, "is_active": True, "frozen_reason": None, "replacements": [], "alerts": []}
    source = {
        "id": 309,
        "name": "Кафедра 309",
        "base_url": "https://kaf309.mai.ru/",
        "source_type": "department",
        "adapter_name": "universal",
        "allowed_domains": ["kaf309.mai.ru"],
        "max_pages": 5,
        "config_json": {"seed_urls": ["https://kaf309.mai.ru/"], "respect_robots": False},
    }

    class _DummyAdapter:
        name = "universal"
        config = dict(source["config_json"])

        def seed_urls(self):
            return ["https://kaf309.mai.ru/"]

        def should_follow(self, _u):
            return True

        def parse(self, p, md):
            return SimpleNamespace(teachers=[], reviews=[], article=None, files=[], links=[])

    class _DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(crawler, "create_adapter", lambda *_a, **_k: _DummyAdapter())
    monkeypatch.setattr(crawler, "make_client", lambda *_a, **_k: _DummyClient())
    monkeypatch.setattr(crawler.repository, "list_subjects", lambda: [])
    monkeypatch.setattr(crawler.repository, "department_ids_by_code", lambda: {})
    monkeypatch.setattr(crawler.repository, "institute_ids_by_number", lambda: {3: 3})
    monkeypatch.setattr(crawler.repository, "subject_institute_ids", lambda: {})
    monkeypatch.setattr(crawler.repository, "create_run", lambda *_a, **_k: 1)
    monkeypatch.setattr(crawler.repository, "get_page", lambda *_a: None)
    finish_calls: list[dict] = []
    monkeypatch.setattr(crawler.repository, "finish_run", lambda _rid, **kw: finish_calls.append(kw))
    monkeypatch.setattr(crawler.repository, "update_source_state", lambda *_a, **_k: None)

    def _fake_record_nx(_sid, host="", threshold=3):
        state["failures"] += 1
        frozen = state["failures"] >= threshold
        if frozen:
            state["is_active"] = False
            state["frozen_reason"] = "nxdomain_auto_frozen"
        return {
            "source_id": _sid,
            "consecutive_dns_failures": state["failures"],
            "frozen": frozen,
            "frozen_reason": state["frozen_reason"],
        }

    monkeypatch.setattr(crawler.repository, "record_source_nxdomain", _fake_record_nx)
    monkeypatch.setattr(
        crawler.repository,
        "reset_source_dns_failures",
        lambda _sid: state.__setitem__("failures", 0),
    )
    monkeypatch.setattr(
        crawler.repository,
        "upsert_replacement_web_source",
        lambda old, url, dept_code="": state["replacements"].append((old["id"], url, dept_code)) or 999,
    )
    monkeypatch.setattr(
        msd,
        "find_department_replacement_url",
        lambda code, _s, **_k: f"https://institutes.mai.ru/control/{code}/" if code == "309" else None,
    )

    caplog.set_level(logging.ERROR)
    for attempt in range(3):
        crawler.run_source(settings, source)
        if attempt < 2:
            assert state["is_active"] is True
    assert finish_calls[-1]["status"] == "failed"
    assert "nxdomain:" in (finish_calls[-1]["error_summary"] or "")
    assert state["failures"] == 3
    assert state["is_active"] is False
    assert state["frozen_reason"] == "nxdomain_auto_frozen"
    assert state["replacements"] == [(309, "https://institutes.mai.ru/control/309/", "309")]
    assert "ADMIN ALERT" in caplog.text

    # Reset consecutive_dns_failures on successful HTTP fetch.
    monkeypatch.setattr(
        crawler,
        "fetch_page",
        lambda *_a, **_k: fetching.FetchedPage(
            url="https://kaf309.mai.ru/",
            final_url="https://kaf309.mai.ru/",
            status=200,
            headers={},
            content_type="text/html",
            html="<html><title>OK</title><body>hi</body></html>",
            soup=None,
            title="OK",
        ),
    )
    monkeypatch.setattr(crawler, "extract_text", lambda _h: ("OK", "body"))
    monkeypatch.setattr(crawler.repository, "upsert_page", lambda **_k: None)
    crawler.run_source(settings, source)
    assert state["failures"] == 0


def test_mai_structure_discovery_and_sources_yaml_coverage(tmp_path):
    html_institutes = """
    <html><body>
      <a href="https://institutes.mai.ru/avia/">Институт №1 Авиационная техника</a>
      <a href="https://institutes.mai.ru/engines/">Институт №2 Двигатели</a>
      <a href="https://institutes.mai.ru/control/">Институт №3 СУИЭ</a>
      <a href="https://institutes.mai.ru/radioelectronics/">Институт №4</a>
      <a href="https://institutes.mai.ru/economics/">Институт №5</a>
      <a href="https://institutes.mai.ru/space/">Институт №6</a>
      <a href="https://institutes.mai.ru/robotics/">Институт №7</a>
      <a href="https://institutes.mai.ru/computing/">Институт №8</a>
      <a href="https://institutes.mai.ru/engineering/">Институт №9</a>
      <a href="https://institutes.mai.ru/foreign/">Институт №10</a>
      <a href="https://institutes.mai.ru/materials/">Институт №11</a>
      <a href="https://institutes.mai.ru/production/">Институт №12</a>
      <a href="https://institutes.mai.ru/advanced/">Передовая инженерная школа</a>
      <a href="https://institutes.mai.ru/quantum/">Институт №15 Квантовые технологии</a>
      <a href="https://mai904.ru/">Кафедра 904</a>
    </body></html>
    """
    parsed = msd.parse_institutes_html(html_institutes)
    nums = [item["institute_number"] for item in parsed]
    assert 13 not in nums  # Decision #1: no fake I13 hardcoded.
    assert set(range(1, 13)) <= set(nums)
    assert 14 in nums
    assert any(item["slug"] == "quantum" and not item["is_known"] for item in parsed)

    ext = msd.extract_external_department_sites(html_institutes)
    assert "https://mai904.ru/" in ext

    sitemap_locs = [
        "https://institutes.mai.ru/avia/101_book/",
        "https://institutes.mai.ru/robotics/files-703/",
        "https://institutes.mai.ru/control/307-library/",
        "https://institutes.mai.ru/engineering/staff-904/",
        "https://institutes.mai.ru/advanced/lab-1/",
    ]
    grouped = msd.classify_sitemap_urls(sitemap_locs)
    assert "https://institutes.mai.ru/avia/101_book/" in grouped["book_urls"]
    assert "https://institutes.mai.ru/robotics/files-703/" in grouped["files_urls"]
    assert "https://institutes.mai.ru/control/307-library/" in grouped["library_urls"]
    assert "https://institutes.mai.ru/engineering/staff-904/" in grouped["staff_urls"]
    assert "https://institutes.mai.ru/advanced/lab-1/" in grouped["edu_urls"]

    # Validate sources.yaml coverage (I1..I12 + I14 PISH + all required general departments).
    sources_path = Path(__file__).resolve().parents[1] / "seed" / "sources.yaml"
    data = yaml.safe_load(sources_path.read_text(encoding="utf-8"))
    sources = data["sources"]
    all_text = yaml.dump(sources, allow_unicode=True)
    for token in (
        "/advanced/",
        "mai904.ru",
        "801",
        "812",
        "804",
        "805",
        "806",
        "811",
        "813",
        "309",
        "310",
        "802",
        "902",
        "517",
        "518",
        "staff-i11",
        "staff-i15",
        "101_book",
        "201_book",
        "305_books",
        "408_book",
        "610_book",
        "files-703",
        "902_book",
    ):
        assert token in all_text, f"В sources.yaml не хватает {token}"
