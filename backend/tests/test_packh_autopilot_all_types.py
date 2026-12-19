"""Пакет H: автопилот источников для ВСЕХ типов (`github`, `telegram`, `website`, `cloud_folder`).

Запуск: `docker compose exec -T backend python -m tests.test_packh_autopilot_all_types`

Юнит-часть не ходит в сеть и не вызывает DeepSeek (LLM строго на моках).
Живая часть сама создаёт временные источники/кандидатов/очередь и убирает их.
"""
from __future__ import annotations

import asyncio
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select, text

from app.db import SessionLocal
from app.models_knowledge import DiscoveredSource, WebSource
from app.services import discovery_autopilot, source_commands

MARK = "packh"


def _candidate(source_type: str, identifier: str, **preview) -> SimpleNamespace:
    title = preview.pop("title", identifier)
    return SimpleNamespace(
        id=1,
        source_type=source_type,
        identifier=identifier,
        title=title,
        url=preview.pop("url", ""),
        score=preview.pop("score", 60),
        preview_meta=preview,
    )


def _stub_fake_test_dns():
    """Мок DNS только для выдуманных `.example`/`site-xyz.ru` доменов офлайн-тестов."""
    orig = source_commands.resolve_public_ips

    def _resolve(host: str, port: int | None = None) -> tuple[str, ...]:
        lower = str(host or "").strip().rstrip(".").lower()
        if lower.endswith(".example") or lower == "site-xyz.ru":
            return ("93.184.215.14",)
        return orig(host, port)

    return orig, _resolve


def test_evaluate_all_types_offline() -> None:
    orig_resolve, fake_resolve = _stub_fake_test_dns()
    source_commands.resolve_public_ips = fake_resolve  # type: ignore[assignment]
    try:
        # github: строгие маркеры + учебные слова + размер → auto:high_confidence.
        gh = _candidate(
            "github",
            "student/MAI-M8O-labs",
            title="student/MAI-M8O-labs",
            description="Лабораторные работы МАИ, 8 институт",
            size_kb=120,
            score=71,
        )
        verdict = discovery_autopilot.evaluate_candidate(gh, allow_ai=False)
        assert verdict["decision"] == "approve"
        assert verdict["decided_by"] == "auto:high_confidence"

        # telegram: сильное evidence + файлы → approve; спам → reject.
        tg = _candidate(
            "telegram",
            "@mai_notes_labs",
            title="МАИ — конспекты и лабы",
            description="Конспекты лекций, лабораторные и билеты МАИ (М8О)",
            matched_markers=["маи", "м8о", "лабораторная", "лекции", "билеты"],
            files=2,
            sample_files=["Лекция_3.pdf", "Лабы_2.pdf"],
            evidence="strong",
            score=70,
        )
        verdict = discovery_autopilot.evaluate_candidate(tg, allow_ai=False)
        assert verdict["decision"] == "approve"
        assert verdict["decided_by"] == "auto:high_confidence"
        tg_spam = _candidate(
            "telegram",
            "@casino_mai",
            title="Казино и ставки МАИ",
            description="казино ставки крипт",
            files=0,
            score=40,
        )
        assert discovery_autopilot.evaluate_candidate(tg_spam, allow_ai=False)["decision"] == "reject"
        tg_border = _candidate(
            "telegram",
            "@mai_border",
            title="МАИ лекции",
            description="лекции и семинары МАИ",
            files=1,
            evidence="weak",
            score=45,
        )
        verdict = discovery_autopilot.evaluate_candidate(tg_border, allow_ai=False)
        assert verdict["decision"] == "approve"
        assert verdict["decided_by"] in {"auto:high_confidence", "auto:borderline_heuristic"}

        # website: SSRF-адрес отклоняется без сети; учебный сайт идёт на HTTP-проверку.
        bad_site = _candidate(
            "website",
            "http://127.0.0.1/admin",
            title="сайт МАИ",
            url="http://127.0.0.1/admin",
            matched_markers=["маи"],
            score=70,
        )
        verdict = discovery_autopilot.evaluate_candidate(bad_site, allow_ai=False)
        assert verdict["decision"] == "reject" and "ssrf" in verdict["reason"]
        site = _candidate(
            "website",
            "https://mai-notes.example/study",
            title="Конспекты МАИ — лабораторные",
            url="https://mai-notes.example/study",
            description="МАИ: конспекты лекций и лабораторные работы",
            matched_markers=["маи", "конспект", "лабораторная"],
            score=60,
        )
        verdict = discovery_autopilot.evaluate_candidate(site, allow_ai=False)
        assert verdict["decision"] == "check_http"
        site_no_markers = _candidate(
            "website",
            "https://site-xyz.ru/page",
            title="Просто страница",
            url="https://site-xyz.ru/page",
            score=60,
        )
        assert (
            discovery_autopilot.evaluate_candidate(site_no_markers, allow_ai=False)["decision"]
            == "reject"
        )

        # cloud_folder: папка Я.Диска с файлами и маркерами МАИ → approve.
        cloud = _candidate(
            "cloud_folder",
            "https://disk.yandex.ru/d/PackhFake",
            title="МАИ конспекты",
            url="https://disk.yandex.ru/d/PackhFake",
            description="Публичная папка Я.Диска: МАИ конспекты",
            matched_markers=["маи", "конспект", "билеты"],
            files=3,
            sample_files=["Лекция 1.pdf", "Лабы 2.pdf", "Билеты.pdf"],
            folder_paths=["/МАИ/1 курс"],
            score=65,
        )
        verdict = discovery_autopilot.evaluate_candidate(cloud, allow_ai=False)
        assert verdict["decision"] == "approve"
        assert verdict["decided_by"] == "auto:high_confidence"
        cloud_ssrf = _candidate(
            "cloud_folder",
            "http://10.0.0.5/d/abc",
            title="МАИ папка",
            url="http://10.0.0.5/d/abc",
            matched_markers=["маи"],
            files=3,
            score=70,
        )
        verdict = discovery_autopilot.evaluate_candidate(cloud_ssrf, allow_ai=False)
        assert verdict["decision"] == "reject" and "ssrf" in verdict["reason"]
    finally:
        source_commands.resolve_public_ips = orig_resolve  # type: ignore[assignment]


def test_disable_auto_source_all_types_offline(tmp_path) -> None:
    # github: репозиторий убирается из seed_repos источника github_mai.
    item = SimpleNamespace(
        id=1,
        source_type="github",
        identifier="owner/mai-bad",
        status="approved",
        decided_by="auto:high_confidence",
        decided_at=None,
    )
    source = SimpleNamespace(
        id=2, config_json={"seed_repos": ["owner/mai-bad", "a/b"]}, is_active=True
    )
    detail = asyncio.run(
        discovery_autopilot._disable_auto_source(SimpleNamespace(), item, source)
    )
    assert detail["removed_repo"] == "owner/mai-bad"
    assert source.config_json["seed_repos"] == ["a/b"]
    assert item.status == "rejected" and item.decided_by == "auto:post_check_failed"

    # website / cloud_folder: источник деактивируется.
    for kind in ("website", "cloud_folder"):
        item = SimpleNamespace(
            id=3,
            source_type=kind,
            identifier="https://x.example/1",
            status="approved",
            decided_by="auto:high_confidence",
            decided_at=None,
        )
        source = SimpleNamespace(id=4, is_active=True, config_json={})
        asyncio.run(
            discovery_autopilot._disable_auto_source(SimpleNamespace(), item, source)
        )
        assert source.is_active is False
        assert item.status == "rejected"

    # telegram: `@handle` вырезается из YAML (изолированный каталог).
    yaml_path = tmp_path / "tg_channels.yaml"
    yaml_path.write_text(
        'seeds: []\napproved:\n  - "@mai_bad_tg"\n  - "@mai_good"\n', encoding="utf-8"
    )
    original_tg_path = source_commands.tg_channels_path
    try:
        source_commands.tg_channels_path = lambda base=None: yaml_path  # type: ignore[assignment]
        item = SimpleNamespace(
            id=5,
            source_type="telegram",
            identifier="@mai_bad_tg",
            status="approved",
            decided_by="auto:high_confidence",
            decided_at=None,
        )
        source = SimpleNamespace(id=6, is_active=False, chat_ref="@mai_bad_tg")
        detail = asyncio.run(
            discovery_autopilot._disable_auto_source(SimpleNamespace(), item, source)
        )
        assert detail["removed_from_yaml"] is True
        text_after = yaml_path.read_text(encoding="utf-8")
        assert "@mai_bad_tg" not in text_after
        assert "@mai_good" in text_after
    finally:
        source_commands.tg_channels_path = original_tg_path  # type: ignore[assignment]


def test_approve_telegram_writes_yaml(tmp_path) -> None:
    original_enqueue = source_commands.enqueue_sync_request

    async def fake_enqueue(_job):
        return True

    source_commands.enqueue_sync_request = fake_enqueue  # type: ignore[assignment]
    try:
        result = asyncio.run(
            source_commands.add_tg_source("@packh_tg_channel", base_dir=tmp_path)
        )
    finally:
        source_commands.enqueue_sync_request = original_enqueue  # type: ignore[assignment]
    assert result["ok"] is True
    yaml_text = (tmp_path / "seed" / "tg_channels.yaml").read_text(encoding="utf-8")
    assert "@packh_tg_channel" in yaml_text
    assert "approved:" in yaml_text


async def _insert_run(db, source_id: int) -> int:
    row = await db.execute(
        text(
            "INSERT INTO crawl_runs (source_id, trigger, status) "
            "VALUES (:s, 'schedule', 'ok') RETURNING id"
        ),
        {"s": int(source_id)},
    )
    return int(row.scalar_one())


async def _insert_queue(db, source_id: int, url: str) -> int:
    row = await db.execute(
        text(
            "INSERT INTO scraped_items_queue (source_id, item_kind, url, title, "
            "moderation_status, moderation_note) VALUES (:s, 'material', :u, :t, "
            "'rejected', 'pytest') RETURNING id"
        ),
        {"s": int(source_id), "u": url[:1000], "t": "QA-PackH test"},
    )
    return int(row.scalar_one())


async def _live_scenario() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    created_sources: list[int] = []
    created_discovered: list[int] = []
    created_queue: list[int] = []
    created_runs: list[int] = []
    suffix = uuid.uuid4().hex[:8]
    tg_handle = f"@{MARK}_tg_{suffix}"
    site_host = f"{MARK}-{suffix}.example"
    site_url = f"https://{site_host}/study"
    cloud_url = f"https://disk.yandex.ru/d/{MARK}{suffix}"
    gh_repo = f"{MARK}-none/{suffix}-mai-empty"
    approve_cloud_url = f"https://disk.yandex.ru/d/{MARK}appr{suffix}"
    approve_site_url = f"https://{MARK}-appr-{suffix}.example/materials"
    orig_enqueue = source_commands.enqueue_sync_request
    orig_resolve, fake_resolve = _stub_fake_test_dns()

    async def fake_enqueue(_job):
        return False

    try:
        source_commands.resolve_public_ips = fake_resolve  # type: ignore[assignment]
        async with SessionLocal() as db:
            tg_source = WebSource(
                name=f"TG: {tg_handle}"[:200],
                base_url=f"https://t.me/{tg_handle.lstrip('@')}",
                source_type="telegram",
                adapter_name="telethon",
                crawl_interval_hours=168,
                max_pages=1,
                allowed_domains=[],
                config_json={"tg_mai_harvester": True},
                is_active=False,
                chat_ref=tg_handle,
                history_limit=100,
            )
            db.add(tg_source)
            await db.flush()
            created_sources.append(int(tg_source.id))
            tg_item = DiscoveredSource(
                source_type="telegram",
                identifier=tg_handle,
                title=f"МАИ тест {MARK}",
                url=f"https://t.me/{tg_handle.lstrip('@')}",
                discovered_from="pytest",
                preview_meta={"files": 1, "matched_markers": ["маи"], "evidence": "strong"},
                score=65,
                status="approved",
                decided_by="auto:high_confidence",
            )
            db.add(tg_item)
            await db.flush()
            created_discovered.append(int(tg_item.id))
            for idx in range(3):
                created_queue.append(
                    await _insert_queue(db, tg_source.id, f"https://t.me/{MARK}_tg/{idx}")
                )

            site_source = WebSource(
                name=f"Сайт: {site_host}"[:200],
                base_url=f"https://{site_host}/",
                source_type="edu_archive",
                adapter_name="universal",
                crawl_interval_hours=24,
                max_pages=10,
                allowed_domains=[site_host],
                config_json={"seed_urls": [site_url], "max_depth": 1},
                is_active=True,
            )
            db.add(site_source)
            await db.flush()
            created_sources.append(int(site_source.id))
            site_item = DiscoveredSource(
                source_type="website",
                identifier=site_url,
                title=f"Конспекты МАИ {MARK}",
                url=site_url,
                discovered_from="pytest",
                preview_meta={"matched_markers": ["маи"], "description": "конспекты МАИ"},
                score=60,
                status="approved",
                decided_by="auto:high_confidence",
            )
            db.add(site_item)
            await db.flush()
            created_discovered.append(int(site_item.id))
            for _ in range(2):
                created_runs.append(await _insert_run(db, site_source.id))
                created_queue.append(await _insert_queue(db, site_source.id, site_url))

            cloud_source = WebSource(
                name=f"Я.Диск: {cloud_url}"[:200],
                base_url=cloud_url,
                source_type="edu_archive",
                adapter_name="yandex_disk",
                crawl_interval_hours=24,
                max_pages=1,
                allowed_domains=["disk.yandex.ru"],
                config_json={"max_depth": 4, "max_files": 40, "max_files_per_run": 5},
                is_active=True,
            )
            db.add(cloud_source)
            await db.flush()
            created_sources.append(int(cloud_source.id))
            cloud_item = DiscoveredSource(
                source_type="cloud_folder",
                identifier=cloud_url.lower(),
                title=f"МАИ конспекты {MARK}",
                url=cloud_url,
                discovered_from="pytest",
                preview_meta={
                    "files": 2,
                    "matched_markers": ["маи", "конспект"],
                    "sample_files": ["Лекция 1.pdf"],
                },
                score=62,
                status="approved",
                decided_by="auto:high_confidence",
            )
            db.add(cloud_item)
            await db.flush()
            created_discovered.append(int(cloud_item.id))
            for _ in range(2):
                created_runs.append(await _insert_run(db, cloud_source.id))
                created_queue.append(await _insert_queue(db, cloud_source.id, cloud_url))

            gh_item = DiscoveredSource(
                source_type="github",
                identifier=gh_repo,
                title=gh_repo,
                url=f"https://github.com/{gh_repo}",
                discovered_from="pytest",
                preview_meta={"size_kb": 50, "matched_markers": ["маи"]},
                score=60,
                status="approved",
                decided_by="auto:high_confidence",
            )
            db.add(gh_item)
            await db.flush()
            created_discovered.append(int(gh_item.id))
            await db.commit()

            # `_find_web_source`: точное сопоставление (папки Я.Диска не путаются).
            found_cloud = await discovery_autopilot._find_web_source(db, cloud_item)
            found_site = await discovery_autopilot._find_web_source(db, site_item)
            found_tg = await discovery_autopilot._find_web_source(db, tg_item)
            checks["find_cloud_exact"] = (
                found_cloud is not None and int(found_cloud.id) == int(cloud_source.id)
            )
            checks["find_site_exact"] = (
                found_site is not None and int(found_site.id) == int(site_source.id)
            )
            checks["find_tg_exact"] = (
                found_tg is not None and int(found_tg.id) == int(tg_source.id)
            )

            dry = await discovery_autopilot.post_check_auto_sources(db, dry_run=True, limit=500)
            verdicts = {int(entry["id"]): entry for entry in dry["items"]}
            checks["dry_telegram_fail"] = verdicts[int(tg_item.id)]["verdict"] == "fail"
            checks["dry_website_fail"] = verdicts[int(site_item.id)]["verdict"] == "fail"
            checks["dry_cloud_fail"] = verdicts[int(cloud_item.id)]["verdict"] == "fail"
            checks["dry_github_wait"] = verdicts[int(gh_item.id)]["verdict"] == "wait"

            applied = await discovery_autopilot.post_check_auto_sources(db, dry_run=False, limit=500)
            checks["apply_disabled_at_least_3"] = int(applied["disabled"]) >= 3
            for label, item_id in (
                ("telegram", int(tg_item.id)),
                ("website", int(site_item.id)),
                ("cloud", int(cloud_item.id)),
            ):
                row = (
                    await db.execute(
                        select(DiscoveredSource).where(DiscoveredSource.id == item_id)
                    )
                ).scalar_one()
                checks[f"disabled_{label}_rejected"] = (
                    row.status == "rejected" and row.decided_by == "auto:post_check_failed"
                )
            for label, source_id in (
                ("website", int(site_source.id)),
                ("cloud", int(cloud_source.id)),
            ):
                row = (
                    await db.execute(select(WebSource).where(WebSource.id == source_id))
                ).scalar_one()
                checks[f"disabled_{label}_source_inactive"] = row.is_active is False
            gh_after = (
                await db.execute(
                    select(DiscoveredSource).where(DiscoveredSource.id == int(gh_item.id))
                )
            ).scalar_one()
            checks["github_stays_approved"] = gh_after.status == "approved"

            # approve_discovered_source: cloud_folder → адаптер `yandex_disk`,
            # website → universal-сайт; оба сразу активны и попадают в `due_sources`.
            source_commands.enqueue_sync_request = fake_enqueue  # type: ignore[assignment]
            cloud_result = await source_commands.approve_discovered_source(
                db,
                SimpleNamespace(
                    source_type="cloud_folder",
                    identifier=approve_cloud_url.lower(),
                    url=approve_cloud_url,
                ),
            )
            checks["approve_cloud_ok"] = bool(cloud_result.get("ok"))
            cloud_row = (
                await db.execute(
                    select(WebSource).where(WebSource.id == int(cloud_result.get("source_id") or 0))
                )
            ).scalar_one_or_none()
            if cloud_row is not None:
                created_sources.append(int(cloud_row.id))
            checks["approve_cloud_uses_yandex_adapter"] = (
                cloud_row is not None
                and cloud_row.adapter_name == "yandex_disk"
                and cloud_row.is_active is True
                and cloud_row.run_requested_at is not None
            )
            site_result = await source_commands.approve_discovered_source(
                db,
                SimpleNamespace(
                    source_type="website",
                    identifier=approve_site_url,
                    url=approve_site_url,
                ),
            )
            checks["approve_website_ok"] = bool(site_result.get("ok"))
            site_row = (
                await db.execute(
                    select(WebSource).where(WebSource.id == int(site_result.get("source_id") or 0))
                )
            ).scalar_one_or_none()
            if site_row is not None:
                created_sources.append(int(site_row.id))
            checks["approve_website_active_universal"] = (
                site_row is not None
                and site_row.adapter_name == "universal"
                and site_row.is_active is True
                and approve_site_url in ((site_row.config_json or {}).get("seed_urls") or [])
            )
    finally:
        source_commands.resolve_public_ips = orig_resolve  # type: ignore[assignment]
        source_commands.enqueue_sync_request = orig_enqueue  # type: ignore[assignment]
        async with SessionLocal() as db:
            for table, ids in (
                ("scraped_items_queue", created_queue),
                ("crawl_runs", created_runs),
                ("discovered_sources", created_discovered),
                ("web_sources", created_sources),
            ):
                for item_id in ids:
                    await db.execute(
                        text(f"DELETE FROM {table} WHERE id = :id"), {"id": int(item_id)}
                    )
            await db.commit()
    return checks


def test_autopilot_and_post_check_all_types_live() -> None:
    checks = asyncio.run(_live_scenario())
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, f"автопилот всех типов: {failed} {checks}"


CHECKS = [
    ("evaluate_all_types_offline", test_evaluate_all_types_offline),
    ("disable_auto_source_all_types_offline", lambda: test_disable_auto_source_all_types_offline(Path(tempfile.mkdtemp()))),
    ("approve_telegram_writes_yaml", lambda: test_approve_telegram_writes_yaml(Path(tempfile.mkdtemp()))),
    ("autopilot_and_post_check_all_types_live", test_autopilot_and_post_check_all_types_live),
]


def main() -> int:
    failed = 0
    for name, check in CHECKS:
        try:
            check()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"OK   {name}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())




