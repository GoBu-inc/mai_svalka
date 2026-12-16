"""Пакет G: OpenGraph-превью ссылок для мессенджеров (живой прогон через backend).

Запуск: `docker compose exec -T backend python -m tests.test_packg_og`
(также совместим с `pytest`: функции `test_*` без фикстур).

Что проверяем:
* реальные `approved` материал/преподаватель/ветка отдают og:title и og:description;
* все динамические строки экранируются (`<>&\"`) — разметка в meta не проходит;
* `pending`/`rejected` материал и `pending`-ветка НЕ утекают в превью
  (возвращается нейтральный общий шаблон без названия);
* e-mail/контакты в `og:description` не попадают (маска `mask_contacts`);
* `og:url` строится от публичного хоста (`PUBLIC_WEB_URL` / `Host` от Caddy),
  а не от зашитого `localhost`;
* `deploy/Caddyfile` маршрутизирует ботов-превью на `/og/...` (статическая
  проверка, если корень репозитория смонтирован).

После прогона тест удаляет все созданные записи БД.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import uuid
from pathlib import Path

import httpx
from sqlalchemy import text

from app.db import SessionLocal

BASE_URL = "http://127.0.0.1:8000"
MARKER = "QA-PackG"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
DEFAULT_TITLE = "STUDENT DUMP — база знаний студентов МАИ"
UA_BOTS = ("TelegramBot", "Slackbot", "WhatsApp", "vkShare", "Discordbot", "Twitterbot")


def _meta(html_doc: str, key: str) -> str:
    """Значение `<meta property|name="key" content="...">` (как в сыром HTML)."""
    match = re.search(
        rf'<meta (?:property|name)="{re.escape(key)}" content="([^"]*)">', html_doc
    )
    assert match, f"в ответе нет meta {key}"
    return match.group(1)


def _repo_root() -> Path | None:
    for candidate in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
        if (candidate / "deploy" / "Caddyfile").is_file():
            return candidate
    return None


def _insert_material_sql() -> str:
    return (
        "INSERT INTO materials (title, description, discipline, institute, teacher, tags, "
        "score, views, downloads, status, moderation_status, type, uploader_kind, "
        "created_at, updated_at) VALUES (:title, :description, :discipline, :institute, '', "
        "'{}'::text[], 0, 0, 0, 'ready', :status, :mtype, 'test', now(), now()) RETURNING id"
    )


def _insert_thread_sql() -> str:
    return (
        "INSERT INTO threads (title, category, moderation_status, created_at, updated_at) "
        "VALUES (:title, 'free', :status, now(), now()) RETURNING id"
    )


def _insert_teacher_sql() -> str:
    return (
        "INSERT INTO teachers (full_name, surname, normalized_name, department_id, "
        "subjects_json, aliases, reviews_count, teaching_style, created_at, updated_at) "
        "VALUES (:full_name, :surname, :normalized, NULL, CAST(:subjects AS jsonb), "
        "'[]'::jsonb, 0, :style, now(), now()) RETURNING id"
    )


async def _scenario() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    created_materials: list[int] = []
    created_teachers: list[int] = []
    created_threads: list[int] = []
    suffix = uuid.uuid4().hex[:8]

    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=30.0) as client:
            # --- 1. Реальные approved-записи из БД ---------------------------
            async with SessionLocal() as db:
                material_id = (
                    await db.execute(
                        text(
                            "SELECT id, title FROM materials "
                            "WHERE moderation_status = 'approved' "
                            "AND title IS NOT NULL AND title <> '' "
                            "ORDER BY id LIMIT 1"
                        )
                    )
                ).first()
                teacher_id = (
                    await db.execute(
                        text(
                            "SELECT id, full_name FROM teachers "
                            "WHERE full_name IS NOT NULL ORDER BY reviews_count DESC, id LIMIT 1"
                        )
                    )
                ).first()
            assert material_id is not None, "в БД нет approved-материалов"
            assert teacher_id is not None, "в БД нет преподавателей"

            response = await client.get(f"/og/m/{int(material_id[0])}")
            checks["material_status_200"] = response.status_code == 200
            checks["material_content_type"] = response.headers.get(
                "content-type", ""
            ).startswith("text/html")
            doc = response.text
            title = html.unescape(_meta(doc, "og:title"))
            description = html.unescape(_meta(doc, "og:description"))
            checks["material_title"] = str(material_id[1])[:40] in title
            checks["material_og_type_article"] = _meta(doc, "og:type") == "article"
            checks["material_twitter_card"] = _meta(doc, "twitter:card") == "summary"
            checks["material_description_present"] = bool(description.strip())
            checks["material_og_url"] = _meta(doc, "og:url").endswith(f"/m/{int(material_id[0])}")
            checks["material_url_no_localhost"] = "localhost" not in _meta(doc, "og:url")

            response = await client.get(f"/og/teachers/{int(teacher_id[0])}")
            checks["teacher_status_200"] = response.status_code == 200
            doc = response.text
            full_name = str(teacher_id[1])
            og_title = html.unescape(_meta(doc, "og:title"))
            og_description = html.unescape(_meta(doc, "og:description"))
            checks["teacher_title"] = full_name[:50] in og_title
            checks["teacher_og_type_profile"] = _meta(doc, "og:type") == "profile"
            checks["teacher_description_present"] = bool(og_description.strip())
            checks["teacher_no_email"] = not (
                EMAIL_RE.search(og_description) or EMAIL_RE.search(og_title)
            )
            checks["teacher_url_no_localhost"] = "localhost" not in _meta(doc, "og:url")

            # --- 2. Общее превью ---------------------------------------------
            response = await client.get("/og/default")
            checks["default_status_200"] = response.status_code == 200
            doc = response.text
            checks["default_title"] = html.unescape(_meta(doc, "og:title")) == DEFAULT_TITLE
            default_description = html.unescape(_meta(doc, "og:description"))
            checks["default_counts"] = ("материал" in default_description) and any(
                char.isdigit() for char in default_description
            )
            checks["default_og_image_absolute"] = _meta(doc, "og:image").startswith("http")

            # --- 3. pending/rejected/несуществующие не утекают ----------------
            async with SessionLocal() as db:
                pending_id = int(
                    (
                        await db.execute(
                            text(_insert_material_sql()),
                            {
                                "title": f"{MARKER} СЕКРЕТНЫЙ-КАРАНТИН-{suffix}",
                                "description": "черновик на модерации",
                                "discipline": "Скрытая дисциплина",
                                "institute": "Скрытый институт",
                                "status": "pending",
                                "mtype": "lecture",
                            },
                        )
                    ).scalar_one()
                )
                rejected_id = int(
                    (
                        await db.execute(
                            text(_insert_material_sql()),
                            {
                                "title": f"{MARKER} СЕКРЕТНЫЙ-ОТКЛОНЁН-{suffix}",
                                "description": "отклонено цензурой",
                                "discipline": "Скрытая дисциплина",
                                "institute": "Скрытый институт",
                                "status": "rejected",
                                "mtype": "lecture",
                            },
                        )
                    ).scalar_one()
                )
                await db.commit()
            created_materials.extend([pending_id, rejected_id])

            for label, target in (
                ("pending", pending_id),
                ("rejected", rejected_id),
                ("missing", 990_000_000),
            ):
                response = await client.get(f"/og/m/{target}")
                doc = response.text
                checks[f"hidden_{label}_status_200"] = response.status_code == 200
                checks[f"hidden_{label}_no_leak"] = (
                    MARKER not in doc and "СЕКРЕТНЫЙ" not in doc and "Скрыт" not in doc
                )
                checks[f"hidden_{label}_neutral_title"] = (
                    html.unescape(_meta(doc, "og:title")) == DEFAULT_TITLE
                )
                checks[f"hidden_{label}_neutral_description"] = (
                    "недоступен" in html.unescape(_meta(doc, "og:description"))
                )

            # --- 4. Экранирование и маска контактов в материале ---------------
            evil_title = f'{MARKER} <script>alert("x")</script> & "кавычки" {suffix}'
            evil_description = "Секретный e-mail student.leak@example.com и <b>жирный</b>"
            async with SessionLocal() as db:
                evil_id = int(
                    (
                        await db.execute(
                            text(_insert_material_sql()),
                            {
                                "title": evil_title,
                                "description": evil_description,
                                "discipline": "Физика <script>&\"",
                                "institute": "Институт №3",
                                "status": "approved",
                                "mtype": "lecture",
                            },
                        )
                    ).scalar_one()
                )
                await db.commit()
            created_materials.append(evil_id)

            response = await client.get(f"/og/m/{evil_id}")
            doc = response.text
            checks["escape_status_200"] = response.status_code == 200
            checks["escape_no_raw_script"] = "<script>" not in doc and "<b>" not in doc
            checks["escape_title_entities"] = (
                "&lt;script&gt;" in _meta(doc, "og:title")
                and "&amp;" in _meta(doc, "og:title")
                and "&quot;" in _meta(doc, "og:title")
            )
            checks["escape_description_entities"] = (
                "&lt;script&gt;" in _meta(doc, "og:description")
                and "&quot;" in _meta(doc, "og:description")
            )
            checks["escape_no_email_anywhere"] = not EMAIL_RE.search(doc)
            checks["escape_email_masked"] = "student.leak" not in doc
            checks["escape_title_contains_name"] = (
                MARKER in html.unescape(_meta(doc, "og:title"))
            )

            # --- 5. Преподаватель: экранирование и отсутствие ПДн ------------
            teacher_subjects = json.dumps(
                [
                    'Физика <тест> & "x"',
                    "почта teacher.leak@example.com",
                    "Термех",
                    "Лишний предмет сверх трёх",
                ],
                ensure_ascii=False,
            )
            async with SessionLocal() as db:
                evil_teacher_id = int(
                    (
                        await db.execute(
                            text(_insert_teacher_sql()),
                            {
                                "full_name": f'{MARKER} Петров <b>&" {suffix}',
                                "surname": f"Петров{suffix}",
                                "normalized": f"{MARKER.lower()}-{suffix}",
                                "subjects": teacher_subjects,
                                "style": "строгий <script>",
                            },
                        )
                    ).scalar_one()
                )
                await db.commit()
            created_teachers.append(evil_teacher_id)

            response = await client.get(f"/og/teachers/{evil_teacher_id}")
            doc = response.text
            checks["teacher_escape_no_raw_html"] = "<b>" not in doc and "<script>" not in doc
            checks["teacher_escape_entities"] = (
                "&lt;b&gt;" in _meta(doc, "og:title")
                and "&amp;" in _meta(doc, "og:title")
                and "&quot;" in _meta(doc, "og:title")
            )
            checks["teacher_escape_description_entities"] = (
                "&lt;тест&gt;" in _meta(doc, "og:description")
            )
            checks["teacher_no_email_anywhere"] = not EMAIL_RE.search(doc)
            checks["teacher_email_masked"] = "teacher.leak" not in doc
            checks["teacher_og_url_has_id"] = _meta(doc, "og:url").endswith(
                f"/teachers/{evil_teacher_id}"
            )

            # --- 6. Форум: только approved-ветки и approved-посты ------------
            async with SessionLocal() as db:
                thread_id = int(
                    (
                        await db.execute(
                            text(_insert_thread_sql()),
                            {
                                "title": f'{MARKER} Ветка <i>&" {suffix}',
                                "status": "approved",
                            },
                        )
                    ).scalar_one()
                )
                await db.execute(
                    text(
                        "INSERT INTO posts (thread_id, content, moderation_status, created_at) "
                        "VALUES (:t, :c, 'approved', now())"
                    ),
                    {
                        "t": thread_id,
                        "c": "Начало обсуждения <script>x</script> "
                        "почта thread.leak@example.com",
                    },
                )
                await db.execute(
                    text(
                        "INSERT INTO posts (thread_id, content, moderation_status, created_at) "
                        "VALUES (:t, :c, 'pending', now())"
                    ),
                    {"t": thread_id, "c": f"{MARKER} СЕКРЕТНЫЙ-PENDING-ОТВЕТ"},
                )
                pending_thread_id = int(
                    (
                        await db.execute(
                            text(_insert_thread_sql()),
                            {
                                "title": f"{MARKER} СЕКРЕТНАЯ-ВЕТКА-{suffix}",
                                "status": "pending",
                            },
                        )
                    ).scalar_one()
                )
                await db.commit()
            created_threads.extend([thread_id, pending_thread_id])

            response = await client.get(f"/og/forum/{thread_id}")
            doc = response.text
            checks["forum_status_200"] = response.status_code == 200
            checks["forum_no_raw_html"] = "<script>" not in doc and "<i>" not in doc
            checks["forum_title_entities"] = (
                "&lt;i&gt;" in _meta(doc, "og:title") and "&quot;" in _meta(doc, "og:title")
            )
            forum_description = _meta(doc, "og:description")
            checks["forum_description_snippet"] = "Начало обсуждения" in forum_description
            checks["forum_description_answers"] = "ответов: 1" in forum_description
            checks["forum_pending_post_hidden"] = "СЕКРЕТНЫЙ" not in doc
            checks["forum_no_email"] = not EMAIL_RE.search(doc)
            checks["forum_email_masked"] = "thread.leak" not in doc

            response = await client.get(f"/og/forum/{pending_thread_id}")
            doc = response.text
            checks["forum_pending_neutral"] = (
                MARKER not in doc
                and "СЕКРЕТНАЯ" not in doc
                and html.unescape(_meta(doc, "og:title")) == DEFAULT_TITLE
            )
            response = await client.get("/og/forum/990000000")
            checks["forum_missing_neutral"] = (
                html.unescape(_meta(response.text, "og:title")) == DEFAULT_TITLE
            )

            # --- 7. og:url от публичного Host (как за Caddy) ------------------
            response = await client.get(
                f"/og/m/{int(material_id[0])}",
                headers={"Host": "dump.example.com", "X-Forwarded-Proto": "https"},
            )
            checks["og_url_public_host"] = (
                _meta(response.text, "og:url")
                == f"https://dump.example.com/m/{int(material_id[0])}"
            )
            checks["og_url_public_no_localhost"] = "127.0.0.1:8000" not in _meta(
                response.text, "og:url"
            )
    finally:
        async with SessionLocal() as db:
            for tid in created_threads:
                await db.execute(text("DELETE FROM posts WHERE thread_id = :t"), {"t": tid})
                await db.execute(text("DELETE FROM threads WHERE id = :t"), {"t": tid})
            for mid in created_materials:
                await db.execute(
                    text("DELETE FROM material_files WHERE material_id = :m"), {"m": mid}
                )
                await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": mid})
            for teacher_ref in created_teachers:
                await db.execute(
                    text("DELETE FROM teacher_reviews WHERE teacher_id = :t"),
                    {"t": teacher_ref},
                )
                await db.execute(text("DELETE FROM teachers WHERE id = :t"), {"t": teacher_ref})
            await db.commit()
    return checks


def test_og_live() -> None:
    checks = asyncio.run(_scenario())
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, f"OG-превью: {failed} ({checks})"


def test_caddyfile_routes() -> None:
    root = _repo_root()
    if root is None:
        print("SKIP caddy_og: корень репозитория не смонтирован в контейнер")
        return
    caddy = (root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    for marker in (
        "rewrite * /og{http.request.uri.path}",
        "rewrite * /og/default",
        "path_regexp ^/m/\\d+$",
        "path_regexp ^/teachers/\\d+$",
        "path_regexp ^/forum/\\d+$",
        "header_regexp User-Agent",
    ):
        assert marker in caddy, marker
    for bot in UA_BOTS:
        assert bot in caddy, bot
    assert "localhost" not in caddy and "127.0.0.1" not in caddy


CHECKS = [
    ("og_live", test_og_live),
    ("caddyfile_routes", test_caddyfile_routes),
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





