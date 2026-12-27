"""CLI-команды справочников МАИ (`sveden`, расписание, `ppc`) и досье (сплит F.3)."""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
from pathlib import Path

from ..settings import get_settings


def cmd_profile(args: argparse.Namespace) -> int:
    from ..scheduler import profile_teacher

    profile = profile_teacher(get_settings(), int(args.teacher))
    if not profile:
        print("Профиль не сформирован (мало данных или LLM недоступен)")
        return 1
    print(json.dumps(profile, ensure_ascii=False, indent=2))
    return 0


def cmd_reprofile(args: argparse.Namespace) -> int:
    from ..scheduler import profile_pending

    base = get_settings()
    min_reviews = (
        int(args.min_reviews)
        if getattr(args, "min_reviews", None) is not None
        else base.min_reviews_for_profile
    )
    settings = dataclasses.replace(
        base, profile_batch=int(args.limit or 2), min_reviews_for_profile=min_reviews
    )
    force = bool(getattr(args, "force", False))
    only_missing = bool(getattr(args, "only_missing_subjects", False))
    print(
        f"Профилирую преподавателей с отзывами >= {min_reviews} (лимит {settings.profile_batch}"
        f"{', force' if force else ''}{', только без предметов' if only_missing else ''})"
    )
    done = profile_pending(
        settings, force=force, only_missing_subjects=only_missing, min_reviews=min_reviews
    )
    print(f"Досье обновлено: {done}")
    return 0


def cmd_sync_schedule_structure(args: argparse.Namespace) -> int:
    """Фаза 7A / 7D-2 / 9: структура расписания МАИ → `study_groups` + связи."""
    from ..adapters.mai_schedule_structure import (
        DEFAULT_GROUP_CHECKPOINT,
        DEFAULT_GROUP_LOG,
        DEFAULT_WEEK_CHECKPOINT,
        parse_weeks_spec,
        sync_schedule_group_first,
        sync_schedule_structure,
        sync_schedule_weeks,
    )

    institutes: set[int] | None = None
    raw_institutes = getattr(args, "institutes", None)
    if raw_institutes:
        institutes = {int(item) for item in re.split(r"[,\s]+", raw_institutes.strip()) if item}

    raw_weeks = getattr(args, "weeks", None)
    exclude_weeks = getattr(args, "exclude_weeks", None)
    try:
        weeks = parse_weeks_spec(raw_weeks, exclude=exclude_weeks)
    except ValueError as exc:
        print(f"Ошибка --weeks/--exclude-weeks: {exc}")
        return 2
    single_week = getattr(args, "week", None)
    if single_week:
        weeks = sorted(set(weeks) | {int(single_week)})

    codes = {
        item.strip()
        for item in re.split(r"[,\s]+", str(getattr(args, "groups", None) or "").strip())
        if item.strip()
    }
    delay = (
        float(getattr(args, "delay_min", 0.6) or 0.6),
        float(getattr(args, "delay_max", 1.0) or 1.0),
    )
    dry_run = bool(getattr(args, "dry_run", False))

    if bool(getattr(args, "group_first", False)):
        if not weeks:
            weeks = parse_weeks_spec("1-18", exclude="6,7")
        stats = sync_schedule_group_first(
            get_settings(),
            weeks=weeks,
            groups=codes or None,
            institutes=institutes,
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            delay=delay,
            dry_run=dry_run,
            checkpoint=Path(
                getattr(args, "checkpoint", None) or str(DEFAULT_GROUP_CHECKPOINT)
            ),
            log_path=Path(getattr(args, "log", None) or str(DEFAULT_GROUP_LOG)),
            fresh=bool(getattr(args, "fresh", False)),
        )
    elif weeks:
        stats = sync_schedule_weeks(
            get_settings(),
            weeks=weeks,
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            institutes=institutes,
            delay=delay,
            dry_run=dry_run,
            checkpoint=Path(
                getattr(args, "checkpoint", None) or str(DEFAULT_WEEK_CHECKPOINT)
            ),
            fresh=bool(getattr(args, "fresh", False)),
        )
    else:
        stats = sync_schedule_structure(
            get_settings(),
            limit_groups=int(getattr(args, "limit_groups", 0) or 0),
            institutes=institutes,
            delay=delay,
            dry_run=dry_run,
            skip_synced=bool(getattr(args, "skip_synced", False)),
        )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_mai_ppc(args: argparse.Namespace) -> int:
    from ..adapters.mai_ppc import DEFAULT_CHECKPOINT, sync_mai_ppc

    stats = sync_mai_ppc(
        get_settings(),
        limit=int(getattr(args, "limit", 0) or 0),
        delay=(
            float(getattr(args, "delay_min", 1.2) or 1.2),
            float(getattr(args, "delay_max", 1.8) or 1.8),
        ),
        dry_run=bool(getattr(args, "dry_run", False)),
        checkpoint=Path(getattr(args, "checkpoint", None) or str(DEFAULT_CHECKPOINT)),
        fresh=bool(getattr(args, "fresh", False)),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_schedule_session(args: argparse.Namespace) -> int:
    from ..adapters.mai_schedule_session import sync_schedule_session

    raw_groups = getattr(args, "groups", None)
    groups = (
        [item.strip() for item in re.split(r"[,\s]+", str(raw_groups)) if item.strip()]
        if raw_groups
        else None
    )
    stats = sync_schedule_session(
        get_settings(),
        groups=groups,
        limit=int(getattr(args, "limit", 0) or 0),
        delay=(
            float(getattr(args, "delay_min", 1.2) or 1.2),
            float(getattr(args, "delay_max", 1.8) or 1.8),
        ),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_mai_staff(args: argparse.Namespace) -> int:
    from ..adapters.mai_sveden import sync_mai_staff

    stats = sync_mai_staff(
        get_settings(),
        delay=(
            float(getattr(args, "delay_min", 0.3) or 0.3),
            float(getattr(args, "delay_max", 0.5) or 0.5),
        ),
        dry_run=bool(getattr(args, "dry_run", False)),
        limit_pages=int(getattr(args, "limit_pages", 0) or 0),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0 if not stats.get("errors") else 1


def cmd_sync_sveden_employees(args: argparse.Namespace) -> int:
    from ..adapters.mai_sveden import sync_sveden_employees

    stats = sync_sveden_employees(get_settings(), dry_run=bool(getattr(args, "dry_run", False)))
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def cmd_sync_sveden_programs(args: argparse.Namespace) -> int:
    from ..adapters.mai_sveden import sync_sveden_programs

    stats = sync_sveden_programs(get_settings(), dry_run=bool(getattr(args, "dry_run", False)))
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def register_sveden_commands(sub: argparse._SubParsersAction) -> None:
    p_profile = sub.add_parser("profile", help="профилировать преподавателя")
    p_profile.add_argument("--teacher", required=True)
    p_profile.set_defaults(func=cmd_profile)

    p_re = sub.add_parser("reprofile", help="обновить устаревшие досье")
    p_re.add_argument("--limit", type=int, default=2)
    p_re.add_argument("--min-reviews", type=int, default=None)
    p_re.add_argument("--force", action="store_true")
    p_re.add_argument("--only-missing-subjects", action="store_true")
    p_re.set_defaults(func=cmd_reprofile)

    p_sched = sub.add_parser(
        "sync-schedule-structure",
        help="структура расписания МАИ: группы + связи «предмет ↔ преподаватель»",
    )
    p_sched.add_argument("--limit-groups", type=int, default=0)
    p_sched.add_argument("--institutes", default=None)
    p_sched.add_argument("--delay-min", type=float, default=0.6)
    p_sched.add_argument("--delay-max", type=float, default=1.0)
    p_sched.add_argument("--dry-run", action="store_true")
    p_sched.add_argument("--skip-synced", action="store_true")
    p_sched.add_argument("--weeks", default=None)
    p_sched.add_argument("--week", type=int, default=None)
    p_sched.add_argument("--exclude-weeks", default=None)
    p_sched.add_argument("--group-first", action="store_true")
    p_sched.add_argument("--groups", default=None)
    p_sched.add_argument("--log", default=None)
    p_sched.add_argument("--checkpoint", default=None)
    p_sched.add_argument("--fresh", action="store_true")
    p_sched.set_defaults(func=cmd_sync_schedule_structure)

    p_ppc = sub.add_parser(
        "sync-mai-ppc",
        help="ppc.php?guid=: кафедра, учёная степень и должности преподавателей",
    )
    p_ppc.add_argument("--limit", type=int, default=0)
    p_ppc.add_argument("--delay-min", type=float, default=1.2)
    p_ppc.add_argument("--delay-max", type=float, default=1.8)
    p_ppc.add_argument("--dry-run", action="store_true")
    p_ppc.add_argument("--checkpoint", default=None)
    p_ppc.add_argument("--fresh", action="store_true")
    p_ppc.set_defaults(func=cmd_sync_mai_ppc)

    p_session = sub.add_parser(
        "sync-schedule-session",
        help="заготовка парсера сессии (session/index.php), без записи в БД",
    )
    p_session.add_argument("--groups", default=None)
    p_session.add_argument("--limit", type=int, default=0)
    p_session.add_argument("--delay-min", type=float, default=1.2)
    p_session.add_argument("--delay-max", type=float, default=1.8)
    p_session.set_defaults(func=cmd_sync_schedule_session)

    p_staff = sub.add_parser(
        "sync-mai-staff",
        help="70 staff-страниц institutes.mai.ru: кафедры преподавателей и названия кафедр",
    )
    p_staff.add_argument("--delay-min", type=float, default=0.3)
    p_staff.add_argument("--delay-max", type=float, default=0.5)
    p_staff.add_argument("--limit-pages", type=int, default=0)
    p_staff.add_argument("--dry-run", action="store_true")
    p_staff.set_defaults(func=cmd_sync_mai_staff)

    p_emp = sub.add_parser(
        "sync-sveden-employees",
        help="sveden/employees: дисциплины в subjects_json и должность в bio_raw",
    )
    p_emp.add_argument("--dry-run", action="store_true")
    p_emp.set_defaults(func=cmd_sync_sveden_employees)

    p_prog = sub.add_parser(
        "sync-sveden-programs",
        help="obrazovanie_5: программы и ссылки на PDF в таблицу study_programs",
    )
    p_prog.add_argument("--dry-run", action="store_true")
    p_prog.set_defaults(func=cmd_sync_sveden_programs)
