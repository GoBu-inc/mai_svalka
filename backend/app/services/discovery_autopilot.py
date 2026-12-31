"""Двухступенчатый автопилот источников (Пакет F1, декомпозиция F.1)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models_knowledge import DiscoveredSource, TrackedRepository, WebSource
from . import source_commands
from .censorship import check_text
from .discovery_decisions import (
    AI_MAX_CALLS_PER_RUN,
    HIGH_CONFIDENCE_SCORE,
    CandidateSnapshot,
    DiscoveryDecisionEngine,
    WebSourceIndex,
    build_web_source_index,
    candidate_signals as _candidate_signals,
    candidate_text,
    match_web_source,
    normalize_source_url,
    snapshot_candidate,
)
from .discovery_probes import (
    HTTP_TIMEOUT,
    MAX_SITE_CHECK_BYTES,
    MAX_YANDEX_API_BYTES,
    DiscoveryProbeClient,
    batch_outcome_stats as _batch_outcome_stats,
)

logger = logging.getLogger(__name__)


def is_autopilot_enabled() -> bool:
    return bool(getattr(settings, "auto_discovery_decide", True))


def candidate_signals(item: DiscoveredSource | CandidateSnapshot) -> dict[str, Any]:
    return _candidate_signals(item, check_text_fn=check_text, log=logger)


def evaluate_candidate(
    item: DiscoveredSource | CandidateSnapshot, *, allow_ai: bool = True
) -> dict[str, Any]:
    return DiscoveryDecisionEngine.evaluate_candidate(
        item, allow_ai=allow_ai, check_text_fn=check_text, log=logger
    )


def post_check_verdict(stats: dict[str, int]) -> tuple[str, str]:
    return DiscoveryDecisionEngine.post_check_verdict(stats)


async def _check_site_availability(url: str) -> dict[str, Any]:
    return await DiscoveryProbeClient.check_site_availability(url, client_cls=httpx.AsyncClient)


async def apply_candidate_decision(
    db: AsyncSession,
    item: DiscoveredSource,
    verdict: dict[str, Any],
    *,
    post_commit_actions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Применяет вердикт к кандидату (без `commit()` — его делает вызывающий)."""
    now = datetime.now(timezone.utc)
    decision = str(verdict.get("decision") or "")
    decided_by = str(verdict.get("decided_by") or "")
    reason = str(verdict.get("reason") or "")[:500]
    entry: dict[str, Any] = {
        "id": int(item.id), "identifier": str(item.identifier or ""),
        "source_type": str(item.source_type or ""), "score": int(item.score or 0),
        "decision": decision, "decided_by": decided_by, "reason": reason,
    }
    if decision == "approve":
        result = await source_commands.approve_discovered_source(db, item, commit=False)
        if not result.get("ok"):
            item.status, item.decided_by, item.decided_at = "rejected", "auto:filter", now
            entry.update({
                "decision": "reject", "decided_by": "auto:filter",
                "reason": f"register_failed: {str(result.get('error') or '')[:200]}",
            })
            return entry
        if post_commit_actions is not None:
            pending = result.get("post_commit_actions") or []
            if pending:
                post_commit_actions.extend(pending)
        item.status = "approved"
        item.decided_by = decided_by or "auto:high_confidence"
        item.decided_at = now
        entry["registered"] = bool(result.get("ok"))
        return entry
    if decision == "reject":
        item.status = "rejected"
        item.decided_by = decided_by or "auto:filter"
        item.decided_at = now
        return entry
    return entry


def _entry_from_snapshot(snap: CandidateSnapshot, verdict: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": snap.id, "identifier": snap.identifier, "source_type": snap.source_type,
        "score": snap.score, "decision": verdict.get("decision"),
        "decided_by": verdict.get("decided_by"), "reason": verdict.get("reason"),
    }


async def run_auto_decide(
    db: AsyncSession | None = None,
    *,
    dry_run: bool = False,
    limit: int = 200,
    allow_ai: bool = True,
    ai_calls_limit: int | None = None,
) -> dict[str, Any]:
    """Контур 1: трёхфазное авторешение по кандидатам `discovered_sources`."""
    from ..db import SessionLocal

    report: dict[str, Any] = {
        "skipped": False, "dry_run": bool(dry_run), "scanned": 0,
        "approved": 0, "rejected": 0, "waiting": 0, "ai_calls": 0, "items": [],
    }
    if not is_autopilot_enabled():
        report.update({"skipped": True, "reason": "autopilot_disabled"})
        return report

    stmt = (
        select(DiscoveredSource)
        .where(DiscoveredSource.status == "candidate")
        .order_by(DiscoveredSource.score.desc(), DiscoveredSource.id.asc())
        .limit(max(1, int(limit)))
    )
    if db is None:
        async with SessionLocal() as read_db:
            rows = (await read_db.execute(stmt)).scalars().all()
            snapshots = [snapshot_candidate(row) for row in rows]
    else:
        rows = (await db.execute(stmt)).scalars().all()
        snapshots = [snapshot_candidate(row) for row in rows]
        if db.in_transaction() and not (db.new or db.dirty or db.deleted):
            await db.rollback()

    max_ai = int(ai_calls_limit) if ai_calls_limit is not None else int(
        getattr(settings, "auto_discovery_max_ai_calls", AI_MAX_CALLS_PER_RUN) or AI_MAX_CALLS_PER_RUN
    )
    evaluated: list[tuple[CandidateSnapshot, dict[str, Any]]] = []
    for snap in snapshots:
        report["scanned"] += 1
        verdict = await asyncio.to_thread(
            evaluate_candidate, snap, allow_ai=allow_ai and report["ai_calls"] < max_ai
        )
        if str(verdict.get("decided_by") or "") == "auto:borderline_ai":
            report["ai_calls"] += 1
        if verdict.get("decision") == "check_http":
            http_res = await _check_site_availability(str(snap.url or snap.identifier or "").strip())
            if not http_res.get("ok"):
                verdict = {"decision": "reject", "decided_by": "auto:filter", "reason": str(http_res.get("reason") or "http_unreachable")}
            else:
                sig = http_res.get("signals") or {}
                is_cloud = str(snap.source_type or "").lower() == "cloud_folder"
                if (
                    sig.get("markers")
                    or (sig.get("cyrillic") and sig.get("edu"))
                    or (is_cloud and sig.get("has_files"))
                ):
                    verdict = {
                        "decision": "approve",
                        "decided_by": "auto:high_confidence" if snap.score >= HIGH_CONFIDENCE_SCORE else "auto:borderline_heuristic",
                        "reason": "http_200 + learning markers" if not (is_cloud and sig.get("has_files")) else "http_200 + cloud_folder files",
                    }
                else:
                    verdict = {"decision": "reject", "decided_by": "auto:filter", "reason": "http_200_no_learning_markers"}
        evaluated.append((snap, verdict))

    entries: list[dict[str, Any]] = []
    post_commit_actions: list[dict[str, Any]] = []
    write_ids = [s.id for s, v in evaluated if v.get("decision") in {"approve", "reject"}]
    if dry_run or not write_ids:
        entries = [_entry_from_snapshot(snap, verdict) for snap, verdict in evaluated]
    else:
        write_stmt = (
            select(DiscoveredSource)
            .where(DiscoveredSource.id.in_(write_ids), DiscoveredSource.status == "candidate")
            .with_for_update(skip_locked=True)
        )

        async def _apply_batch(session: AsyncSession) -> None:
            live_rows = (await session.execute(write_stmt)).scalars().all()
            live_by_id = {int(row.id): row for row in live_rows}
            for snap, verdict in evaluated:
                if verdict.get("decision") not in {"approve", "reject"}:
                    entries.append(_entry_from_snapshot(snap, verdict))
                    continue
                live_row = live_by_id.get(snap.id)
                if live_row is None:
                    entries.append({
                        "id": snap.id, "identifier": snap.identifier, "source_type": snap.source_type,
                        "score": snap.score, "decision": "wait", "decided_by": "", "reason": "already_decided_concurrently",
                    })
                    continue
                entries.append(
                    await apply_candidate_decision(session, live_row, verdict, post_commit_actions=post_commit_actions)
                )
            await session.commit()

        if db is None:
            async with SessionLocal() as write_db:
                await _apply_batch(write_db)
        else:
            await _apply_batch(db)

    if post_commit_actions:
        await source_commands.flush_post_commit_actions(post_commit_actions)

    for entry in entries:
        decision = str(entry.get("decision") or "")
        report["approved" if decision == "approve" else ("rejected" if decision == "reject" else "waiting")] += 1
        report["items"].append(entry)
    return report


async def _find_web_source(
    db: AsyncSession, item: DiscoveredSource, *, preloaded: WebSourceIndex | None = None
) -> WebSource | None:
    if preloaded is not None:
        return match_web_source(preloaded, item)
    kind, identifier = str(item.source_type or "").lower(), str(item.identifier or "").strip()
    if kind in {"github", "gitlab"}:
        if kind == "gitlab":
            gl = (
                await db.execute(
                    select(WebSource).where(WebSource.adapter_name.in_(["gitlab_mai", "gitlab"])).limit(1)
                )
            ).scalars().first()
            if gl is not None:
                return gl
        return (await db.execute(select(WebSource).where(WebSource.adapter_name == "github_mai").limit(1))).scalars().first()
    if kind == "telegram":
        rows = (await db.execute(select(WebSource).where(WebSource.source_type == "telegram"))).scalars().all()
        return match_web_source(build_web_source_index(rows), item)
    url = str(item.url or identifier or "").strip()
    if not normalize_source_url(url) and not normalize_source_url(identifier):
        return None
    rows = (await db.execute(select(WebSource).where(WebSource.source_type != "telegram"))).scalars().all()
    return match_web_source(build_web_source_index(rows), item)


async def _disable_auto_source(
    db: AsyncSession, item: DiscoveredSource, source: WebSource | None,
    *, deferred_file_ops: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    detail: dict[str, Any] = {"identifier": str(item.identifier or "")}
    kind = str(item.source_type or "").lower()
    if kind in {"github", "gitlab"}:
        repo_name = str(item.identifier or "").strip().strip("/")
        if kind == "github" and source is not None:
            config = dict(source.config_json or {})
            repos = [str(r) for r in (config.get("seed_repos") or [])]
            remaining = [r for r in repos if r.lower() != repo_name.lower()]
            if len(remaining) != len(repos):
                config["seed_repos"] = remaining
                source.config_json = config
                detail["removed_repo"] = repo_name
        if repo_name and hasattr(db, "execute"):
            tracked = (
                await db.execute(
                    select(TrackedRepository)
                    .where(
                        TrackedRepository.provider == kind,
                        func.lower(TrackedRepository.full_name) == repo_name.lower(),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if tracked is not None:
                tracked.is_active = False
                detail["deactivated_tracked_repo_id"] = int(tracked.id)
    elif kind == "telegram":
        identifier = str(item.identifier or "").strip()
        if deferred_file_ops is not None:
            deferred_file_ops.append(("yaml" if identifier.startswith("@") else "chat", identifier))
        elif identifier.startswith("@"):
            detail["removed_from_yaml"] = bool(
                source_commands.remove_handle_from_channels_yaml(source_commands.tg_channels_path(), identifier)
            )
        else:
            detail["removed_from_chats"] = bool(
                source_commands.remove_chat_id_from_file(source_commands.tg_chats_path(), identifier)
            )
        if source is not None:
            source.is_active = False
    elif source is not None:
        source.is_active = False
        detail["deactivated_source_id"] = int(source.id)
    item.status, item.decided_by, item.decided_at = "rejected", "auto:post_check_failed", now
    return detail


async def post_check_auto_sources(
    db: AsyncSession, *, dry_run: bool = False, limit: int = 100
) -> dict[str, Any]:
    """Контур 2: отключает автодобавленные источники, давшие только мусор."""
    report: dict[str, Any] = {"skipped": False, "dry_run": bool(dry_run), "checked": 0, "disabled": 0, "items": []}
    if not is_autopilot_enabled():
        report.update({"skipped": True, "reason": "autopilot_disabled"})
        return report
    rows = (
        await db.execute(
            select(DiscoveredSource)
            .where(DiscoveredSource.status == "approved", DiscoveredSource.decided_by.like("auto:%"))
            .order_by(DiscoveredSource.id.asc())
            .limit(max(1, int(limit)))
        )
    ).scalars().all()
    if not rows:
        return report

    all_sources = (await db.execute(select(WebSource))).scalars().all()
    source_index = build_web_source_index(all_sources)
    pairs = [(item, match_web_source(source_index, item)) for item in rows]
    stats_by_id = await _batch_outcome_stats(db, pairs)

    deferred_file_ops: list[tuple[str, str]] = []
    for item, source in pairs:
        report["checked"] += 1
        stats = stats_by_id.get(int(item.id), {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0})
        verdict, reason = post_check_verdict(stats)
        entry: dict[str, Any] = {
            "id": int(item.id), "identifier": str(item.identifier or ""), "source_type": str(item.source_type or ""),
            "verdict": verdict, "reason": reason, **{k: int(v) for k, v in stats.items()},
        }
        if verdict == "fail":
            report["disabled"] += 1
            entry["decision"] = "disable"
            if not dry_run:
                entry["detail"] = await _disable_auto_source(db, item, source, deferred_file_ops=deferred_file_ops)
        report["items"].append(entry)
    if not dry_run:
        await db.commit()
        for op_kind, identifier in deferred_file_ops:
            if op_kind == "yaml":
                await asyncio.to_thread(source_commands.remove_handle_from_channels_yaml, source_commands.tg_channels_path(), identifier)
            else:
                await asyncio.to_thread(source_commands.remove_chat_id_from_file, source_commands.tg_chats_path(), identifier)
    return report


async def run_cycle(*, dry_run: bool = False) -> dict[str, Any]:
    from ..db import SessionLocal

    decide_report = await run_auto_decide(None, dry_run=dry_run)
    async with SessionLocal() as db:
        post_check_report = await post_check_auto_sources(db, dry_run=dry_run)
    return {"auto_decide": decide_report, "post_check": post_check_report}


__all__ = [
    "AI_MAX_CALLS_PER_RUN", "HIGH_CONFIDENCE_SCORE", "HTTP_TIMEOUT",
    "MAX_SITE_CHECK_BYTES", "MAX_YANDEX_API_BYTES", "apply_candidate_decision",
    "candidate_signals", "candidate_text", "evaluate_candidate", "is_autopilot_enabled",
    "post_check_auto_sources", "post_check_verdict", "run_auto_decide", "run_cycle",
]
