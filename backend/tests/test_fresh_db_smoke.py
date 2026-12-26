"""Сквозной smoke-тест чистой PostgreSQL 16 + pgvector (Трек A.4, CI `fresh-db-smoke`).

Запускается ПОСЛЕ `alembic upgrade head` и `python -m app.seeds.mai_directory` на пустой БД
(без `torch`, `onnxruntime`, `ml-service` и вызовов LLM):
1. `alembic_version` == единственный head (`ScriptDirectory.get_heads()`).
2. Все таблицы ORM, расширения `vector`/`pg_trgm`, `>= 57` FK с `0` неиндексированных и
   работающий триггер `trg_materials_sync_search_tsv`.
3. Наполнение справочников `mai_directory` (`institutes >= 12`, `departments >= 70`, `subjects >= 24`).
4. 11 публичных GET-эндпоинтов через ASGI (`httpx.ASGITransport`) -> `200 OK` и валидные схемы.
5. Отсутствие `torch`, `onnxruntime`, `sentence_transformers` в `sys.modules`.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    _shared = BACKEND_DIR.parent / "shared"
    if (_shared / "mai_common" / "__init__.py").is_file():
        sys.path.insert(0, str(_shared))

import httpx  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import models  # noqa: F401, E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.redis_client import close_async_redis, close_sync_redis  # noqa: E402
from app.schemas import MaterialPageOut, SearchResponse, StatsOut, ThreadOut  # noqa: E402
from app.schemas_api import HealthOut, PowChallengeOut  # noqa: E402
from app.schemas_knowledge import (  # noqa: E402
    InstituteNodeOut,
    InstituteOut,
    SubjectOut,
    TeacherListOut,
)
from app.schemas_structure import InstituteStructureOut  # noqa: E402

FORBIDDEN_ML_MODULES = frozenset({"torch", "onnxruntime", "sentence_transformers"})
REQUIRED_TABLES = frozenset({
    "institutes", "departments", "subjects", "teachers", "materials", "material_files",
    "document_chunks", "material_applicability", "material_phashes", "outbox_events",
    "threads", "posts", "user_reports", "study_programs", "study_groups",
})
SQL_UNINDEXED_FKS = """
WITH fk AS (
    SELECT con.conname, con.conrelid, con.conrelid::regclass::text AS table_name, con.conkey
    FROM pg_constraint con JOIN pg_namespace ns ON ns.oid = con.connamespace
    WHERE con.contype = 'f' AND ns.nspname = 'public'
)
SELECT fk.table_name, fk.conname FROM fk
WHERE NOT EXISTS (
    SELECT 1 FROM pg_index idx
    WHERE idx.indrelid = fk.conrelid AND idx.indisvalid
      AND (string_to_array(idx.indkey::text, ' ')::int2[])[1:array_length(fk.conkey, 1)] = fk.conkey
)
ORDER BY fk.table_name, fk.conname
"""


async def check_alembic_head_matches_current() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert len(heads) == 1, f"Ожидался 1 Alembic head, получено: {heads}"
    async with SessionLocal() as db:
        current = [str(r[0]) for r in (await db.execute(text("SELECT version_num FROM alembic_version"))).all()]
    assert current == heads, f"alembic current={current} != heads={heads}"
    print(f"  head={heads[0]}")


async def check_schema_extensions_fks_and_trigger() -> None:
    expected = set(Base.metadata.tables.keys()) | {"alembic_version"} | REQUIRED_TABLES
    async with SessionLocal() as db:
        db_tables = {
            str(r[0])
            for r in (await db.execute(text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"))).all()
        }
        missing = sorted(expected - db_tables)
        assert not missing, f"Отсутствуют таблицы в схеме public: {missing}"

        exts = {str(r[0]) for r in (await db.execute(text("SELECT extname FROM pg_extension"))).all()}
        assert {"vector", "pg_trgm"} <= exts, f"Не хватает расширений: { {'vector', 'pg_trgm'} - exts }"

        total_fks = int(
            (await db.execute(text(
                "SELECT count(*) FROM pg_constraint con JOIN pg_namespace ns ON ns.oid = con.connamespace "
                "WHERE con.contype = 'f' AND ns.nspname = 'public'"
            ))).scalar_one()
        )
        assert total_fks >= 57, f"Ожидалось >= 57 FK, найдено: {total_fks}"
        unindexed = (await db.execute(text(SQL_UNINDEXED_FKS))).all()
        assert not unindexed, f"Неиндексированные FK: {unindexed}"

        trig = (await db.execute(text(
            "SELECT tgname FROM pg_trigger WHERE tgname = 'trg_materials_sync_search_tsv' "
            "AND NOT tgisinternal AND tgenabled <> 'D'"
        ))).scalar_one_or_none()
        assert trig == "trg_materials_sync_search_tsv", "Триггер trg_materials_sync_search_tsv не активен"

        try:
            mid = (await db.execute(text(
                "INSERT INTO materials (title, description, discipline, institute, teacher, tags, "
                "status, moderation_status, type, content_text, source_kind, title_source, views, downloads, score) "
                "VALUES ('Исходный заголовок', 'Описание', 'Физика', '', '', ARRAY[]::varchar[], "
                "'ready', 'pending', 'lecture', 'Уникальноесловоконтента smoke', 'digital', 'manual', 0, 0, 0) RETURNING id"
            ))).scalar_one()
            await db.execute(text("UPDATE materials SET title = 'Обновлённоеназвание smoke' WHERE id = :id"), {"id": mid})
            ok_tsv = (await db.execute(text(
                "SELECT search_tsv @@ plainto_tsquery('russian', 'Обновлённоеназвание'), "
                "search_tsv @@ plainto_tsquery('russian', 'Уникальноесловоконтента') "
                "FROM materials WHERE id = :id"
            ), {"id": mid})).fetchone()
            assert ok_tsv == (True, True), f"Триггер search_tsv отработал неверно: {ok_tsv}"
        finally:
            await db.rollback()
    print(f"  tables={len(db_tables)} fks={total_fks}/{total_fks} exts=vector,pg_trgm")


async def check_mai_directory_seed_counts() -> None:
    async with SessionLocal() as db:
        inst = int((await db.execute(text("SELECT count(*) FROM institutes"))).scalar_one())
        deps = int((await db.execute(text("SELECT count(*) FROM departments"))).scalar_one())
        subj = int((await db.execute(text("SELECT count(*) FROM subjects"))).scalar_one())
    assert inst >= 12, f"institutes={inst} < 12"
    assert deps >= 70, f"departments={deps} < 70"
    assert subj >= 24, f"subjects={subj} < 24"
    print(f"  institutes={inst} departments={deps} subjects={subj}")


def _assert_ok(out: HealthOut) -> None:
    assert out.ok is True, out


def _assert_stats(out: StatsOut) -> None:
    assert out.institutes >= 12, out


def _assert_len(items: list, min_len: int) -> None:
    assert len(items) >= min_len, f"len={len(items)} < {min_len}"


def _validate_pow(data: object, headers: httpx.Headers) -> None:
    out = PowChallengeOut.model_validate(data)
    assert out.algorithm == "SHA-256", out
    assert "no-store" in headers.get("cache-control", "").lower(), headers.get("cache-control")


async def check_asgi_public_endpoints_and_schemas() -> None:
    specs = [
        ("/health/live", {}, lambda d, _h: _assert_ok(HealthOut.model_validate(d))),
        ("/stats", {}, lambda d, _h: _assert_stats(StatsOut.model_validate(d))),
        ("/directory/institutes", {}, lambda d, _h: _assert_len(TypeAdapter(list[InstituteOut]).validate_python(d), 12)),
        ("/directory/subjects", {}, lambda d, _h: _assert_len(TypeAdapter(list[SubjectOut]).validate_python(d), 24)),
        ("/tree/institutes", {}, lambda d, _h: _assert_len(TypeAdapter(list[InstituteNodeOut]).validate_python(d), 12)),
        ("/structure/institutes", {}, lambda d, _h: _assert_len(TypeAdapter(list[InstituteStructureOut]).validate_python(d), 12)),
        ("/materials", {}, lambda d, _h: MaterialPageOut.model_validate(d)),
        ("/teachers", {}, lambda d, _h: TeacherListOut.model_validate(d)),
        ("/threads", {}, lambda d, _h: TypeAdapter(list[ThreadOut]).validate_python(d)),
        ("/auth/pow-challenge", {}, _validate_pow),
        ("/search", {"q": "физика"}, lambda d, _h: SearchResponse.model_validate(d)),
    ]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for path, params, validator in specs:
            resp = await client.get(path, params=params)
            assert resp.status_code == 200, f"GET {path} {params}: {resp.status_code} {resp.text[:200]}"
            validator(resp.json(), resp.headers)
    print(f"  endpoints_ok={len(specs)}/{len(specs)}")


async def check_no_ml_imports() -> None:
    bad = sorted(FORBIDDEN_ML_MODULES & {name.split(".")[0] for name in sys.modules})
    assert not bad, f"Обнаружены запрещённые ML-модули в sys.modules: {bad}"


async def _run_all() -> int:
    checks = [
        ("alembic_head_matches_current", check_alembic_head_matches_current),
        ("schema_extensions_fks_and_trigger", check_schema_extensions_fks_and_trigger),
        ("mai_directory_seed_counts", check_mai_directory_seed_counts),
        ("asgi_public_endpoints_and_schemas", check_asgi_public_endpoints_and_schemas),
        ("no_ml_imports", check_no_ml_imports),
    ]
    failed = 0
    try:
        for name, fn in checks:
            try:
                await fn()
                print(f"OK   {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    finally:
        await close_async_redis()
        close_sync_redis()
        await engine.dispose()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks) - failed}/{len(checks)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run_all()))
