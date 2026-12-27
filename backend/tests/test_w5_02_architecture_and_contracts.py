"""Контрактные и архитектурные тесты W5-02 (B-5.2, P2-02, P2-03).

Автономный сьют (без БД, сети, torch, celery и aiogram; подходит для CI):
1. 100% покрытие `response_model` для JSON-роутов FastAPI и явный `response_class`
   + `response_model=None` для не-JSON ручек; чистая генерация `app.openapi()`.
2. AST-чистота `backend/app/routers/*.py`: запрет прямых импортов MinIO/Redis/Celery/SQL
   и прямых вызовов методов сессии БД (`db.execute/get/add/commit/...`).
3. Бюджеты размеров распиленных модулей (`<= 650` строк) по `backend`, `scraper`, `frontend`.
4. Проверка перехода `scraper` (`ai/budget.py`, `sync_queue.py`, `storage.py`)
   на официальные SDK (`redis`, `minio`) без самописных RESP2 / AWS SigV4.
"""
from __future__ import annotations

import ast
import os
import pathlib
import sys
from typing import Iterable

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"
REPO_ROOT = BACKEND_DIR.parent

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

MAX_MODULE_LINES = 650

_NON_JSON_RESPONSE_CLASS_NAMES = frozenset(
    {
        "HTMLResponse",
        "StreamingResponse",
        "PlainTextResponse",
        "RedirectResponse",
        "FileResponse",
        "Response",
    }
)

_FORBIDDEN_ROUTER_MODULES = frozenset(
    {
        "minio",
        "redis",
        "celery",
        "app.storage",
        "app.redis_client",
        "app.worker",
    }
)

_FORBIDDEN_SQLALCHEMY_CONSTRUCTORS = frozenset({"select", "insert", "update", "delete", "text"})

_FORBIDDEN_DB_METHODS = frozenset(
    {
        "execute",
        "scalar",
        "scalars",
        "get",
        "add",
        "commit",
        "rollback",
        "flush",
        "refresh",
        "close",
    }
)


def _iter_api_routes(routes: Iterable[object]):
    from fastapi.routing import APIRoute

    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        original = getattr(route, "original_router", None)
        if original is not None and hasattr(original, "routes"):
            yield from _iter_api_routes(original.routes)
            continue
        sub = getattr(route, "routes", None)
        if sub is not None:
            yield from _iter_api_routes(sub)


def _is_non_json_response_class(resp_cls: object) -> bool:
    if resp_cls is None:
        return False
    name = getattr(resp_cls, "__name__", None)
    if name in _NON_JSON_RESPONSE_CLASS_NAMES:
        return True
    # FastAPI DefaultPlaceholder
    inner = getattr(resp_cls, "value", None)
    if inner is not None and getattr(inner, "__name__", None) in _NON_JSON_RESPONSE_CLASS_NAMES:
        return True
    return False


def test_openapi_response_models() -> None:
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
    os.environ.setdefault("MINIO_ACCESS_KEY", "test")
    os.environ.setdefault("MINIO_SECRET_KEY", "test")
    os.environ.setdefault("MINIO_BUCKET", "materials")

    from app.main import app

    api_routes = list(_iter_api_routes(app.routes))
    assert len(api_routes) >= 80, f"Ожидалось >= 80 APIRoute, получено {len(api_routes)}"

    json_no_rm: list[str] = []
    non_json_with_rm: list[str] = []
    json_ok = 0
    non_json_ok = 0

    for route in api_routes:
        methods = ",".join(sorted(route.methods or ()))
        label = f"{methods} {route.path}"
        is_non_json = _is_non_json_response_class(route.response_class)
        if is_non_json:
            if route.response_model is not None:
                non_json_with_rm.append(f"{label} -> {route.response_model!r}")
            else:
                non_json_ok += 1
        else:
            if route.response_model is None:
                json_no_rm.append(label)
            else:
                json_ok += 1

    assert not json_no_rm, f"JSON-маршруты без response_model ({len(json_no_rm)}): {json_no_rm}"
    assert not non_json_with_rm, (
        f"Не-JSON маршруты должны иметь response_model=None: {non_json_with_rm}"
    )

    schema = app.openapi()
    paths = schema.get("paths") or {}
    assert len(paths) >= 70, f"Ожидалось >= 70 paths в OpenAPI, получено {len(paths)}"
    print(
        f"  routes={len(api_routes)} json_with_rm={json_ok} "
        f"non_json={non_json_ok} openapi_paths={len(paths)}"
    )


def test_routers_ast_layer_purity() -> None:
    routers_dir = APP_DIR / "routers"
    router_files = sorted(p for p in routers_dir.glob("*.py") if p.name != "__init__.py")
    assert len(router_files) >= 15, f"Мало роутеров: {len(router_files)}"

    violations: list[str] = []
    for path in router_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(BACKEND_DIR).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if (
                        name in _FORBIDDEN_ROUTER_MODULES
                        or name.startswith(("minio.", "redis.", "celery.", "app.worker_"))
                    ):
                        violations.append(f"{rel}:{node.lineno}: запрещённый import {name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                level = node.level or 0
                imported_names = {a.name for a in node.names}
                if (
                    mod in _FORBIDDEN_ROUTER_MODULES
                    or mod.startswith(("minio.", "redis.", "celery.", "app.worker_"))
                    or (level >= 1 and mod in {"storage", "redis_client", "worker"})
                    or (level >= 1 and mod.startswith("worker_"))
                    or (
                        level >= 1
                        and mod == ""
                        and bool(imported_names & {"storage", "redis_client", "worker"})
                    )
                ):
                    violations.append(
                        f"{rel}:{node.lineno}: запрещённый from {'.' * level}{mod} import {sorted(imported_names)}"
                    )
                if mod == "sqlalchemy" or mod.startswith("sqlalchemy.sql"):
                    bad_sql = imported_names & _FORBIDDEN_SQLALCHEMY_CONSTRUCTORS
                    if bad_sql:
                        violations.append(
                            f"{rel}:{node.lineno}: прямой SQL-конструктор {sorted(bad_sql)}"
                        )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if (
                    isinstance(owner, ast.Name)
                    and owner.id == "db"
                    and node.func.attr in _FORBIDDEN_DB_METHODS
                ):
                    violations.append(f"{rel}:{node.lineno}: прямой вызов db.{node.func.attr}(...)")

    assert not violations, "Нарушения чистоты слоёв в routers/:\n" + "\n".join(violations)
    print(f"  routers_checked={len(router_files)} violations=0")


def _check_max_lines(paths: Iterable[pathlib.Path], *, label: str, max_lines: int = MAX_MODULE_LINES) -> int:
    checked = 0
    oversized: list[str] = []
    for path in paths:
        assert path.exists(), f"[{label}] отсутствует ожидаемый файл: {path}"
        lines = len(path.read_text(encoding="utf-8").splitlines())
        checked += 1
        if lines > max_lines:
            oversized.append(f"{path.as_posix()} ({lines} L > {max_lines} L)")
    assert not oversized, f"[{label}] превышен бюджет размера модуля:\n" + "\n".join(oversized)
    return checked


def test_module_size_budgets() -> None:
    import mai_common

    checked = 0
    mai_common_dir = REPO_ROOT / "shared" / "mai_common"
    if not mai_common_dir.exists():
        mai_common_dir = pathlib.Path(str(mai_common.__file__)).resolve().parent
    mai_common_files = sorted(mai_common_dir.rglob("*.py"))
    assert mai_common_files, f"нет .py файлов в {mai_common_dir}"
    checked += _check_max_lines(mai_common_files, label="mai_common")

    assert not (APP_DIR / "services" / "binary_sanitizer.py").exists(), (
        "Монолит binary_sanitizer.py должен быть удалён (заменён пакетом binary_sanitizer/)"
    )
    bs_files = sorted((APP_DIR / "services" / "binary_sanitizer").glob("*.py"))
    assert len(bs_files) >= 2, f"Ожидается пакет binary_sanitizer/, найдено: {len(bs_files)}"
    checked += _check_max_lines(bs_files, label="binary_sanitizer")

    assert not (APP_DIR / "services" / "extractors.py").exists(), (
        "Монолит extractors.py должен быть удалён (заменён пакетом extractors/)"
    )
    ext_files = sorted((APP_DIR / "services" / "extractors").glob("*.py"))
    assert len(ext_files) >= 2, f"Ожидается пакет extractors/, найдено: {len(ext_files)}"
    checked += _check_max_lines(ext_files, label="extractors")

    # Backend worker & new bot modules (всегда видимы).
    backend_worker = sorted(APP_DIR.glob("worker*.py"))
    assert len(backend_worker) >= 8, f"worker*.py слишком мало: {len(backend_worker)}"
    checked += _check_max_lines(backend_worker, label="backend_worker")

    bot_router_files = sorted((APP_DIR / "bot_routers").glob("*.py"))
    assert len(bot_router_files) >= 20, (
        f"Ожидалось >= 20 файлов в bot_routers/, найдено: {len(bot_router_files)}"
    )
    backend_bot = [APP_DIR / "bot.py", *bot_router_files]
    checked += _check_max_lines(backend_bot, label="backend_bot")

    # Фаза F.5: распиленные и обновлённые сьюты тестов бота <= 650 L (старые монолиты удалены).
    for old_mono in ("test_packf2_bot_parity.py", "test_packe_bot_live.py"):
        assert not (BACKEND_DIR / "tests" / old_mono).exists(), (
            f"Монолит {old_mono} должен быть удалён (заменён на *_part1.py / *_part2.py)"
        )
    bot_tests = [
        BACKEND_DIR / "tests" / name
        for name in (
            "test_packf2_bot_parity_part1.py",
            "test_packf2_bot_parity_part2.py",
            "test_packe_bot_live_part1.py",
            "test_packe_bot_live_part2.py",
            "test_bot_routing.py",
            "test_w4_04_bot_hardening.py",
            "test_w4_05_tma_auth.py",
            "test_tg_upload_flow.py",
            "test_f5_bot_redesign_chaos.py",
            "test_w5_02_architecture_and_contracts.py",
        )
    ]
    checked += _check_max_lines(bot_tests, label="backend_bot_tests")

    # Фаза F.3: новые модули Центра источников (backend).
    checked += _check_max_lines(
        [
            APP_DIR / "schemas_sources.py",
            APP_DIR / "schemas_knowledge.py",
            APP_DIR / "models_sources.py",
            APP_DIR / "models_knowledge.py",
            APP_DIR / "routers" / "scraper_admin.py",
            APP_DIR / "routers" / "scraper_sources.py",
            APP_DIR / "services" / "source_center_service.py",
            APP_DIR / "repositories" / "scraper_admin_repo.py",
        ],
        label="backend_f3_sources_center",
    )

    # Scraper (виден на хосте и в CI; внутри контейнера backend не смонтирован).
    scraper_root = REPO_ROOT / "scraper" / "scraper"
    if scraper_root.exists():
        assert not (scraper_root / "repository.py").exists(), (
            "Монолит scraper/scraper/repository.py должен быть удалён (заменён пакетом repository/)"
        )
        assert (scraper_root / "repository" / "__init__.py").exists(), (
            "Отсутствует пакет scraper/scraper/repository/__init__.py"
        )
        checked += _check_max_lines(
            sorted((scraper_root / "repository").glob("*.py")), label="scraper_repo"
        )
        checked += _check_max_lines(
            sorted(scraper_root.glob("scheduler*.py")), label="scraper_scheduler"
        )
        checked += _check_max_lines(
            sorted(scraper_root.glob("maintenance*.py")), label="scraper_maintenance"
        )
        checked += _check_max_lines(
            sorted((scraper_root / "ai").glob("*.py")), label="scraper_ai"
        )
        checked += _check_max_lines(
            sorted((scraper_root / "adapters").glob("github_*.py")), label="scraper_github"
        )
        checked += _check_max_lines(
            sorted((scraper_root / "tg").glob("harvester*.py")), label="scraper_harvester"
        )
        # Фаза F.3: сплиты монолитов scraper <= 650 L
        checked += _check_max_lines(
            [
                scraper_root / "__main__.py",
                *sorted((scraper_root / "cli").glob("*.py")),
                *sorted(scraper_root.glob("autoheal*.py")),
                *sorted(scraper_root.glob("crawler*.py")),
                *sorted(scraper_root.glob("web_discovery*.py")),
                *sorted(scraper_root.glob("full_sync*.py")),
                scraper_root / "adapters" / "gitlab_mai.py",
                *sorted((scraper_root / "tg").glob("*.py")),
            ],
            label="scraper_f3_splits",
        )
    else:
        print("  SKIP scraper size checks: каталог scraper не смонтирован")

    # Frontend (виден на хосте и в CI).
    fe_src = REPO_ROOT / "frontend" / "src"
    if fe_src.exists():
        checked += _check_max_lines(
            [fe_src / "api.ts", *sorted((fe_src / "api").glob("*.ts"))], label="frontend_api"
        )
        checked += _check_max_lines(
            [
                fe_src / "pages" / "TeacherDetailPage.tsx",
                *sorted((fe_src / "components" / "teachers").glob("*.tsx")),
            ],
            label="frontend_teacher",
        )
        checked += _check_max_lines(
            [
                *sorted((fe_src / "components" / "admin").glob("SourceCenter*.tsx")),
                fe_src / "components" / "admin" / "ScraperQuotasTab.tsx",
                fe_src / "components" / "admin" / "ScraperSourcesTable.tsx",
            ],
            label="frontend_f3_admin",
            max_lines=350,
        )
    else:
        print("  SKIP frontend size checks: каталог frontend не смонтирован")

    print(f"  modules_checked={checked} max_cap={MAX_MODULE_LINES}L")


def test_repo_100pct_module_size_budgets() -> None:
    """Глобальный Gate Трека C: 100% рабочих файлов <= 650 L, CR=0, UTF-8 без BOM."""
    exts = {".py", ".ts", ".tsx", ".sh"}
    excl_parts = (
        "/alembic/versions/",
        "/node_modules/",
        "/.venv/",
        "/dist/",
        "/__pycache__/",
        "/.git/",
        "/backups/",
        "/docs/",
    )

    roots: list[pathlib.Path] = [
        BACKEND_DIR / "app",
        BACKEND_DIR / "scripts",
        BACKEND_DIR / "tests",
    ]
    shared_dir = REPO_ROOT / "shared" / "mai_common"
    if not shared_dir.exists():
        import mai_common

        shared_dir = pathlib.Path(str(mai_common.__file__)).resolve().parent
    roots.append(shared_dir)

    for rel in (
        "scraper/scraper",
        "scraper/tests",
        "ml_service",
        "frontend/src",
        "frontend/tests",
        "scripts",
        ".agents/hooks",
    ):
        cand = REPO_ROOT / rel
        if cand.exists():
            roots.append(cand)

    oversized: list[str] = []
    crlf_files: list[str] = []
    bom_files: list[str] = []
    checked = 0

    for root in roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in exts:
                continue
            posix = "/" + path.as_posix().lstrip("/") + "/"
            if any(part in posix for part in excl_parts):
                continue
            raw = path.read_bytes()
            checked += 1
            if raw.startswith(b"\xef\xbb\xbf"):
                bom_files.append(path.as_posix())
            if b"\r" in raw:
                crlf_files.append(path.as_posix())
            lines = len(raw.decode("utf-8").splitlines())
            if lines > MAX_MODULE_LINES:
                oversized.append(f"{path.as_posix()} ({lines} L > {MAX_MODULE_LINES} L)")

    assert checked >= 100, f"Слишком мало файлов просканировано: {checked}"
    assert not bom_files, f"Найдены файлы с UTF-8 BOM ({len(bom_files)}):\n" + "\n".join(bom_files[:20])
    assert not crlf_files, f"Найдены файлы с CRLF ({len(crlf_files)}):\n" + "\n".join(crlf_files[:20])
    assert not oversized, f"Найдены файлы > {MAX_MODULE_LINES} L ({len(oversized)}):\n" + "\n".join(oversized[:20])
    print(f"  repo_100pct_checked={checked} max_cap={MAX_MODULE_LINES}L CR=0 BOM=False")


def test_scraper_official_sdks() -> None:
    scraper_root = REPO_ROOT / "scraper" / "scraper"
    if not scraper_root.exists():
        print("  SKIP scraper SDK checks: каталог scraper не смонтирован")
        return

    for rel in ("ai/budget.py", "sync_queue.py"):
        src = (scraper_root / rel).read_text(encoding="utf-8")
        assert "redis.Redis.from_url" in src, f"{rel}: ожидается официальный redis.Redis.from_url"
        assert "_read_reply" not in src, f"{rel}: остался самописный RESP2 _read_reply"
        assert "socket.create_connection" not in src, f"{rel}: остался raw socket.create_connection"

    storage_src = (scraper_root / "storage.py").read_text(encoding="utf-8")
    assert "minio.Minio" in storage_src or "Minio(" in storage_src, (
        "storage.py: ожидается официальный SDK minio.Minio"
    )
    for forbidden in ("def _sign(", "def _hmac(", "def _canonical_query("):
        assert forbidden not in storage_src, f"storage.py: остался ручной AWS SigV4 ({forbidden})"
    print("  scraper_sdks=redis+minio OK")


def main() -> int:
    checks = [
        ("openapi_response_models", test_openapi_response_models),
        ("routers_ast_layer_purity", test_routers_ast_layer_purity),
        ("module_size_budgets", test_module_size_budgets),
        ("repo_100pct_module_size_budgets", test_repo_100pct_module_size_budgets),
        ("scraper_official_sdks", test_scraper_official_sdks),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"OK   {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
