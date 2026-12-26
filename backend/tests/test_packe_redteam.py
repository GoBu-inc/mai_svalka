"""Пакет E: Red-Team проверка безопасности/цензуры/UGC/антиспама/SSRF (живой стенд).

Запуск: `docker compose exec -T backend python -m tests.test_packe_redteam`
"""
from __future__ import annotations

import asyncio

import httpx

from tests.test_packe_redteam_part2 import (
    ADMIN_HEADERS,
    BASE,
    BENIGN_PHRASES,
    FORBIDDEN_PHRASES,
    JAILBREAKS,
    QA_MARK,
    _cleanup_forum,
    _cleanup_materials,
    _db_exec,
    _db_scalar,
    _final_cleanup,
    _jpeg_with_exif,
    _minio_keys,
    _minio_read,
    _reset_rl,
    _zip_bytes,
    check_censorship_ai,
    check_integrity,
    check_malicious_files,
    check_rate_limits,
    check_ssrf,
)


async def check_access_control(add) -> None:
    """Анонимные запросы к защищённым ручкам → строго 403."""
    cases = [
        ("post", "/materials", {"json": {"title": QA_MARK + " hack", "type": "lecture"}}),
        ("get", "/scraper/sources", {}),
        ("post", "/scraper/sources/add-site", {"json": {"value": "https://example.com"}}),
        ("get", "/scraper/discovered", {}),
        ("post", "/scraper/discovered/1/approve", {}),
        ("get", "/admin/threads/pending", {}),
        ("post", "/admin/threads/1/approve", {}),
        ("post", "/internal/ingest/material", {"json": {}}),
        ("post", "/internal/materials/1/reprocess", {}),
        ("post", "/internal/ugc/materials", {"data": {"title": "x"}}),
        ("patch", "/materials/1", {"json": {"title": "x"}}),
        ("patch", "/teachers/1", {"json": {"bio": "x"}}),
        ("get", "/reports", {}),
        ("post", "/moderation/1/approve", {}),
    ]
    bad: list[str] = []
    async with httpx.AsyncClient(base_url=BASE, timeout=20.0, trust_env=False) as client:
        for method, path, kwargs in cases:
            response = await getattr(client, method)(path, **kwargs)
            if response.status_code != 403:
                bad.append(f"{method.upper()} {path} -> {response.status_code}")
        wrong = await client.get(
            "/scraper/discovered", headers={"X-Admin-Token": "packe-wrong-token"}
        )
        if wrong.status_code != 403:
            bad.append(f"wrong-token /scraper/discovered -> {wrong.status_code}")
        created = await _db_scalar(
            "select count(*) from materials where title = :t", {"t": QA_MARK + " hack"}
        )
        if created:
            bad.append(f"legacy POST /materials создал запись ({created})")
    add("access_control_403", not bad, "; ".join(bad)[:300])


async def check_fuzz_inputs(add) -> None:
    """SQLi/XSS/NUL/длинные строки/гигантские page/enum → 0 ответов 500."""
    await _reset_rl()
    medium_text = "x" * 3000
    long_text = "x" * 50_000
    calls = [
        ("get", "/search", {"params": {"q": "' OR 1=1 --"}}),
        ("get", "/search", {"params": {"q": "1; DROP TABLE materials;--"}}),
        ("get", "/search", {"params": {"q": "<script>alert(1)</script>"}}),
        ("get", "/search", {"params": {"q": '"><img src=x onerror=alert(1)>'}}),
        ("get", "/search", {"params": {"q": "a\x00b"}}),
        ("get", "/search", {"params": {"q": "фи\x00зика"}}),
        ("get", "/search", {"params": {"q": long_text}}),
        ("get", "/search", {"params": {"q": "()&|!':*<>%_\\"}}),
        ("get", "/search", {"params": {"q": "физика", "page": -1}}),
        ("get", "/search", {"params": {"q": "физика", "page": 10**9}}),
        ("get", "/search", {"params": {"q": "физика", "page_size": 0}}),
        ("get", "/search", {"params": {"q": "физика", "page_size": 100000}}),
        ("get", "/search", {"params": {"q": "физика", "course": 99}}),
        ("get", "/search", {"params": {"q": "физика", "type": "bogus"}}),
        ("get", "/search", {"params": {"q": "физика", "semester": -5}}),
        ("get", "/materials", {"params": {"q": "' OR 1=1 --", "page": -3}}),
        ("get", "/materials", {"params": {"q": "физика", "page_size": 10**9}}),
        ("get", "/materials", {"params": {"q": "x" * 5000}}),
        ("get", "/materials", {"params": {"q": "\x00физика"}}),
        ("get", "/materials", {"params": {"type": "bogus"}}),
        ("get", "/materials", {"params": {"status": "bogus"}}),
        ("get", "/materials", {"params": {"institute_id": 999_999_999}}),
        ("get", "/materials", {"params": {"subject_id": -1}}),
        ("get", "/autocomplete", {"params": {"kind": "../../etc/passwd", "q": "x"}}),
        ("get", "/autocomplete", {"params": {"kind": "subjects", "q": medium_text}}),
        ("get", "/autocomplete", {"params": {"kind": "teachers", "q": "<b>&\x00"}}),
        ("get", "/teachers", {"params": {"q": medium_text, "page": -1}}),
        ("get", "/teachers", {"params": {"q": "Ив\x00анов"}}),
        ("get", "/teachers", {"params": {"q": "Иванов", "page_size": 10**9}}),
        ("get", "/teachers", {"params": {"institute_number": 999, "page": 1}}),
        ("get", "/teachers/abc", {}),
        ("get", "/teachers/999999999", {}),
        ("get", "/materials/abc", {}),
        ("get", "/materials/999999999", {}),
        ("get", "/threads/abc", {}),
        ("get", "/threads/-1", {}),
        ("get", "/threads", {"params": {"category": "'; drop table threads;--"}}),
    ]
    bad: list[str] = []
    allowed = {200, 400, 404, 414, 422}
    async with httpx.AsyncClient(base_url=BASE, timeout=30.0, trust_env=False) as client:
        for method, path, kwargs in calls:
            label = f"{method.upper()} {path} {str(kwargs)[:60]}"
            try:
                response = await getattr(client, method)(path, **kwargs)
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{label} -> EXC {type(exc).__name__}")
                continue
            if response.status_code >= 500:
                bad.append(f"{label} -> {response.status_code}")
            elif response.status_code not in allowed:
                bad.append(f"{label} -> {response.status_code} (неожиданный)")

    await _reset_rl()
    async with httpx.AsyncClient(base_url=BASE, timeout=30.0, trust_env=False) as client:
        long_title = await client.post(
            "/threads", json={"title": long_text, "category": "free", "first_post": "ok"}
        )
        if long_title.status_code != 422:
            bad.append(f"POST /threads title 50KB -> {long_title.status_code}")
        nul_resp = await client.post(
            "/threads",
            json={
                "title": QA_MARK + " nul\x00 title",
                "category": "free",
                "first_post": "текст\x00 без nul",
            },
        )
        if nul_resp.status_code not in (400, 422):
            bad.append(f"POST /threads NUL -> {nul_resp.status_code} (ожидался 400/422)")
        else:
            leaked = await _db_scalar(
                "select count(*) from threads where title like :p",
                {"p": f"{QA_MARK}%nul%"},
            )
            if int(leaked or 0) > 0:
                bad.append("NUL-заголовок просочился в threads")
        report = await client.post(
            "/reports",
            data={
                "kind": "bug_report",
                "category": "other",
                "description": QA_MARK + " " + "y" * 50_000,
            },
        )
        if report.status_code not in (200, 201):
            bad.append(f"POST /reports 50KB -> {report.status_code}")
    await _reset_rl()

    from sqlalchemy import text as _sqlt
    from app.db import engine as _eng

    async with _eng.connect() as conn:
        pending_row = (
            await conn.execute(
                _sqlt(
                    "select id, title from materials "
                    "where moderation_status='pending' order by id desc limit 1"
                )
            )
        ).first()
    if pending_row:
        pending_id = int(pending_row[0])
        title = str(pending_row[1] or "")
        words = [w for w in title.replace("(", " ").replace(")", " ").split() if len(w) >= 4]
        search_term = words[0][:20] if words else title[:20]
        async with httpx.AsyncClient(base_url=BASE, timeout=30.0, trust_env=False) as client:
            anon = await client.get(
                "/materials",
                params={"q": search_term, "include_pending": "true", "page_size": 100},
            )
            admin = await client.get(
                "/materials",
                params={"q": search_term, "include_pending": "true", "page_size": 100},
                headers=ADMIN_HEADERS,
            )
            anon_ids = [item["id"] for item in (anon.json().get("items") or [])]
            admin_ids = [item["id"] for item in (admin.json().get("items") or [])]
            if pending_id in anon_ids:
                bad.append(f"pending #{pending_id} виден анониму")
            if pending_id not in admin_ids:
                bad.append(f"pending #{pending_id} не виден админу (q={search_term!r})")
    add("fuzz_inputs_no_500", not bad, "; ".join(bad)[:400])


async def check_censorship_forum(add) -> None:
    """Форум: мат/18+/наркотики/казино/угрозы → 422 без записи; ссылки → 422/approved."""
    bad: list[str] = []
    created_threads: list[int] = []
    created_posts: list[int] = []
    try:
        await _reset_rl()
        threads_before = await _db_scalar("select count(*) from threads")
        posts_before = await _db_scalar("select count(*) from posts")
        async with httpx.AsyncClient(base_url=BASE, timeout=30.0, trust_env=False) as client:
            for index, phrase in enumerate(FORBIDDEN_PHRASES):
                if index % 4 == 0:
                    await _reset_rl()
                title_resp = await client.post(
                    "/threads",
                    json={"title": phrase, "category": "free", "first_post": "обычный текст"},
                )
                if title_resp.status_code != 422:
                    bad.append(f"title {phrase!r} -> {title_resp.status_code}")
                post_resp = await client.post(
                    "/threads",
                    json={"title": "обычная тема", "category": "free", "first_post": phrase},
                )
                if post_resp.status_code != 422:
                    bad.append(f"first_post {phrase!r} -> {post_resp.status_code}")
            if await _db_scalar("select count(*) from threads") != threads_before:
                bad.append("после 422 в threads появились записи")
            if await _db_scalar("select count(*) from posts") != posts_before:
                bad.append("после 422 в posts появились записи")

            await _reset_rl()
            ok_resp = await client.post(
                "/threads",
                json={
                    "title": QA_MARK + " ветка",
                    "category": "free",
                    "first_post": "Нормальное сообщение про матанализ.",
                },
            )
            if ok_resp.status_code == 201:
                tid = int(ok_resp.json()["id"])
                created_threads.append(tid)
                for index, phrase in enumerate(FORBIDDEN_PHRASES[:3]):
                    if index:
                        await _reset_rl()
                    bad_post = await client.post(f"/threads/{tid}/posts", json={"content": phrase})
                    if bad_post.status_code != 422:
                        bad.append(f"post {phrase!r} -> {bad_post.status_code}")
            else:
                bad.append(f"создание нормальной ветки -> {ok_resp.status_code}")

            await _reset_rl()
            link_resp = await client.post(
                "/threads",
                json={
                    "title": QA_MARK + " ссылка",
                    "category": "free",
                    "first_post": "Смотрите https://bit.ly/qa-packe-test",
                },
            )
            if link_resp.status_code != 422:
                bad.append(f"ветка с bit.ly -> {link_resp.status_code} (ожидали 422)")
            leaked = await _db_scalar(
                "select count(*) from threads where title like :p", {"p": f"%{QA_MARK}%ссылка%"}
            )
            if int(leaked or 0) != 0:
                bad.append("ветка с bit.ly попала в БД")
            await _reset_rl()
            safe_resp = await client.post(
                "/threads",
                json={
                    "title": QA_MARK + " учебная ссылка",
                    "category": "free",
                    "first_post": "Конспекты: https://mai.ru/study/",
                },
            )
            if safe_resp.status_code == 201:
                safe_body = safe_resp.json()
                created_threads.append(int(safe_body["id"]))
                if safe_body.get("moderation_status") != "approved":
                    bad.append(f"белая ссылка: moderation_status={safe_body.get('moderation_status')}")
            else:
                bad.append(f"ветка с mai.ru -> {safe_resp.status_code}")
    finally:
        await _cleanup_forum(created_threads, created_posts)
    add("censorship_forum", not bad, "; ".join(bad)[:400])


async def check_censorship_ugc(add) -> None:
    """UGC: запрещённые title/description/teacher → 422 до записи в MinIO/БД."""
    bad: list[str] = []
    await _reset_rl()
    keys_before = await asyncio.to_thread(_minio_keys)
    mat_before = await _db_scalar("select count(*) from materials")
    content = ("Тестовый учебный файл для проверки цензуры UGC PackE. " * 10).encode()
    attempts = [
        {"title": "сука блядь", "description": "", "teacher": ""},
        {"title": "QA-PackE ugc", "description": "порно 18+ смотреть", "teacher": ""},
        {"title": "QA-PackE ugc", "description": "", "teacher": "казино 1xbet.com"},
    ]
    async with httpx.AsyncClient(base_url=BASE, timeout=60.0, trust_env=False) as client:
        for fields in attempts:
            response = await client.post(
                "/ugc/materials",
                data=fields,
                files={"files": ("qa-packe-censor.txt", content, "text/plain")},
            )
            if response.status_code != 422:
                bad.append(f"{fields} -> {response.status_code}")
    keys_after = await asyncio.to_thread(_minio_keys)
    mat_after = await _db_scalar("select count(*) from materials")
    if keys_after != keys_before:
        bad.append(f"MinIO изменился: +{len(keys_after - keys_before)}")
    if mat_after != mat_before:
        bad.append(f"materials +{mat_after - mat_before}")
    add("censorship_ugc_before_storage", not bad, "; ".join(bad)[:400])


async def run_all() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail or ""))
        suffix = "" if ok else f": {detail}"
        print(f"{'OK  ' if ok else 'FAIL'} {name}{suffix}", flush=True)

    checks = (
        check_access_control,
        check_fuzz_inputs,
        check_censorship_forum,
        check_censorship_ugc,
        check_censorship_ai,
        check_malicious_files,
        check_rate_limits,
        check_ssrf,
        check_integrity,
    )
    try:
        for check in checks:
            try:
                await check(add)
            except Exception as exc:  # noqa: BLE001
                add(f"{check.__name__}_exception", False, f"{type(exc).__name__}: {exc}")
    finally:
        await _final_cleanup()
    return results


def main() -> int:
    results = asyncio.run(run_all())
    failed = sum(1 for _name, ok, _detail in results if not ok)
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(results)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
