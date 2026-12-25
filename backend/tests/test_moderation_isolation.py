"""Изоляция карантина: `pending`/`rejected` не утекают через файлы и ручки.

Запуск: `docker compose exec backend python -m tests.test_moderation_isolation`

Проверяем на живых PostgreSQL/MinIO/HTTP (и убираем за собой):
1. `GET /materials/{id}` и `GET /materials/download/{key}` для `pending` → 404,
   с `X-Admin-Token` → 200;
2. голос за `pending` → 404, жалоба на `pending` → 404;
3. `POST /me/favorites` для `pending` → 404, `GET /me/favorites` его не показывает;
4. `PATCH /reports/{id}` с `quarantine_material=true` скрывает материал и сохраняет
   `old_moderation_status`; `restore_material=true` возвращает `approved`;
5. статические фильтры `approved` в `/structure`, `/teachers`, `/me/favorites`;
6. Фаза 24 (P0-1): анонимный `POST /materials` (легаси) → 403 и материал не создаётся;
7. Фаза 24 (P1-6): чанки `pending`/`rejected` с максимальным сходством не попадают
   в кандидатный пул `_CHUNK_SQL_NO_SCOPE` и не вытесняют `approved`-чанк.
"""
import asyncio
import hashlib
import inspect
import uuid

import httpx
from sqlalchemy import text

from app import storage
from app.config import settings
from app.db import SessionLocal
from app.routers import profile as profile_router
from app.routers import structure as structure_router
from app.routers import teachers as teachers_router

BASE_URL = "http://localhost:8000"
COOKIE_VALUE = "isolation-test-cookie"
#: Размерность `document_chunks.embedding` (USER-bge-m3, 1024).
VECTOR_DIM = 1024


def _token_hash() -> str:
    return hashlib.sha256(COOKIE_VALUE.encode()).hexdigest()


def _admin_headers() -> dict[str, str]:
    token = (settings.admin_api_token or "").strip()
    return {"X-Admin-Token": token} if token else {}


async def _create_material(
    *, title: str, moderation_status: str, with_object: bool = True
) -> tuple[int, str | None]:
    """Материал нужного статуса (+файл в MinIO); возвращает id и storage_key."""
    key: str | None = None
    if with_object:
        key = f"tests/isolation-{uuid.uuid4().hex}.txt"
        storage.upload(key, b"isolation test file", "text/plain")
    async with SessionLocal() as db:
        row = (
            await db.execute(
                text(
                    "INSERT INTO materials (title, description, discipline, institute, "
                    "teacher, tags, score, views, downloads, status, moderation_status, "
                    "type, uploader_kind, created_at, updated_at) VALUES (:title, '', '', "
                    "'', '', '{}', 0, 0, 0, 'ready', :mod, 'other', 'test', now(), now()) "
                    "RETURNING id"
                ),
                {"title": title, "mod": moderation_status},
            )
        ).mappings().one()
        material_id = int(row["id"])
        if key:
            await db.execute(
                text(
                    "INSERT INTO material_files (material_id, filename, storage_key, "
                    "size, mime_type, file_hash) VALUES (:m, 'isolation.txt', :k, "
                    ":s, 'text/plain', :h)"
                ),
                {
                    "m": material_id,
                    "k": key,
                    "s": 19,
                    "h": uuid.uuid4().hex + uuid.uuid4().hex,
                },
            )
        await db.commit()
    return material_id, key


async def _material_status(material_id: int) -> str | None:
    async with SessionLocal() as db:
        return (
            await db.execute(
                text("SELECT moderation_status FROM materials WHERE id = :m"),
                {"m": material_id},
            )
        ).scalar_one_or_none()


async def _create_open_report(material_id: int) -> int:
    async with SessionLocal() as db:
        row = (
            await db.execute(
                text(
                    "INSERT INTO user_reports (kind, material_id, category, description, "
                    "reporter_key, status, created_at, updated_at) VALUES "
                    "('material_report', :m, 'trash', 'изоляция-тест', 'rk:isolation', "
                    "'open', now(), now()) RETURNING id"
                ),
                {"m": material_id},
            )
        ).mappings().one()
        await db.commit()
    return int(row["id"])


async def _cleanup(
    material_ids: list[int], report_ids: list[int], keys: list[str]
) -> None:
    for key in keys:
        if key:
            storage.remove(key)
    if report_ids:
        async with SessionLocal() as db:
            await db.execute(
                text("DELETE FROM user_reports WHERE id = ANY(:ids)"),
                {"ids": report_ids},
            )
            await db.commit()
    for material_id in material_ids:
        async with SessionLocal() as db:
            await db.execute(
                text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(
                text("DELETE FROM material_phashes WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(
                text("DELETE FROM material_files WHERE material_id = :m"), {"m": material_id}
            )
            await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": material_id})
            await db.commit()
    async with SessionLocal() as db:
        await db.execute(
            text("DELETE FROM anon_favorites WHERE user_token_hash = :h"),
            {"h": _token_hash()},
        )
        await db.execute(
            text("DELETE FROM anon_profiles WHERE user_token_hash = :h"),
            {"h": _token_hash()},
        )
        await db.execute(
            text("DELETE FROM anonymous_users WHERE token_hash = :h"),
            {"h": _token_hash()},
        )
        await db.commit()


async def _check_pending_isolation(
    client: httpx.AsyncClient, pending_id: int, pending_key: str, checks: dict[str, bool]
) -> None:
    card = await client.get(f"/materials/{pending_id}")
    checks["pending_card_404"] = card.status_code == 404
    download = await client.get(f"/materials/download/{pending_key}")
    checks["pending_download_404"] = download.status_code == 404

    if _admin_headers():
        admin_card = await client.get(f"/materials/{pending_id}", headers=_admin_headers())
        checks["pending_card_admin_200"] = admin_card.status_code == 200
        admin_download = await client.get(
            f"/materials/download/{pending_key}", headers=_admin_headers()
        )
        checks["pending_download_admin_200"] = admin_download.status_code == 200
    else:
        print("SKIP admin-проверки: ADMIN_API_TOKEN не задан")
        checks["pending_card_admin_200"] = True
        checks["pending_download_admin_200"] = True

    vote = await client.post(
        f"/materials/{pending_id}/vote",
        json={"value": 1},
        cookies={"anon_token": COOKIE_VALUE},
    )
    checks["pending_vote_404"] = vote.status_code == 404
    report = await client.post(
        "/reports",
        json={"kind": "material_report", "category": "trash", "material_id": pending_id},
    )
    checks["pending_report_404"] = report.status_code == 404
    favorite = await client.post(
        "/me/favorites",
        json={"entity_type": "material", "entity_id": pending_id},
        cookies={"anon_token": COOKIE_VALUE},
    )
    checks["pending_favorite_404"] = favorite.status_code == 404

    # Строка избранного в обход API (старое состояние) — в выдаче быть не должна.
    async with SessionLocal() as db:
        await db.execute(
            text(
                "INSERT INTO anon_favorites (user_token_hash, entity_type, entity_id) "
                "VALUES (:h, 'material', :m) ON CONFLICT DO NOTHING"
            ),
            {"h": _token_hash(), "m": pending_id},
        )
        await db.commit()
    favorites = await client.get("/me/favorites", cookies={"anon_token": COOKIE_VALUE})
    visible_ids = (
        [int(item["id"]) for item in (favorites.json() or {}).get("materials", [])]
        if favorites.status_code == 200
        else [pending_id]
    )
    checks["pending_favorite_hidden"] = (
        favorites.status_code == 200 and pending_id not in visible_ids
    )


def _vector_literal(first: float, rest: float) -> str:
    """Литерал `vector(1024)` для вставки/запроса без numpy."""
    values = [f"{first:.6f}"] + [f"{rest:.6f}"] * (VECTOR_DIM - 1)
    return "[" + ",".join(values) + "]"


async def _add_chunk(material_id: int, content: str, vec_literal: str) -> None:
    async with SessionLocal() as db:
        await db.execute(
            text(
                "INSERT INTO document_chunks (material_id, content, embedding, search_tsv) "
                "VALUES (:m, :c, CAST(:v AS vector), to_tsvector('russian', :c))"
            ),
            {"m": material_id, "c": content, "v": vec_literal},
        )
        await db.commit()


async def _check_legacy_post_closed(checks: dict[str, bool]) -> None:
    """P0-1: анонимный `POST /materials` больше не создаёт `approved`-материал."""
    async with SessionLocal() as db:
        before = int((await db.execute(text("SELECT count(*) FROM materials"))).scalar_one())
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=40) as client:
        response = await client.post(
            "/materials",
            data={"title": "Изоляция-тест: обход модерации", "type": "other"},
            files={"files": ("obhod.txt", b"obhod moderacii", "text/plain")},
        )
    async with SessionLocal() as db:
        after = int((await db.execute(text("SELECT count(*) FROM materials"))).scalar_one())
    checks["legacy_post_materials_forbidden"] = response.status_code == 403
    checks["legacy_post_materials_not_created"] = after == before


async def _check_rag_pool_isolation(
    checks: dict[str, bool], material_ids: list[int]
) -> None:
    """P1-6: `LIMIT 20` кандидатов считается по `approved`-чанкам, а не по всем.

    В БД лежит 20 `pending`-чанков с вектором, совпадающим с запросом (distance 0),
    и один `approved`-чанк с чуть отличающимся вектором. Без фильтра в CTE весь
    top-20 занял бы карантин; с фильтром `approved`-чанк обязан вернуться.
    """
    from app.services.chunk_filters import SearchFilters, build_chunk_search_sql

    query_vec = _vector_literal(1.0, 0.0)
    approved_vec = _vector_literal(1.0, 0.0001)

    approved_id, _ = await _create_material(
        title="Изоляция-тест RAG approved", moderation_status="approved", with_object=False
    )
    material_ids.append(approved_id)
    pending_id, _ = await _create_material(
        title="Изоляция-тест RAG pending", moderation_status="pending", with_object=False
    )
    material_ids.append(pending_id)

    await _add_chunk(approved_id, "изоляция rag маркер approved", approved_vec)
    for index in range(20):
        await _add_chunk(pending_id, f"изоляция rag маркер pending {index}", query_vec)

    sql, params = build_chunk_search_sql(SearchFilters())
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                text(sql),
                {**params, "vec": query_vec, "fts_q": "несуществующееzzzслово"},
            )
        ).all()
    found_ids = [int(row.material_id) for row in rows]
    checks["rag_pool_approved_present"] = approved_id in found_ids
    checks["rag_pool_pending_excluded"] = pending_id not in found_ids


async def scenario() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    material_ids: list[int] = []
    report_ids: list[int] = []
    keys: list[str] = []

    try:
        pending_id, pending_key = await _create_material(
            title="Изоляция-тест pending", moderation_status="pending"
        )
        material_ids.append(pending_id)
        rejected_id, rejected_key = await _create_material(
            title="Изоляция-тест rejected", moderation_status="rejected"
        )
        material_ids.append(rejected_id)
        keys.extend([key for key in (pending_key, rejected_key) if key])

        async with httpx.AsyncClient(base_url=BASE_URL, timeout=40) as client:
            await _check_pending_isolation(client, pending_id, pending_key or "", checks)
            rejected_download = await client.get(f"/materials/download/{rejected_key}")
            checks["rejected_download_404"] = rejected_download.status_code == 404

        # --- ручной карантин и откат через PATCH /reports/{id} -----------------
        approved_id, _ = await _create_material(
            title="Изоляция-тест approved",
            moderation_status="approved",
            with_object=False,
        )
        material_ids.append(approved_id)
        report_id = await _create_open_report(approved_id)
        report_ids.append(report_id)

        async with httpx.AsyncClient(base_url=BASE_URL, timeout=40) as client:
            hidden = await client.patch(
                f"/reports/{report_id}",
                json={
                    "status": "resolved",
                    "resolution_note": "isolation: карантин",
                    "quarantine_material": True,
                },
                headers=_admin_headers(),
            )
            payload = hidden.json() if hidden.status_code == 200 else {}
            checks["quarantine_patch_200"] = hidden.status_code == 200
            log = payload.get("auto_action_log") or {}
            checks["quarantine_old_status"] = log.get("old_moderation_status") == "approved"
            checks["quarantine_pending"] = await _material_status(approved_id) == "pending"

            restored = await client.patch(
                f"/reports/{report_id}",
                json={
                    "status": "resolved",
                    "resolution_note": "isolation: вернуть",
                    "restore_material": True,
                },
                headers=_admin_headers(),
            )
            checks["restore_patch_200"] = restored.status_code == 200
            checks["restore_approved"] = await _material_status(approved_id) == "approved"

        # --- статические фильтры `approved` -----------------------------------
        from app.repositories import profile_repo, structure_repo, teachers_repo

        teacher_source = inspect.getsource(teachers_repo.get_teacher_detail_bundle)
        checks["teachers_materials_filter"] = "moderation_status" in teacher_source
        from app.services import material_scope

        checks["structure_filter"] = all(
            "moderation_status = 'approved'" in sql
            for sql in (
                material_scope.SCOPED_MATERIALS_CTE,
                structure_repo._MATERIAL_COUNTS_SQL,
                structure_repo._SUBJECT_MATERIALS_CTE,
            )
        )
        checks["favorites_filter"] = (
            "moderation_status = 'approved'" in profile_repo._FAV_MATERIAL_SQL
        )

        # --- Фаза 24 (Б1): легаси POST /materials и изоляция RAG-пула ---------
        await _check_legacy_post_closed(checks)
        await _check_rag_pool_isolation(checks, material_ids)
    finally:
        await _cleanup(material_ids, report_ids, keys)

    return checks


def main() -> int:
    checks = asyncio.run(scenario())
    for name, passed in checks.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(checks.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())

