"""Синхронизаторы структуры расписания МАИ."""
from __future__ import annotations

import gc
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ... import repository
from ...logging_setup import get_logger
from ...settings import Settings
from .client import GROUP_FIRST_BACKOFF, GROUP_FIRST_BLOCK_ROUNDS, ScheduleBlocked, ScheduleClient
from .models import (
    BASE_URL,
    DEFAULT_GROUP_CHECKPOINT,
    DEFAULT_GROUP_LOG,
    DEFAULT_WEEK_CHECKPOINT,
    STATE_DIR,
    GroupCode,
    Pair,
    SyncStats,
    _format_duration,
    _group_payload,
    _load_group_checkpoint,
    _load_week_checkpoint,
    _save_group_checkpoint,
    _save_week_checkpoint,
    append_group_log,
    format_group_progress,
    parse_group_code,
    squash,
)
from .parser import FALLBACK_WEEK, PROBE_WEEK, parse_schedule_page, pick_probe_weeks, weeks_from_page

logger = get_logger("mai_schedule_structure")


def _facade_attr(name: str, default: Any) -> Any:
    """Lazy lookup через фасад `mai_schedule_structure` для monkeypatch-тестов."""
    facade = sys.modules.get("scraper.adapters.mai_schedule_structure")
    return getattr(facade, name, default) if facade is not None else default


def _resolve_subject(
    name: str, cache: dict[str, tuple[int | None, bool]], stats: SyncStats
) -> int | None:
    repo = _facade_attr("repository", repository)
    key = squash(name).lower()
    cached = cache.get(key)
    if cached is None:
        cached = repo.upsert_schedule_subject(name)
        cache[key] = cached
        if cached[1]:
            stats.subjects_created += 1
    return cached[0]


def _resolve_teacher(
    name: str | None,
    guid: str | None,
    cache: dict[tuple[str | None, str | None], tuple[int | None, str]],
    stats: SyncStats,
) -> int | None:
    if not name and not guid:
        return None
    repo = _facade_attr("repository", repository)
    key = (guid, squash(name) or None)
    cached = cache.get(key)
    if cached is None:
        official_url = f"{BASE_URL}ppc.php?guid={guid}" if guid else None
        cached = repo.resolve_schedule_teacher(
            full_name=name or "", guid=guid, official_url=official_url
        )
        cache[key] = cached
        status = cached[1]
        if status == "created":
            stats.teachers_created += 1
        elif status == "guid":
            stats.teachers_guid += 1
        elif status == "matched":
            stats.teachers_matched += 1
        elif status == "ambiguous":
            stats.teachers_ambiguous += 1
    return cached[0]


def _group_links(
    pairs: list[Pair],
    subject_cache: dict[str, tuple[int | None, bool]],
    teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]],
    stats: SyncStats,
) -> list[dict]:
    """Агрегировать пары в связи «предмет ↔ преподаватель ↔ типы занятий»."""
    aggregated: dict[tuple[str, str | None, str | None], set[str]] = {}
    for pair in pairs:
        aggregated.setdefault((pair.subject, pair.teacher_guid, pair.teacher_name), set()).add(
            pair.lesson_type
        )
    links: list[dict] = []
    for (subject_name, guid, name), types in aggregated.items():
        sid = _resolve_subject(subject_name, subject_cache, stats)
        if sid is None:
            continue
        links.append(
            {
                "subject_id": sid,
                "teacher_id": _resolve_teacher(name, guid, teacher_cache, stats),
                "lesson_types": sorted(types),
            }
        )
    return links


class ScheduleStructureSyncer:
    """Координатор синхронизации структуры расписания МАИ в БД."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.subject_cache: dict[str, tuple[int | None, bool]] = {}
        self.teacher_cache: dict[tuple[str | None, str | None], tuple[int | None, str]] = {}

    def sync_structure(
        self,
        *,
        limit_groups: int = 0,
        institutes: set[int] | None = None,
        delay: tuple[float, float] = (0.6, 1.0),
        dry_run: bool = False,
        skip_synced: bool = False,
    ) -> dict:
        stats = SyncStats()
        repo = _facade_attr("repository", repository)
        client_cls = _facade_attr("ScheduleClient", ScheduleClient)
        parse_page = _facade_attr("parse_schedule_page", parse_schedule_page)
        parse_code = _facade_attr("parse_group_code", parse_group_code)
        get_weeks = _facade_attr("weeks_from_page", weeks_from_page)
        pick_weeks = _facade_attr("pick_probe_weeks", pick_probe_weeks)

        institute_ids = repo.institute_ids_by_number()
        with client_cls(self.settings, delay=delay) as client:
            departments = client.departments()
            stats.departments = len(departments)
            collected: dict[str, GroupCode] = {}
            for value, number in departments:
                if number is None:
                    logger.info("skipped_branch: %s", value)
                    stats.groups_skipped += 1
                    continue
                if institutes and number not in institutes:
                    continue
                parsed = 0
                for code in client.group_codes(value):
                    group = parse_code(code, number)
                    if group is None:
                        stats.anomalies.append(f"skip_code:{code}")
                        stats.groups_skipped += 1
                        continue
                    if group.institute_number not in institute_ids:
                        stats.anomalies.append(f"skip_institute:{group.code}")
                        stats.groups_skipped += 1
                        continue
                    collected.setdefault(group.code, group)
                    parsed += 1
                logger.info("Институт №%s: групп %d", number, parsed)

            groups = list(collected.values())
            if skip_synced:
                done = repo.scheduled_group_codes()
                groups = [group for group in groups if group.code not in done]
                logger.info("skip-synced: уже залито %d групп, осталось %d", len(done), len(groups))
            if limit_groups and limit_groups > 0:
                groups = groups[:limit_groups]
            stats.groups_found = len(groups)

            for index, group in enumerate(groups, start=1):
                if group.anomaly:
                    stats.anomalies.append(group.anomaly)
                try:
                    client.warm(group.code)
                    probe_html = client.week(group.code, PROBE_WEEK)
                    pairs = parse_page(probe_html)
                    second = pick_weeks(get_weeks(probe_html))[1] or FALLBACK_WEEK
                    if second != PROBE_WEEK:
                        pairs.extend(parse_page(client.week(group.code, second)))
                    del probe_html
                    if not pairs:
                        stats.anomalies.append(f"empty_schedule:{group.code}")
                    stats.pairs += len(pairs)
                    if dry_run:
                        stats.groups_synced += 1
                        continue
                    links = _group_links(pairs, self.subject_cache, self.teacher_cache, stats)
                    stats.links += len(links)
                    institute_id = institute_ids[group.institute_number]
                    if links:
                        repo.save_schedule_group(
                            group=_group_payload(group), institute_id=institute_id, links=links
                        )
                    else:
                        repo.upsert_study_group(institute_id=institute_id, **_group_payload(group))
                    stats.groups_synced += 1
                    if index % 25 == 0:
                        logger.info("sync-schedule: %d/%d групп, связей %d", index, len(groups), stats.links)
                except ScheduleBlocked:
                    stats.errors += 1
                    stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                    logger.error("МАИ вернул 403 на группе %s (сохранено: %d)", group.code, stats.groups_synced)
                    break
                except Exception as exc:  # noqa: BLE001
                    stats.errors += 1
                    logger.exception("Ошибка группы %s: %s", group.code, exc)

        logger.info("sync-schedule готов: %s", stats.as_dict())
        return stats.as_dict()

    def sync_weeks(
        self,
        *,
        weeks: list[int],
        limit_groups: int = 0,
        institutes: set[int] | None = None,
        delay: tuple[float, float] = (1.2, 1.8),
        dry_run: bool = False,
        checkpoint: Path = DEFAULT_WEEK_CHECKPOINT,
        fresh: bool = False,
    ) -> dict:
        stats = SyncStats()
        repo = _facade_attr("repository", repository)
        client_cls = _facade_attr("ScheduleClient", ScheduleClient)
        parse_page = _facade_attr("parse_schedule_page", parse_schedule_page)

        groups = repo.schedule_groups(institutes)
        if limit_groups and limit_groups > 0:
            groups = groups[:limit_groups]
        stats.groups_found = len(groups)
        logger.info("week-sync: групп %d, недели %s", len(groups), weeks)
        done = set() if fresh else _load_week_checkpoint(checkpoint)
        if done:
            logger.info("week-sync: чекпоинт уже содержит %d отметок", len(done))

        with client_cls(self.settings, delay=delay) as client:
            for index, group in enumerate(groups, start=1):
                code = str(group["code"])
                pending = [week for week in weeks if f"{code}:{week}" not in done]
                if not pending:
                    stats.groups_skipped += 1
                    continue
                try:
                    client.warm(code)
                    for week in pending:
                        pairs = parse_page(client.week(code, week))
                        stats.pairs += len(pairs)
                        if not pairs:
                            stats.anomalies.append(f"empty_week:{code}:{week}")
                        else:
                            links = _group_links(pairs, self.subject_cache, self.teacher_cache, stats)
                            stats.links += len(links)
                            if not dry_run and links:
                                repo.merge_group_schedule_links(code, links)
                        done.add(f"{code}:{week}")
                        _save_week_checkpoint(checkpoint, done)
                    stats.groups_synced += 1
                    if index % 25 == 0:
                        logger.info("week-sync: %d/%d групп, связей %d", index, len(groups), stats.links)
                except ScheduleBlocked:
                    stats.errors += 1
                    stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                    _save_week_checkpoint(checkpoint, done)
                    logger.error("week-sync: 403 на %s (групп %d)", code, stats.groups_synced)
                    break
                except Exception as exc:  # noqa: BLE001
                    stats.errors += 1
                    logger.exception("week-sync: ошибка группы %s: %s", code, exc)

        result = stats.as_dict()
        result.update({"weeks": list(weeks), "checkpoint": str(checkpoint)})
        logger.info("week-sync готов: %s", result)
        return result

    def sync_group_first(
        self,
        *,
        weeks: list[int],
        groups: set[str] | None = None,
        institutes: set[int] | None = None,
        limit_groups: int = 0,
        delay: tuple[float, float] = (1.2, 1.8),
        dry_run: bool = False,
        checkpoint: Path = DEFAULT_GROUP_CHECKPOINT,
        log_path: Path | None = DEFAULT_GROUP_LOG,
        fresh: bool = False,
        progress_every: int = 5,
        block_rounds: int = GROUP_FIRST_BLOCK_ROUNDS,
    ) -> dict:
        if not weeks:
            raise ValueError("режиму --group-first нужен список недель (--weeks 1-5,8-18)")

        started = time.monotonic()
        stats = SyncStats()
        repo = _facade_attr("repository", repository)
        client_cls = _facade_attr("ScheduleClient", ScheduleClient)
        parse_page = _facade_attr("parse_schedule_page", parse_schedule_page)

        selected = repo.schedule_groups(institutes)
        if groups:
            wanted = {squash(code).upper() for code in groups if squash(code)}
            selected = [item for item in selected if str(item["code"]).upper() in wanted]
            for code in sorted(wanted - {str(item["code"]).upper() for item in selected}):
                stats.anomalies.append(f"unknown_group:{code}")
                stats.groups_skipped += 1
        selected.sort(key=lambda item: (int(item.get("number") or 0), str(item["code"])))
        if limit_groups and limit_groups > 0:
            selected = selected[:limit_groups]
        stats.groups_found = len(selected)

        state = {} if fresh else _load_group_checkpoint(checkpoint)
        completed = {str(code) for code in (state.get("completed") or [])}
        counters = {
            "new_links": int(state.get("new_links") or 0),
            "new_subjects": int(state.get("new_subjects") or 0),
            "new_teachers": int(state.get("new_teachers") or 0),
            "empty_weeks": int(state.get("empty_weeks") or 0),
        }
        logger.info("group-first: групп %d, недель %d (в чекпоинте %d)", len(selected), len(weeks), len(completed))

        with client_cls(
            self.settings, delay=delay, block_backoff=GROUP_FIRST_BACKOFF, block_rounds=block_rounds
        ) as client:

            def _save() -> None:
                _save_group_checkpoint(
                    checkpoint,
                    {
                        "version": 1,
                        "updated_at": datetime.now().isoformat(timespec="seconds"),
                        "weeks": list(weeks),
                        "groups_total": len(selected),
                        "completed": sorted(completed),
                        **counters,
                        "block_waits": client.block_waits,
                        "requests": client.requests,
                    },
                )

            for index, group in enumerate(selected, start=1):
                code = str(group["code"])
                if code in completed:
                    stats.groups_skipped += 1
                    continue
                try:
                    client.warm(code)
                    merged: dict[tuple[int, int], dict] = {}
                    for week in weeks:
                        pairs = parse_page(client.week(code, week))
                        stats.pairs += len(pairs)
                        if not pairs:
                            counters["empty_weeks"] += 1
                            if len(stats.anomalies) < 50:
                                stats.anomalies.append(f"empty_week:{code}:{week}")
                            continue
                        before_s, before_t = stats.subjects_created, stats.teachers_created
                        links = _group_links(pairs, self.subject_cache, self.teacher_cache, stats)
                        counters["new_subjects"] += stats.subjects_created - before_s
                        counters["new_teachers"] += stats.teachers_created - before_t
                        for link in links:
                            key = (int(link["subject_id"]), int(link.get("teacher_id") or 0))
                            bucket = merged.setdefault(
                                key,
                                {"subject_id": link["subject_id"], "teacher_id": link.get("teacher_id"), "lesson_types": set()},
                            )
                            bucket["lesson_types"].update(link.get("lesson_types") or [])

                    merged_links = [
                        {"subject_id": item["subject_id"], "teacher_id": item["teacher_id"], "lesson_types": sorted(item["lesson_types"])}
                        for item in merged.values()
                    ]
                    stats.links += len(merged_links)
                    if merged_links and not dry_run:
                        counters["new_links"] += repo.merge_group_schedule_links(code, merged_links, count_new=True)
                    stats.groups_synced += 1
                    if not dry_run:
                        completed.add(code)
                        _save()
                except ScheduleBlocked:
                    stats.errors += 1
                    stats.anomalies.append("blocked_403: прогон остановлен, повторите позже")
                    if not dry_run:
                        _save()
                    append_group_log(log_path, f"BLOCKED_403 на {code} (ожиданий: {client.block_waits})")
                    break
                except Exception as exc:  # noqa: BLE001
                    stats.errors += 1
                    logger.exception("group-first: ошибка группы %s: %s", code, exc)

                if index % progress_every == 0 or index == len(selected):
                    line = format_group_progress(
                        index=index, total=len(selected), code=code,
                        new_links=counters["new_links"], new_subjects=counters["new_subjects"],
                        new_teachers=counters["new_teachers"], block_waits=client.block_waits,
                        elapsed=time.monotonic() - started,
                    )
                    logger.info(line)
                    append_group_log(log_path, line)
                    gc.collect()

        result = stats.as_dict()
        result.update(
            {
                "weeks": list(weeks),
                "checkpoint": str(checkpoint),
                "log": str(log_path) if log_path else None,
                **counters,
                "completed_groups": len(completed),
                "elapsed_sec": round(time.monotonic() - started, 1),
            }
        )
        logger.info("group-first готов: %s", result)
        return result


def sync_schedule_structure(
    settings: Settings,
    *,
    limit_groups: int = 0,
    institutes: set[int] | None = None,
    delay: tuple[float, float] = (0.6, 1.0),
    dry_run: bool = False,
    skip_synced: bool = False,
) -> dict:
    return ScheduleStructureSyncer(settings).sync_structure(
        limit_groups=limit_groups, institutes=institutes, delay=delay, dry_run=dry_run, skip_synced=skip_synced
    )


def sync_schedule_weeks(
    settings: Settings,
    *,
    weeks: list[int],
    limit_groups: int = 0,
    institutes: set[int] | None = None,
    delay: tuple[float, float] = (1.2, 1.8),
    dry_run: bool = False,
    checkpoint: Path = DEFAULT_WEEK_CHECKPOINT,
    fresh: bool = False,
) -> dict:
    return ScheduleStructureSyncer(settings).sync_weeks(
        weeks=weeks, limit_groups=limit_groups, institutes=institutes,
        delay=delay, dry_run=dry_run, checkpoint=checkpoint, fresh=fresh,
    )


def sync_schedule_group_first(
    settings: Settings,
    *,
    weeks: list[int],
    groups: set[str] | None = None,
    institutes: set[int] | None = None,
    limit_groups: int = 0,
    delay: tuple[float, float] = (1.2, 1.8),
    dry_run: bool = False,
    checkpoint: Path = DEFAULT_GROUP_CHECKPOINT,
    log_path: Path | None = DEFAULT_GROUP_LOG,
    fresh: bool = False,
    progress_every: int = 5,
    block_rounds: int = GROUP_FIRST_BLOCK_ROUNDS,
) -> dict:
    return ScheduleStructureSyncer(settings).sync_group_first(
        weeks=weeks, groups=groups, institutes=institutes, limit_groups=limit_groups,
        delay=delay, dry_run=dry_run, checkpoint=checkpoint, log_path=log_path,
        fresh=fresh, progress_every=progress_every, block_rounds=block_rounds,
    )
