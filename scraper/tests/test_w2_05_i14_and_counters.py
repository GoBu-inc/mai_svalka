"""Тесты скрапера для Пакета W2-05: И14 (ПИШ), М14О, proposed_count, tg_sources_active."""
from __future__ import annotations

from unittest.mock import patch

from scraper import crawler, discovery, scheduler, tg_discovery


def test_crawler_default_institute_id_splits_pk_and_number() -> None:
    fake_map = {**{i: i for i in range(1, 13)}, 14: 13}
    with patch.object(crawler.repository, "institute_ids_by_number", return_value=fake_map):
        # PK default_institute_id=13 валиден (И14)
        assert crawler._default_institute_id({"default_institute_id": 13, "config_json": {}}) == 13
        # Номер config_json.default_institute=14 -> PK 13
        assert crawler._default_institute_id({"config_json": {"default_institute": 14}}) == 13
        # Несуществующий номер 13 -> None
        assert crawler._default_institute_id({"config_json": {"default_institute": 13}}) is None
        # Несуществующий PK 99 -> None
        assert crawler._default_institute_id({"default_institute_id": 99, "config_json": {}}) is None
        # Обычные 1..12 работают
        assert crawler._default_institute_id({"config_json": {"default_institute": 8}}) == 8


def test_group_code_regex_accepts_m14o_rejects_m13o_m15o() -> None:
    for rx in (tg_discovery._MAI_STRONG_RE, discovery._GROUP_CODE_RE):
        assert rx.search("М14О-101Б-26") is not None
        assert rx.search("M14O-201M-25") is not None
        assert rx.search("М8О-201БВ-25") is not None
        assert rx.search("М1О-101Б-26") is not None
        assert rx.search("М13О-101Б-26") is None
        assert rx.search("М15О-101Б-26") is None


def test_scheduler_tg_sources_active_uses_configured_count(tmp_path) -> None:
    seed_yaml = tmp_path / "tg_channels.yaml"
    seed_yaml.write_text(
        "channels:\n"
        "  - username: mai_one\n    status: approved\n"
        "  - username: mai_two\n    status: approved\n"
        "  - username: mai_pending\n    status: pending\n",
        encoding="utf-8",
    )
    chats_txt = tmp_path / "tg_chats.txt"
    chats_txt.write_text("# comment\n@mai_three\nmai_one\n", encoding="utf-8")

    class _FakeSettings:
        tg_channels_seed = str(seed_yaml)
        tg_chats_file = str(chats_txt)

    cnt = scheduler._configured_tg_channels_count(_FakeSettings())
    assert cnt == 3, f"Expected 3 unique active TG channels, got {cnt}"


def test_proposed_count_counts_only_created() -> None:
    # Проверяем формулу в исходниках tg_discovery / tg_discovery_pkg / discovery / web_discovery
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "scraper"
    tg_src = "\n".join(
        [
            (root / "tg_discovery.py").read_text(encoding="utf-8"),
            *(p.read_text(encoding="utf-8") for p in sorted((root / "tg_discovery_pkg").glob("*.py"))),
        ]
    )
    assert 'get("status") == "created"' in tg_src, "tg_discovery must count only created candidates"
    for fname in ("discovery.py", "web_discovery.py"):
        src = (root / fname).read_text(encoding="utf-8")
        assert 'get("status") == "created"' in src, f"{fname} must count only created candidates"

