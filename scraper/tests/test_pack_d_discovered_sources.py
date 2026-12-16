"""Пакет D: единая очередь находок `discovered_sources` (офлайн + опционально БД)."""
import sqlalchemy
import pytest

from scraper import discovery, repository
from scraper.db import session


def _db_available() -> bool:
    try:
        with session() as db:
            db.execute(sqlalchemy.text("SELECT 1 FROM discovered_sources LIMIT 1"))
        return True
    except Exception:  # noqa: BLE001 — в CI без Postgres тесты БД пропускаются
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="PostgreSQL недоступен")


# --- Чистые функции ------------------------------------------------------------


def test_normalize_identifier_by_type() -> None:
    assert discovery.normalize_identifier("telegram", "@Mai_Labs") == "@mai_labs"
    assert discovery.normalize_identifier("telegram", "t.me/Mai_Labs") == "@mai_labs"
    assert discovery.normalize_identifier("telegram", "-1003505936948") == "-1003505936948"
    assert discovery.normalize_identifier("telegram", "t.me/+invite") == ""
    assert discovery.normalize_identifier("github", "Owner/Repo") == "owner/repo"
    assert discovery.normalize_identifier("github", "https://github.com/Owner/Repo") == "owner/repo"
    site = discovery.normalize_identifier("website", "https://Example.ru/study/?utm_source=x")
    assert site == "https://example.ru/study"
    assert discovery.normalize_identifier("website", "not a url") == ""


def test_markers_and_scoring() -> None:
    assert discovery.has_mai_markers("Конспект по матану М8О-101БВ")
    assert not discovery.has_mai_markers("Новости шоу-бизнеса")
    assert "маи" in discovery.marker_hits("Канал МАИ, лабы и билеты")
    low = discovery.score_candidate("website", title="random", description="nothing")
    high = discovery.score_candidate(
        "github", title="mai-labs", description="МАИ лабораторные М8О", files_count=12
    )
    assert 0 <= low < high <= 100


def test_propose_candidate_dedupe_blacklist_and_approved(monkeypatch) -> None:
    store: dict[str, dict] = {}

    def fake_get(identifier):
        return store.get(identifier)

    def fake_insert(payload):
        existing = store.get(payload["identifier"])
        if existing and existing["status"] != "candidate":
            return int(existing["id"]), False
        created = existing is None
        item_id = existing["id"] if existing else len(store) + 1
        store[payload["identifier"]] = {
            "id": item_id,
            "identifier": payload["identifier"],
            "status": "candidate",
            "score": payload["score"],
        }
        return item_id, created

    monkeypatch.setattr(repository, "get_discovered_source", fake_get)
    monkeypatch.setattr(repository, "insert_discovered_source", fake_insert)

    first = discovery.propose_candidate(
        "telegram", "@mai_labs", title="МАИ лабы", discovered_from="tg:snowball"
    )
    assert first["status"] == "created" and first["identifier"] == "@mai_labs"
    again = discovery.propose_candidate("telegram", "t.me/MAI_LABS", title="МАИ лабы")
    assert again["status"] == "updated" and again["id"] == first["id"]
    assert len(store) == 1, "дедуп по нормализованному identifier"

    store["@mai_labs"]["status"] = "rejected"
    blocked = discovery.propose_candidate("telegram", "@mai_labs")
    assert blocked["status"] == "blacklisted"
    assert len(store) == 1

    store["owner/repo"] = {"id": 9, "identifier": "owner/repo", "status": "approved", "score": 80}
    assert discovery.propose_candidate("github", "Owner/Repo")["status"] == "approved"

    assert discovery.propose_candidate("telegram", "t.me/+invite")["status"] == "invalid"
    dry = discovery.propose_candidate("website", "https://example.ru/materials", dry_run=True)
    assert dry["status"] == "dry_run" and dry["score"] > 0


# --- Живая БД (в контейнере; в CI пропускается) --------------------------------


@requires_db
def test_discovered_sources_db_lifecycle() -> None:
    identifier = "@pack_d_test_channel"
    try:
        item_id, created = repository.insert_discovered_source(
            {
                "source_type": "telegram",
                "identifier": identifier,
                "title": "МАИ тест",
                "url": "https://t.me/pack_d_test_channel",
                "discovered_from": "pytest",
                "preview_meta": {"files": 2, "matched_markers": ["маи"]},
                "score": 55,
            }
        )
        assert item_id > 0
        # Дедуп по identifier: второй insert обновляет того же кандидата.
        same_id, created_again = repository.insert_discovered_source(
            {
                "source_type": "telegram",
                "identifier": identifier,
                "title": "МАИ тест 2",
                "discovered_from": "pytest",
                "preview_meta": {"files": 3},
                "score": 70,
            }
        )
        assert same_id == item_id
        assert created_again is False
        row = repository.get_discovered_source(identifier)
        assert row is not None and row["status"] == "candidate"
        assert int(row["score"]) >= 55

        decided = repository.decide_discovered_source(item_id, "rejected", "pytest")
        assert decided is not None and decided["status"] == "rejected"
        assert identifier in repository.discovered_identifiers_by_status("rejected")

        # rejected — постоянный чёрный список: кандидат повторно не создаётся.
        again_id, created_blocked = repository.insert_discovered_source(
            {"source_type": "telegram", "identifier": identifier, "score": 99}
        )
        assert again_id == item_id and created_blocked is False
        assert repository.get_discovered_source(identifier)["status"] == "rejected"

        proposed = discovery.propose_candidate("telegram", identifier)
        assert proposed["status"] == "blacklisted"
    finally:
        with session() as db:
            db.execute(
                sqlalchemy.text("DELETE FROM discovered_sources WHERE identifier = :i"),
                {"i": identifier},
            )


@requires_db
def test_find_queue_by_unique_id_db() -> None:
    assert repository.find_queue_by_unique_id("") is False
    assert repository.find_queue_by_unique_id("pack-d-nonexistent-unique-id") is False


def test_snowball_channels_filters_known_blacklisted_and_noise(monkeypatch) -> None:
    proposed: list[dict] = []

    def fake_propose(kind, identifier, **kwargs):
        proposed.append({"kind": kind, "identifier": identifier, **kwargs})
        return {"status": "created", "identifier": identifier}

    monkeypatch.setattr(discovery, "propose_candidate", fake_propose)
    text = (
        "Конспекты и лабы МАИ: @mai_new_channel и t.me/mai_known, "
        "ещё @mai_blocked и @meme_news_channel. Инвайт t.me/+secret ignored."
    )
    results = discovery.scan_text_for_channels(
        text,
        title="Канал про учёбу",
        about="МАИ, лабораторные и билеты",
        known=["@mai_known"],
        blacklisted=["@mai_blocked"],
    )
    identifiers = {item["identifier"] for item in results}
    assert "@mai_new_channel" in identifiers
    assert "@mai_known" not in identifiers
    assert "@mai_blocked" not in identifiers
    # без маркеров МАИ/учёбы кандидаты не создаются
    assert discovery.scan_text_for_channels("@some_channel", title="Новости") == []
    # спам-заголовок отсекается
    assert (
        discovery.scan_text_for_channels(
            "@casino_chan МАИ лабы", title="Казино и ставки", about="МАИ"
        )
        == []
    )

