"""Часть 2 автотестов W1-05 (`test_w1_05_limits_tokens_and_prod.py`): votes и prod compose/backups."""
from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import subprocess
import uuid
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError

from app import auth
from app.config import settings
from app.redis_client import close_async_redis, get_sync_redis
from app.schemas import VoteIn
from app.services.rate_limit import RateLimiter


def _repo_root() -> pathlib.Path | None:
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "docker-compose.prod.yml").is_file() and (parent / "scripts" / "backup.sh").is_file():
            return parent
    return None


def _redis_available() -> bool:
    url = str(settings.redis_url or "").strip()
    if not url.startswith(("redis://", "rediss://")):
        return False
    try:
        client = get_sync_redis(url, decode_responses=True)
        return bool(client.ping())
    except Exception:  # noqa: BLE001
        return False


def _pg_available() -> bool:
    try:
        from sqlalchemy import create_engine, text

        url = settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        finally:
            eng.dispose()
    except Exception:  # noqa: BLE001
        return False


def _delete_redis_keys(patterns_or_keys: list[str]) -> None:
    try:
        client = get_sync_redis(settings.redis_url, decode_responses=True)
        for item in patterns_or_keys:
            if "*" in item:
                keys = list(client.scan_iter(match=item, count=200))
                if keys:
                    client.delete(*keys)
            else:
                client.delete(item)
    except Exception:  # noqa: BLE001
        pass


def test_atomic_votes_and_schema() -> bool:
    for valid in (-1, 0, 1):
        assert VoteIn(value=valid).value == valid
    for invalid in (5, -2, 2):
        rejected = False
        try:
            VoteIn(value=invalid)
        except ValidationError:
            rejected = True
        assert rejected, f"VoteIn must reject {invalid}"

    if not _pg_available() or not _redis_available():
        print("SKIP live_atomic_votes: PostgreSQL или Redis недоступен")
        return True

    async def _votes_test() -> None:
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from starlette.responses import Response

        from app.routers import votes as votes_router

        eng = create_async_engine(settings.database_url)
        orig_limiter = votes_router.vote_rate_limiter
        ns = f"w105vote_{uuid.uuid4().hex[:8]}"
        votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=3, per_day=30, namespace=ns)
        created_hashes: list[str] = []
        material_id: int | None = None
        orig_score: int | None = None
        orig_updated = None
        try:
            async with AsyncSession(eng) as db:
                row = (
                    await db.execute(
                        text(
                            "SELECT id, score, updated_at FROM materials "
                            "WHERE moderation_status = 'approved' ORDER BY id LIMIT 1"
                        )
                    )
                ).mappings().first()
                assert row is not None
                material_id = int(row["id"])
                orig_score = int(row["score"] or 0)
                orig_updated = row["updated_at"]
                votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=50, per_day=50, namespace=ns)

            async def _one_vote(idx: int, val: int) -> int:
                raw_tok = f"w105-vote-tok-{ns}-{idx}"
                created_hashes.append(auth._hash(raw_tok))
                async with AsyncSession(eng) as s:
                    req = SimpleNamespace(
                        cookies={auth.COOKIE: raw_tok},
                        headers={"x-forwarded-for": f"198.19.2.{idx}"},
                        client=SimpleNamespace(host="172.18.0.5"),
                    )
                    res = await votes_router.vote(
                        body=VoteIn(value=val), request=req, response=Response(), mid=material_id, db=s
                    )
                    return int(res["score"])

            await asyncio.gather(*[_one_vote(i, 1 if i % 2 == 0 else -1) for i in range(10)])
            async with AsyncSession(eng) as db:
                actual_score = (
                    await db.execute(text("SELECT score FROM materials WHERE id = :m"), {"m": material_id})
                ).scalar_one()
                expected_sum = (
                    await db.execute(text("SELECT COALESCE(SUM(value), 0) FROM votes WHERE material_id = :m"), {"m": material_id})
                ).scalar_one()
                updated_after = (
                    await db.execute(text("SELECT updated_at FROM materials WHERE id = :m"), {"m": material_id})
                ).scalar_one()
                assert int(actual_score) == int(expected_sum), f"score mismatch: {actual_score} != {expected_sum}"
                assert updated_after == orig_updated, "vote must not touch materials.updated_at (cache v6)"

            votes_router.vote_rate_limiter = RateLimiter(per_token=30, per_ip=2, per_day=30, namespace=f"{ns}_rl")
            got_429 = False
            for i in range(4):
                raw_tok = f"w105-rl-tok-{ns}-{i}"
                created_hashes.append(auth._hash(raw_tok))
                async with AsyncSession(eng) as s:
                    req = SimpleNamespace(
                        cookies={auth.COOKIE: raw_tok},
                        headers={"x-forwarded-for": "198.19.3.99"},
                        client=SimpleNamespace(host="172.18.0.5"),
                    )
                    try:
                        await votes_router.vote(
                            body=VoteIn(value=1), request=req, response=Response(), mid=material_id, db=s
                        )
                    except HTTPException as exc:
                        assert exc.status_code == 429 and "Retry-After" in (exc.headers or {})
                        got_429 = True
                        break
            assert got_429, "vote_rate_limiter must return 429 even when rotating cookies"
        finally:
            votes_router.vote_rate_limiter = orig_limiter
            async with AsyncSession(eng) as db:
                if created_hashes:
                    await db.execute(text("DELETE FROM votes WHERE token_hash = ANY(:hs)"), {"hs": created_hashes})
                    await db.execute(text("DELETE FROM anonymous_users WHERE token_hash = ANY(:hs)"), {"hs": created_hashes})
                if material_id is not None and orig_score is not None:
                    await db.execute(text("UPDATE materials SET score = :s WHERE id = :m"), {"s": orig_score, "m": material_id})
                await db.commit()
            await close_async_redis(current_loop_only=True)
            await eng.dispose()
            _delete_redis_keys([f"rl:{ns}:*", f"rl:{ns}_rl:*"])

    asyncio.run(_votes_test())
    return True


def test_prod_compose_least_privilege_and_backups() -> bool:
    root = _repo_root()
    if root is None:
        print("SKIP prod_compose_and_backups: корень репозитория не смонтирован в контейнер")
        return True

    compose_prod = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    compose_dev = (root / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")

    compose_prod_code = "\n".join(
        line for line in compose_prod.splitlines() if not line.lstrip().startswith("#")
    )
    assert "env_file:" not in compose_prod_code, "docker-compose.prod.yml must not use env_file:"
    assert "--maxmemory" in compose_prod_code and "noeviction" in compose_prod_code and "allkeys-lru" in compose_prod_code
    assert "--maxmemory" in compose_dev and "noeviction" in compose_dev and "allkeys-lru" in compose_dev
    assert "--forwarded-allow-ips '*'" not in dockerfile
    assert '--forwarded-allow-ips "*"' not in compose_prod_code
    assert '"*"' not in compose_prod_code

    def _service_block(text: str, name: str) -> str:
        marker = f"\n  {name}:\n"
        start = text.index(marker) + len(marker)
        rest = text[start:]
        next_idx = len(rest)
        for line_pos in range(len(rest)):
            if rest[line_pos : line_pos + 3] == "\n  " and line_pos + 3 < len(rest):
                ch = rest[line_pos + 3]
                if ch.isalpha() or ch == "_":
                    next_idx = line_pos
                    break
        return rest[:next_idx]

    def _env_keys(block: str) -> set[str]:
        keys: set[str] = set()
        in_env = False
        for line in block.splitlines():
            if line.strip() == "environment:":
                in_env = True
                continue
            if in_env:
                if line.startswith("      ") and ":" in line:
                    keys.add(line.strip().split(":", 1)[0].strip())
                elif line.startswith("    ") and not line.startswith("      "):
                    break
        return keys

    backend_env = _env_keys(_service_block(compose_prod_code, "backend"))
    worker_env = _env_keys(_service_block(compose_prod_code, "worker"))
    worker_bulk_env = _env_keys(_service_block(compose_prod_code, "worker-bulk"))
    bot_env = _env_keys(_service_block(compose_prod_code, "bot"))
    scraper_env = _env_keys(_service_block(compose_prod_code, "scraper"))

    for forbidden in ("TELEGRAM_BOT_TOKEN", "TG_SESSION_STRING", "TG_API_ID", "TG_API_HASH"):
        assert forbidden not in backend_env, f"backend leaked {forbidden}"
    for forbidden in (
        "SCRAPER_INGEST_TOKEN", "POSTGRES_PASSWORD", "REDIS_PASSWORD",
        "MINIO_ROOT_PASSWORD", "DEEPSEEK_API_KEY", "TG_SESSION_STRING",
        "TG_API_HASH", "DATABASE_URL", "REDIS_URL",
    ):
        assert forbidden not in bot_env, f"bot leaked {forbidden}"
    for wname, wenv in (("worker", worker_env), ("worker-bulk", worker_bulk_env)):
        for forbidden in (
            "ADMIN_API_TOKEN", "SCRAPER_INGEST_TOKEN", "BOT_INGEST_TOKEN",
            "TELEGRAM_BOT_TOKEN", "TG_SESSION_STRING", "TG_API_HASH",
            "ANON_TOKEN_HMAC_SECRET",
        ):
            assert forbidden not in wenv, f"{wname} leaked {forbidden}"
    for forbidden in ("BOT_INGEST_TOKEN", "ADMIN_API_TOKEN", "TELEGRAM_BOT_TOKEN", "ANON_TOKEN_HMAC_SECRET"):
        assert forbidden not in scraper_env, f"scraper leaked {forbidden}"
    assert "ANON_TOKEN_HMAC_SECRET" in backend_env and "ANON_TOKEN_HMAC_SECRET" in bot_env

    bash = shutil.which("bash")
    if bash is None:
        print("SKIP bash_checks: bash не найден")
        return True
    for script in ("scripts/backup.sh", "scripts/restore.sh"):
        proc = subprocess.run([bash, "-n", str(root / script)], capture_output=True, text=True)
        assert proc.returncode == 0, f"bash -n {script} failed: {proc.stderr}"
    env = dict(os.environ)
    env["BACKUP_INCLUDE_ENV"] = "1"
    env.pop("BACKUP_AGE_RECIPIENT", None)
    env.pop("BACKUP_AGE_RECIPIENTS_FILE", None)
    env.pop("BACKUP_PASSPHRASE_FILE", None)
    env.pop("BACKUP_PASSPHRASE", None)
    proc = subprocess.run(
        [bash, str(root / "scripts" / "backup.sh"), "--dry-run"],
        cwd=str(root), env=env, capture_output=True, text=True,
    )
    assert proc.returncode != 0, "backup.sh must refuse BACKUP_INCLUDE_ENV=1 without encryption"
    return True
