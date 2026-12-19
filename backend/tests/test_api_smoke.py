"""Живой HTTP-смоук бэкенда: контракты для Фазы 4 UI + регрессы на 500.

Запуск (в контейнере `backend`, строго по живому API — без импорта `app.main`):

    docker compose exec backend python -m tests.test_api_smoke
    docker compose exec backend python -m tests.test_api_smoke --with-ai   # + LLM, ~10-60 c

Проверяет то, что сломалось или отсутствовало до доводки:
* `/health/ready` (БД + Redis + MinIO);
* `GET /materials` — каталог с `total/page/page_size`;
* `/search?page=-1` и `page_size=-5` → **422** (раньше было 500 с negative OFFSET);
* `/search?type=bogus` → 400 (раньше молча пустой список);
* `Content-Disposition` при скачивании: `filename*` + ASCII-фолбэк, размер == БД;
* CORS-preflight с `Origin: http://localhost:5173`.

Файл для проверки скачивания берётся из БД (`material_files`) — это единственное
обращение к БД, чтобы не «накручивать» `views` через `GET /materials/{id}`.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re

import httpx
from sqlalchemy import text

from app.db import engine

DEFAULT_BASE_URL = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")
ORIGIN = "http://localhost:5173"
#: Токен админ-ручек. После P0-4 они fail-closed, поэтому без токена ждём 403.
ADMIN_TOKEN = os.environ.get("ADMIN_API_TOKEN") or None
#: Фаза 7A: к 12 институтам добавлен №14 «Передовая инженерная школа» (kind='school'),
#: И12 остаётся в справочнике, но помечен `is_active_schedule=false`.
EXPECTED_INSTITUTES = 13
#: L-1: `GET /stats` считает только институты с активным расписанием (без И12) — 12.
#: Раньше смоук ждал здесь 13 и падал, хотя `/tree/institutes` отдаёт все 13.
STATS_INSTITUTES = 12


class Smoke:
    """Мини-раннер: копит failures, печатает OK/FAIL по каждому условию."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.failures = 0

    def check(self, condition: bool, message: str) -> bool:
        if not condition:
            self.failures += 1
            print(f"FAIL {message}")
        return bool(condition)

    def expect(
        self,
        path: str,
        status: int = 200,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> httpx.Response | None:
        response = self.client.get(path, params=params, headers=headers or None)
        if response.status_code != status:
            self.failures += 1
            print(
                f"FAIL {path}?{params or ''}: ожидали {status}, "
                f"получили {response.status_code}: {response.text[:160]}"
            )
            return None
        return response


def check_health(smoke: Smoke) -> None:
    response = smoke.expect("/health")
    if response is not None:
        smoke.check(response.json().get("ok") is True, "/health: ok != true")

    response = smoke.expect("/health/ready")
    if response is None:
        return
    payload = response.json()
    smoke.check(payload.get("ok") is True, "/health/ready: ok != true")
    checks = payload.get("checks", {})
    for dependency in ("db", "redis", "minio"):
        smoke.check(
            checks.get(dependency) == "ok",
            f"/health/ready: {dependency}={checks.get(dependency)!r}",
        )


def check_openapi(smoke: Smoke) -> None:
    response = smoke.expect("/openapi.json")
    if response is None:
        return
    paths = response.json().get("paths", {})
    for required in (
        "/health",
        "/health/ready",
        "/materials",
        "/materials/{mid}",
        "/materials/{mid}/reprocess",
        "/materials/download/{key}",
        "/search",
        "/search/ai",
        "/tree/institutes",
        "/tree/subjects/{subject_id}/teachers",
        "/stats",
        "/scraper/health",
    ):
        smoke.check(required in paths, f"/openapi.json: нет пути {required}")
    smoke.check("get" in paths.get("/materials", {}), "GET /materials отсутствует")


def check_tree(smoke: Smoke) -> None:
    response = smoke.expect("/directory/institutes")
    institutes = response.json() if response is not None else []
    smoke.check(
        len(institutes) == EXPECTED_INSTITUTES,
        f"/directory/institutes: {len(institutes)}, ожидали {EXPECTED_INSTITUTES}",
    )
    smoke.expect("/directory/departments")
    subjects_response = smoke.expect("/directory/subjects")
    subjects = subjects_response.json() if subjects_response is not None else []

    response = smoke.expect("/tree/institutes")
    nodes = response.json() if response is not None else []
    smoke.check(
        len(nodes) == EXPECTED_INSTITUTES,
        f"/tree/institutes: {len(nodes)}, ожидали {EXPECTED_INSTITUTES}",
    )
    if nodes:
        smoke.check(
            14 in {node.get("number") for node in nodes},
            "/tree/institutes: нет Института №14 (Передовая инженерная школа)",
        )
        for field in (
            "departments_count",
            "subjects_count",
            "teachers_count",
            "materials_count",
        ):
            smoke.check(field in nodes[0], f"/tree/institutes: нет поля {field}")
        smoke.expect(f"/tree/institutes/{nodes[0]['id']}/subjects")

    if subjects:
        subject_id = subjects[0]["id"]
        response = smoke.expect(f"/tree/subjects/{subject_id}/teachers")
        if response is not None:
            body = response.json()
            smoke.check(isinstance(body, list), "/tree/subjects/{id}/teachers: не список")
            # Пагинация без смены формата ответа: total в заголовке.
            smoke.check(
                "x-total-count" in {key.lower() for key in response.headers},
                "/tree/subjects/{id}/teachers: нет заголовка X-Total-Count",
            )
        smoke.expect(f"/tree/subjects/{subject_id}/teachers", params={"page": 0}, status=422)

    response = smoke.expect("/teachers", params={"page_size": 1})
    if response is not None:
        items = response.json().get("items", [])
        smoke.check(bool(items), "/teachers: пустой список (нет преподавателей)")
        if items:
            teacher_id = items[0]["id"]
            smoke.expect(f"/tree/teachers/{teacher_id}/card")
            detail = smoke.expect(f"/tree/teachers/{teacher_id}/materials")
            if detail is not None:
                body = detail.json()
                for field in ("items", "total", "page", "page_size", "tabs"):
                    smoke.check(field in body, f"/tree/teachers/{{id}}/materials: нет {field}")
    smoke.expect("/tree/institutes/999999/subjects", status=404)
    smoke.expect("/tree/teachers/999999/card", status=404)


def check_materials(smoke: Smoke) -> None:
    response = smoke.expect("/materials")
    page = response.json() if response is not None else {}
    for field in ("items", "total", "page", "page_size"):
        smoke.check(field in page, f"GET /materials: нет поля {field}")
    smoke.check(isinstance(page.get("total"), int), "GET /materials: total не число")

    smoke.expect("/materials", params={"status": "failed"})
    smoke.expect("/materials", params={"status": "ready"})
    smoke.expect("/materials", params={"status": "bogus"}, status=400)
    smoke.expect("/materials", params={"type": "bogus"}, status=400)
    smoke.expect("/materials", params={"type": "лаба"})
    smoke.expect("/materials", params={"page": -1}, status=422)
    smoke.expect("/materials", params={"page_size": 1000}, status=422)
    smoke.expect("/materials/999999", status=404)

    # Умный русский поиск: студенческие сокращения расширяются до основ слов.
    for query, hint in (("методичка", "Методические указания"), ("лаба", "лабораторн")):
        found = smoke.expect("/materials", params={"q": query})
        if found is None:
            continue
        total = found.json().get("total", 0)
        smoke.check(total >= 1, f"/materials?q={query}: total={total}, ожидали >=1 ({hint})")


def check_material_details(smoke: Smoke) -> None:
    """Регресс: `GET /materials/{id}` отдавал 500 (MissingGreenlet на `updated_at`)."""
    checked: set[int] = set()
    for status in ("ready", "failed"):
        response = smoke.expect("/materials", params={"status": status, "page_size": 5})
        if response is None:
            continue
        for item in response.json().get("items", [])[:5]:
            material_id = int(item["id"])
            if material_id in checked:
                continue
            checked.add(material_id)
            detail = smoke.expect(f"/materials/{material_id}")
            if detail is None:
                continue
            body = detail.json()
            smoke.check(
                isinstance(body.get("files"), list),
                f"/materials/{material_id}: поле files не список",
            )
            smoke.check(
                isinstance(body.get("updated_at"), str),
                f"/materials/{material_id}: нет updated_at",
            )
    smoke.check(bool(checked), "GET /materials: не удалось набрать материалы для /{id}")


def check_directories(smoke: Smoke) -> None:
    """Каскадные справочники: предметы по институту + все преподаватели А–Я."""
    sample = smoke.expect("/tree/institutes")
    institute_id = None
    if sample is not None and sample.json():
        institute_id = sample.json()[0]["id"]

    if institute_id is not None:
        response = smoke.expect("/directory/subjects", params={"institute_id": institute_id})
        if response is not None:
            smoke.check(
                isinstance(response.json(), list),
                "/directory/subjects?institute_id: не список",
            )
        smoke.expect("/directory/subjects", params={"institute_id": 999999}, status=404)

    response = smoke.expect("/directory/teachers", params={"limit": 500})
    if response is not None:
        body = response.json()
        items = body.get("items", [])
        total = body.get("total", 0)
        smoke.check(total > 200, f"/directory/teachers: total={total}, ожидали > 200")
        # После Фазы 5 преподавателей стало больше 500 — эндпоинт отдаёт не больше
        # `limit` записей, поэтому ждём `min(total, 500)`, а не полное равенство.
        expected = min(total, 500)
        smoke.check(
            len(items) == expected,
            f"/directory/teachers: items={len(items)} != min(total, 500)={expected}",
        )
        names = [item["full_name"] for item in items]
        # Сортировка в Postgres идёт по локали ru_RU: регистр и ё не влияют, а пробел
        # считается второстепенным символом (space-ignorable). Поэтому сравниваем
        # нормализованные строки без пробелов, а не `sorted(names)`.
        def name_key(value: str) -> str:
            normalized = value.casefold().replace("ё", "е")
            return re.sub(r"[^a-zа-я0-9]", "", normalized)

        if names and len(items) == total:
            smoke.check(
                names[0] == min(names, key=name_key),
                f"/directory/teachers: первый в списке {names[0]!r} — не алфавитный минимум",
            )
            smoke.check(
                names[-1] == max(names, key=name_key),
                f"/directory/teachers: последний {names[-1]!r} — список обрезан до «Я»?",
            )
        if items:
            print(f"INFO /directory/teachers: последний в списке — {items[-1]['full_name']}")

    response = smoke.expect("/teachers", params={"institute_id": 3, "page_size": 500})
    if response is not None:
        body = response.json()
        items = body.get("items", [])
        # У института №3 преподавателей меньше 500, но проверка не должна падать,
        # если их станет больше: сравниваем с min(total, page_size).
        total = body.get("total") or 0
        smoke.check(
            len(items) == min(int(total), 500),
            f"/teachers?page_size=500: items={len(items)} != min(total, 500)={min(int(total), 500)}",
        )
        if items:
            print(f"INFO /teachers?institute_id=3: последний — {items[-1]['full_name']}")


def check_download(smoke: Smoke, file_row) -> None:
    if file_row is None:
        smoke.check(False, "material_files: нет ни одного файла для проверки скачивания")
        return

    key, filename, mime_type, size = file_row
    response = smoke.expect(f"/materials/download/{key}")
    if response is None:
        return

    disposition = response.headers.get("content-disposition", "")
    smoke.check(
        response.headers.get("x-content-type-options") == "nosniff",
        f"ответ скачивания без X-Content-Type-Options: nosniff ({response.headers.get('x-content-type-options')!r})",
    )
    smoke.check(
        "filename*=UTF-8''" in disposition,
        f"Content-Disposition без filename*= (кириллица): {disposition!r}",
    )
    smoke.check(
        'filename="' in disposition,
        f"Content-Disposition без ASCII-фолбэка filename=: {disposition!r}",
    )
    smoke.check(
        disposition.startswith("attachment"),
        f"по умолчанию /materials/download должен отдавать attachment: {disposition!r}",
    )
    if (mime_type or "").lower().startswith("application/pdf"):
        inline_resp = smoke.expect(f"/materials/download/{key}", params={"inline": 1})
        if inline_resp is not None:
            smoke.check(
                inline_resp.headers.get("content-disposition", "").startswith("inline"),
                "?inline=1 для PDF должен отдавать inline",
            )
            smoke.check(
                inline_resp.headers.get("x-content-type-options") == "nosniff",
                "?inline=1 для PDF должен содержать X-Content-Type-Options: nosniff",
            )
    smoke.check(
        len(response.content) == int(size),
        f"скачано {len(response.content)} байт, в БД {size} ({filename})",
    )

    attachment = smoke.expect(f"/materials/download/{key}", params={"download": 1})
    if attachment is not None:
        smoke.check(
            attachment.headers.get("content-disposition", "").startswith("attachment"),
            "?download=1 должен отдавать attachment",
        )

    smoke.expect("/materials/download/nope", status=404)


def check_search(smoke: Smoke) -> None:
    response = smoke.expect("/search")
    if response is not None:
        body = response.json()
        for field in ("items", "total", "page", "page_size"):
            smoke.check(field in body, f"/search: нет поля {field}")

    # Регресс аудита: отрицательные page/page_size давали 500 (negative OFFSET).
    smoke.expect("/search", params={"page": -1}, status=422)
    smoke.expect("/search", params={"page_size": -5}, status=422)
    smoke.expect("/search", params={"page_size": 1000}, status=422)
    # Тип нормализуется: мусор → 400, «лаба» → lab.
    smoke.expect("/search", params={"type": "bogus"}, status=400)
    smoke.expect("/search", params={"type": "лаба"})
    smoke.expect("/search/ai", status=422)  # q обязателен
    smoke.expect("/search/ai", params={"q": "test", "material_type": "bogus"}, status=400)


def check_cors(smoke: Smoke) -> None:
    response = smoke.client.options(
        "/search",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET"},
    )
    smoke.check(
        response.status_code in (200, 204),
        f"CORS preflight: статус {response.status_code}",
    )
    smoke.check(
        response.headers.get("access-control-allow-origin") == ORIGIN,
        f"CORS: Allow-Origin={response.headers.get('access-control-allow-origin')!r}",
    )


def check_scraper(smoke: Smoke) -> None:
    """Админ-ручки `/scraper/*` — fail-closed (аудит P0-4).

    С настроенным `ADMIN_API_TOKEN` они отдают 200 только с заголовком
    `X-Admin-Token`, без него — 403. Раньше смоук ждал 200 без токена и падал.
    """
    paths = ("/scraper/health", "/scraper/sources", "/scraper/runs", "/scraper/moderation")
    if not ADMIN_TOKEN:
        for path in paths:
            smoke.expect(path, status=403)
        print("INFO /scraper/*: ADMIN_API_TOKEN не задан — проверен fail-closed (403)")
        return

    headers = {"X-Admin-Token": ADMIN_TOKEN}
    for path in paths:
        smoke.expect(path, headers=headers)
    smoke.expect("/scraper/moderation", status=403)


def check_stats(smoke: Smoke) -> None:
    """P1-6: живые счётчики стенда для главной и дерева."""
    response = smoke.expect("/stats")
    if response is None:
        return
    body = response.json()
    for field in ("materials", "teachers", "teachers_with_profile", "institutes", "articles"):
        smoke.check(field in body, f"/stats: нет поля {field}")
    smoke.check(
        body.get("institutes") == STATS_INSTITUTES,
        f"/stats: institutes={body.get('institutes')} (L-1: ожидали {STATS_INSTITUTES})",
    )
    smoke.check(
        isinstance(body.get("teachers"), int) and body["teachers"] > 0,
        f"/stats: teachers={body.get('teachers')}",
    )


def check_ai(smoke: Smoke) -> None:
    """Дорогая проверка (LLM + эмбеддинги) — только с флагом `--with-ai`."""
    response = smoke.client.get("/search/ai", params={"q": "что такое физика"}, timeout=180.0)
    if response.status_code != 200:
        smoke.check(False, f"/search/ai: {response.status_code} {response.text[:160]}")
        return
    body = response.json()
    for field in (
        "answer",
        "sources",
        "teachers",
        "knowledge_articles",
        "applied_context",
        "requested_context",
        "context_fallback",
        "debug_context",
    ):
        smoke.check(field in body, f"/search/ai: нет поля {field}")
    smoke.check(isinstance(body.get("answer"), str), "/search/ai: answer не строка")


async def first_file():
    """(storage_key, filename, mime_type, size) первого файла — фикстура для скачивания."""
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT storage_key, filename, mime_type, size "
                    "FROM material_files ORDER BY id LIMIT 1"
                )
            )
        ).first()


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Живой HTTP-смоук бэкенда")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="адрес API")
    parser.add_argument("--with-ai", action="store_true", help="проверить /search/ai (LLM)")
    args = parser.parse_args(argv)

    file_row = await first_file()
    with httpx.Client(base_url=args.base_url, timeout=60.0, follow_redirects=True) as client:
        smoke = Smoke(client)
        check_health(smoke)
        check_openapi(smoke)
        check_tree(smoke)
        check_materials(smoke)
        check_material_details(smoke)
        check_directories(smoke)
        check_download(smoke, file_row)
        check_search(smoke)
        check_cors(smoke)
        check_scraper(smoke)
        check_stats(smoke)
        if args.with_ai:
            check_ai(smoke)

    if smoke.failures:
        print(f"РЕЗУЛЬТАТ: FAIL ({smoke.failures} проблем)")
        return 2
    print("РЕЗУЛЬТАТ: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
