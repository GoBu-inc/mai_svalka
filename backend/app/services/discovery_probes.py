"""HTTP/DNS-пробы и батч-статистика источников (вне транзакций для внешних проб, Фаза F.1)."""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..http_clients import use_async_http_client
from ..models_knowledge import CrawlRun, DiscoveredSource, TrackedRepository, WebSource
from . import source_commands

HTTP_TIMEOUT = 8.0
MAX_SITE_CHECK_BYTES = 65_536
MAX_YANDEX_API_BYTES = 262_144

_MAI_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("московский авиационный", re.compile(r"московск\w*\s+авиационн", re.I)),
    ("маи", re.compile(r"(?<![a-zа-яё])маи(?![a-zа-яё])", re.I)),
    (
        "группа",
        re.compile(
            r"(?<![a-zа-яё0-9])[мm](?:1[0-24]|[1-9])\s*[оозвo0]"
            r"(?:[-–—_]?\d{1,3}[а-яёa-z]{0,3}(?:[-–—_]?\d{2})?)?(?![a-zа-яё0-9])",
            re.I,
        ),
    ),
    ("moscow aviation institute", re.compile(r"moscow\s*aviation\s*institute", re.I)),
)
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_EDU_RE = re.compile(
    r"(?<![a-zа-яё])(?:labs?(?:\d+)?|exams?(?:ination)?|lectur\w*|notes?|homework|"
    r"coursework|course|semester|study|graduate|practi[cs]e|"
    r"operating\s+systems|operation\s+systems|colloquium|kursov\w*|sem\d+|hw\d+|"
    r"kerbal|struct|graphics|112bv|123bv|"
    r"oop|ооп|ads|аисд|varkt|варкт|pioa|пиоа|vkr|вкр|ksp|alg|os|db|bd)(?![a-zа-яё])|"
    r"коллоквиум|лекц|конспект|лаба|лабы|лаборатор|курсов|курс|практик|билет|"
    r"экзамен|семестр|учебн|методичк|шпор|материал",
    re.I,
)

_BATCH_SOURCE_OUTCOME_SQL = (
    "SELECT q.source_id AS source_id, count(*) AS items, "
    "count(*) FILTER (WHERE q.moderation_status = 'rejected' "
    "OR (m.id IS NOT NULL AND m.moderation_status = 'rejected')) AS rejected, "
    "count(*) FILTER (WHERE m.id IS NOT NULL AND m.moderation_status = 'approved') AS approved_materials "
    "FROM scraped_items_queue q LEFT JOIN materials m ON m.id = q.material_id "
    "WHERE q.source_id = ANY(:sids) GROUP BY q.source_id"
)
_BATCH_GITHUB_ITEMS_SQL = (
    "SELECT lower(coalesce(q.file_url, '')) AS file_url, lower(coalesce(q.url, '')) AS url, "
    "q.moderation_status AS q_status, m.id AS m_id, m.moderation_status AS m_status "
    "FROM scraped_items_queue q LEFT JOIN materials m ON m.id = q.material_id "
    "WHERE EXISTS ("
    "SELECT 1 FROM unnest(CAST(:patterns AS text[])) AS pat "
    "WHERE lower(coalesce(q.file_url, '')) LIKE pat ESCAPE '!' "
    "OR lower(coalesce(q.url, '')) LIKE pat ESCAPE '!'"
    ")"
)


def _escape_like(value: str) -> str:
    return str(value).replace("!", "!!").replace("%", "!%").replace("_", "!_")


def url_is_valid(url: str) -> tuple[bool, str]:
    normalized, error = source_commands.parse_add_site(url)
    return (False, error) if error else (True, normalized)


async def url_is_valid_async(url: str) -> tuple[bool, str]:
    normalized, error = await source_commands.parse_add_site_async(url)
    if error:
        return False, error
    try:
        checked = await source_commands.assert_public_url_async(normalized)
    except source_commands.SsrfError as exc:
        return False, f"ssrf: {exc}"
    return True, checked


async def read_stream_limited(response: httpx.Response, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes(8192):
        remaining = max_bytes - total
        if remaining <= 0:
            break
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _extract_html_signals(text_value: str) -> dict[str, Any]:
    return {
        "markers": [label for label, pattern in _MAI_STRONG_PATTERNS if pattern.search(text_value)],
        "cyrillic": bool(_CYRILLIC_RE.search(text_value)),
        "edu": bool(_EDU_RE.search(text_value)),
    }


async def batch_outcome_stats(
    db: AsyncSession,
    pairs: Sequence[tuple[DiscoveredSource, WebSource | None]],
) -> dict[int, dict[str, int]]:
    """Батчевый расчёт статистики прогонов и очереди (без N+1)."""
    result: dict[int, dict[str, int]] = {
        int(item.id): {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0}
        for item, _ in pairs
    }
    non_gh_sids = sorted({
        int(s.id) for item, s in pairs
        if s is not None and str(item.source_type or "").lower() not in {"github", "gitlab"}
    })
    github_repos = sorted({
        str(item.identifier or "").strip().lower() for item, _ in pairs
        if str(item.source_type or "").lower() in {"github", "gitlab"} and str(item.identifier or "").strip()
    })
    runs_by_sid: dict[int, int] = {}
    items_by_sid: dict[int, dict[str, int]] = {}
    if non_gh_sids:
        run_rows = (
            await db.execute(
                select(CrawlRun.source_id, func.count())
                .where(CrawlRun.source_id.in_(non_gh_sids))
                .group_by(CrawlRun.source_id)
            )
        ).all()
        runs_by_sid = {int(sid): int(cnt or 0) for sid, cnt in run_rows}
        q_rows = (await db.execute(text(_BATCH_SOURCE_OUTCOME_SQL), {"sids": non_gh_sids})).mappings().all()
        for row in q_rows:
            items_by_sid[int(row["source_id"])] = {
                "items": int(row["items"] or 0),
                "approved_materials": int(row["approved_materials"] or 0),
                "rejected": int(row["rejected"] or 0),
            }
    gh_stats: dict[str, dict[str, int]] = {
        repo: {"runs": 0, "items": 0, "approved_materials": 0, "rejected": 0} for repo in github_repos
    }
    if github_repos:
        tr_rows = (
            await db.execute(
                select(
                    func.lower(TrackedRepository.full_name),
                    TrackedRepository.last_status,
                    TrackedRepository.last_crawled_at,
                    TrackedRepository.pending_files_count,
                ).where(func.lower(TrackedRepository.full_name).in_(github_repos))
            )
        ).all()
        for r_name, r_status, r_crawled, r_pending in tr_rows:
            repo = str(r_name or "").lower()
            if repo in gh_stats and (r_status in {"ok", "partial", "failed"} or r_crawled is not None):
                done = r_status in {"ok", "failed"} and int(r_pending or 0) == 0
                gh_stats[repo]["runs"] = max(gh_stats[repo]["runs"], 2 if done else 1)

        gh_rows = (
            await db.execute(
                text(_BATCH_GITHUB_ITEMS_SQL),
                {"patterns": [f"%{_escape_like(r)}%" for r in github_repos]},
            )
        ).mappings().all()
        for row in gh_rows:
            file_url, url = str(row["file_url"] or ""), str(row["url"] or "")
            q_rej = str(row["q_status"] or "") == "rejected"
            has_m, m_st = row["m_id"] is not None, str(row["m_status"] or "")
            for repo in github_repos:
                if repo in file_url or repo in url:
                    bucket = gh_stats[repo]
                    bucket["items"] += 1
                    if has_m and m_st == "approved":
                        bucket["approved_materials"] += 1
                    if q_rej or (has_m and m_st == "rejected"):
                        bucket["rejected"] += 1
    gh_since_runs: dict[int, int] = {}
    gh_need_runs = [
        (item, source)
        for item, source in pairs
        if str(item.source_type or "").lower() in {"github", "gitlab"}
        and source is not None
        and getattr(item, "decided_at", None) is not None
        and gh_stats.get(str(item.identifier or "").strip().lower(), {}).get("runs", 0) < 2
    ]
    if gh_need_runs:
        for item, source in gh_need_runs:
            cnt = (
                await db.execute(
                    select(func.count())
                    .select_from(CrawlRun)
                    .where(
                        CrawlRun.source_id == int(source.id),
                        CrawlRun.started_at >= item.decided_at,
                    )
                )
            ).scalar_one()
            gh_since_runs[int(item.id)] = int(cnt or 0)

    for item, source in pairs:
        target = result[int(item.id)]
        if str(item.source_type or "").lower() in {"github", "gitlab"}:
            repo = str(item.identifier or "").strip().lower()
            if repo in gh_stats:
                target.update(gh_stats[repo])
            if int(item.id) in gh_since_runs:
                target["runs"] = max(target["runs"], gh_since_runs[int(item.id)])
        elif source is not None:
            sid = int(source.id)
            target["runs"] = max(
                runs_by_sid.get(sid, 0),
                int(getattr(source, "empty_runs_count", 0) or 0),
            )
            if sid in items_by_sid:
                target.update(items_by_sid[sid])
    return result


class DiscoveryProbeClient:
    """Внешние HTTP/DNS-пробы доступности сайтов и публичных папок Я.Диска."""

    @staticmethod
    async def check_site_availability(url: str, *, client_cls: Any = None) -> dict[str, Any]:
        from . import tls_ca

        ok, normalized_or_error = await url_is_valid_async(url)
        if not ok:
            return {"ok": False, "reason": f"ssrf_or_invalid_url: {normalized_or_error}"}
        normalized = str(normalized_or_error)
        verify = tls_ca.verify_value(None)
        headers = {"User-Agent": "MaiSvalkaDiscovery/1.0"}
        host = (urlsplit(normalized).hostname or "").lower()
        effective_cls = httpx.AsyncClient if client_cls is None else client_cls
        try:
            async with use_async_http_client(
                f"discovery_autopilot:{verify}",
                client_cls=effective_cls,
                timeout=HTTP_TIMEOUT,
                follow_redirects=False,
                verify=verify,
                setup=source_commands.install_ssrf_pinning,
            ) as (client, is_pooled):
                req_kwargs = {"timeout": HTTP_TIMEOUT} if is_pooled else {}
                if host in {"disk.yandex.ru", "disk.yandex.com", "yadi.sk"} and (
                    "/d/" in normalized or "/i/" in normalized or "public_key=" in normalized
                ):
                    return await DiscoveryProbeClient._probe_yandex(client, normalized, headers, req_kwargs)
                if host == "drive.google.com" and "/folders/" in normalized:
                    return await DiscoveryProbeClient._probe_gdrive(client, normalized, headers, req_kwargs)
                current = normalized
                for hop in range(5):
                    current_ok, checked = await url_is_valid_async(current)
                    if not current_ok:
                        return {"ok": False, "reason": f"ssrf_or_invalid_url: {checked}"}
                    async with client.stream(
                        "GET", str(checked), headers=headers, follow_redirects=False, **req_kwargs
                    ) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("location")
                            if not location:
                                return {"ok": False, "reason": f"http_{response.status_code}"}
                            if hop >= 4:
                                return {"ok": False, "reason": "too_many_redirects"}
                            current = urljoin(str(checked), str(location))
                            continue
                        if response.status_code != 200:
                            return {"ok": False, "reason": f"http_{response.status_code}"}
                        final_path = (urlsplit(str(checked)).path or "").lower()
                        if any(m in final_path for m in ("/login", "/signin", "/sign-in", "/auth", "/register")):
                            return {"ok": False, "reason": "login_wall"}
                        raw_body = await read_stream_limited(response, MAX_SITE_CHECK_BYTES)
                        encoding = response.encoding or "utf-8"
                        try:
                            body = raw_body.decode(encoding, errors="replace")[:20000]
                        except LookupError:
                            body = raw_body.decode("utf-8", errors="replace")[:20000]
                        return {"ok": True, "status": 200, "signals": _extract_html_signals(body)}
                return {"ok": False, "reason": "too_many_redirects"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"http_error: {type(exc).__name__}"}

    @staticmethod
    async def _probe_yandex(
        client: Any, normalized: str, headers: dict[str, str], req_kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        api_url = "https://cloud-api.yandex.net/v1/disk/public/resources"
        await source_commands.assert_public_url_async(api_url)
        async with client.stream(
            "GET", api_url, params={"public_key": normalized, "limit": 10},
            headers=headers, follow_redirects=False, **req_kwargs,
        ) as response:
            if response.status_code != 200:
                return {"ok": False, "reason": f"yandex_api_{response.status_code}"}
            raw_api = await read_stream_limited(response, MAX_YANDEX_API_BYTES)
        try:
            payload = json.loads(raw_api.decode("utf-8", errors="replace")) or {}
        except ValueError:
            payload = {}
        items = (payload.get("_embedded") or {}).get("items") or []
        names = [str(payload.get("name") or "")]
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                names.extend([str(item.get("name") or ""), str(item.get("path") or "")])
        signals = _extract_html_signals(" ".join(n for n in names if n))
        signals["has_files"] = bool(items) or str(payload.get("type") or "") == "dir"
        return {"ok": True, "status": 200, "signals": signals}

    @staticmethod
    async def _probe_gdrive(
        client: Any, normalized: str, headers: dict[str, str], req_kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        match = re.search(r"/folders/([A-Za-z0-9_-]+)", normalized)
        if not match:
            return {"ok": False, "reason": "gdrive_invalid_folder_id"}
        folder_id = match.group(1)
        embedded_url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
        await source_commands.assert_public_url_async(embedded_url)
        async with client.stream(
            "GET", embedded_url, headers=headers, follow_redirects=False, **req_kwargs
        ) as response:
            if response.status_code == 200:
                raw_body = await read_stream_limited(response, MAX_SITE_CHECK_BYTES)
                body = raw_body.decode("utf-8", errors="replace")
                if "ServiceLogin" not in str(response.url):
                    has_entries = (
                        "flip-entry" in body or "/file/d/" in body or "/drive/folders/" in body
                    )
                    signals = _extract_html_signals(body[:20000])
                    signals["has_files"] = has_entries
                    return {"ok": True, "status": 200, "signals": signals}
        await source_commands.assert_public_url_async(normalized)
        async with client.stream(
            "GET", normalized, headers=headers, follow_redirects=False, **req_kwargs
        ) as response:
            if response.status_code != 200:
                return {"ok": False, "reason": f"gdrive_http_{response.status_code}"}
            raw_body = await read_stream_limited(response, MAX_SITE_CHECK_BYTES)
            body = raw_body.decode("utf-8", errors="replace")
            has_entries = "AF_initDataCallback" in body or "/file/d/" in body
            signals = _extract_html_signals(body[:20000])
            signals["has_files"] = has_entries
            return {"ok": True, "status": 200, "signals": signals}


__all__ = [
    "DiscoveryProbeClient", "HTTP_TIMEOUT", "MAX_SITE_CHECK_BYTES", "MAX_YANDEX_API_BYTES",
    "batch_outcome_stats", "read_stream_limited", "url_is_valid", "url_is_valid_async",
]
