"""Пакет W4-05: пилот гибридного Telegram Mini App (TMA).

Проверяет:
1. HMAC-SHA256 проверку `initData` (`verify_telegram_init_data`):
   - валидная подпись -> `TmaUser(user_id, auth_date)`;
   - поддельный `hash`, изменённый `user.id`, просроченный `auth_date` (`> max_age`),
     `auth_date` из будущего (`> now + 60`) -> `TmaAuthError`.
2. `derive_webapp_secret_hex` совпадает с `scripts/init_prod_env.derive_webapp_data_secret`.
3. `tma_web_app_url` (если установлен `aiogram`): HTTPS URL возвращается только для
   публичных `https://` доменов, `None` для `http://localhost:5173`, `http://example.com`,
   `https://localhost`.
4. Live-проверка `POST /auth/telegram-webapp`: валидный `initData` выставляет `HttpOnly`
   cookie `anon_token == tg_anon_token(user_id)` и синхронизирует профиль/избранное с
   чистой уборкой тестовых записей в `finally`. Невалидный `initData` -> `401`.
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

API_BASE = os.environ.get("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _sign_init_data(bot_token: str, user_id: int, auth_date: int) -> str:
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    pairs = {
        "auth_date": str(auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "Test"}, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    pairs["hash"] = sig
    return urlencode(pairs)


def test_tma_hmac_verification() -> None:
    from app.services.tma_auth import (
        TmaAuthError,
        derive_webapp_secret_bytes,
        verify_telegram_init_data,
    )

    bot_token = "123456:TEST_TOKEN_FOR_UNIT_TESTS_ONLY"
    secret = derive_webapp_secret_bytes(bot_token)
    now = 1_800_000_000

    valid = _sign_init_data(bot_token, 987654321, now - 30)
    parsed = verify_telegram_init_data(valid, secret, max_age_seconds=86400, now=now)
    assert parsed.user_id == 987654321
    assert parsed.auth_date == now - 30

    # Поддельный hash -> TmaAuthError
    bad_hash = valid[:-4] + ("0000" if not valid.endswith("0000") else "1111")
    for label, payload in (
        ("bad_hash", bad_hash),
        ("tampered_user", valid.replace("987654321", "111111111")),
        ("expired", _sign_init_data(bot_token, 987654321, now - 90_000)),
        ("future", _sign_init_data(bot_token, 987654321, now + 120)),
        ("empty", ""),
    ):
        try:
            verify_telegram_init_data(payload, secret, max_age_seconds=86400, now=now)
            raise AssertionError(f"Expected TmaAuthError for case={label}")
        except TmaAuthError:
            pass


def test_init_prod_env_helper() -> None:
    from app.services.tma_auth import derive_webapp_secret_hex

    repo_root = BACKEND_DIR.parent
    script_path = repo_root / "scripts" / "init_prod_env.py"
    if not script_path.is_file():
        print("SKIP init_prod_env_helper: scripts/ не смонтирован в контейнер")
        return
    spec = importlib.util.spec_from_file_location("init_prod_env_chk", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    token = "42:UNIT_CHECK"
    assert mod.derive_webapp_data_secret(token) == derive_webapp_secret_hex(token)


def test_tma_web_app_url_guard() -> None:
    if importlib.util.find_spec("aiogram") is None:
        print("SKIP tma_web_app_url_guard: aiogram не установлен")
        return

    from app.bot_routers import common as bot_common

    saved_url = os.environ.get("PUBLIC_WEB_URL")
    saved_webapp = os.environ.get("WEBAPP_URL")
    saved_en = os.environ.get("ENABLE_TMA")
    try:
        os.environ["ENABLE_TMA"] = "true"
        os.environ.pop("WEBAPP_URL", None)
        os.environ["PUBLIC_WEB_URL"] = "https://mai-svalka.ru"
        assert bot_common.tma_web_app_url("/m/12") == "https://mai-svalka.ru/m/12"
        os.environ["WEBAPP_URL"] = "https://tma.mai-svalka.ru/"
        assert bot_common.tma_web_app_url("/m/12") == "https://tma.mai-svalka.ru/m/12"
        os.environ["WEBAPP_URL"] = "http://localhost:5173"
        assert bot_common.tma_web_app_url("/m/12") is None
        os.environ.pop("WEBAPP_URL", None)
        os.environ["PUBLIC_WEB_URL"] = "http://localhost:5173"
        assert bot_common.tma_web_app_url("/m/12") is None
        os.environ["PUBLIC_WEB_URL"] = "http://example.com"
        assert bot_common.tma_web_app_url("/") is None
        os.environ["PUBLIC_WEB_URL"] = "https://localhost"
        assert bot_common.tma_web_app_url("/") is None
        os.environ["PUBLIC_WEB_URL"] = "https://mai-svalka.ru"
        os.environ["ENABLE_TMA"] = "false"
        assert bot_common.tma_web_app_url("/") is None
    finally:
        if saved_url is None:
            os.environ.pop("PUBLIC_WEB_URL", None)
        else:
            os.environ["PUBLIC_WEB_URL"] = saved_url
        if saved_webapp is None:
            os.environ.pop("WEBAPP_URL", None)
        else:
            os.environ["WEBAPP_URL"] = saved_webapp
        if saved_en is None:
            os.environ.pop("ENABLE_TMA", None)
        else:
            os.environ["ENABLE_TMA"] = saved_en


def test_live_tma_endpoint() -> None:
    if os.environ.get("SKIP_LIVE_DB") == "1":
        print("SKIP live_tma_endpoint: SKIP_LIVE_DB=1")
        return

    import asyncio

    import httpx
    from fastapi import HTTPException, Response
    from sqlalchemy import delete, select, text

    from app.auth import COOKIE, _hash
    from app.config import settings
    from app.db import SessionLocal
    from app.models import AnonymousUser
    from app.routers.auth import TmaAuthIn, auth_telegram_webapp
    from app.services.tg_identity import legacy_tg_anon_token, tg_anon_token
    from app.services.tma_auth import derive_webapp_secret_hex, resolve_webapp_secret_bytes

    try:
        r_bad = httpx.post(
            f"{API_BASE}/auth/telegram-webapp",
            json={"init_data": "auth_date=1&hash=" + "0" * 64 + "&user=%7B%22id%22%3A1%7D"},
            timeout=10.0,
        )
    except Exception as exc:
        print(f"SKIP live_tma_endpoint: backend недоступен ({exc})")
        return

    test_uid = 999_888_777_666
    new_token = tg_anon_token(test_uid)
    new_hash = _hash(new_token)
    legacy_hash = _hash(legacy_tg_anon_token(test_uid))

    async def _cleanup() -> None:
        async with SessionLocal() as db:
            for table, col in (
                ("anon_favorites", "user_token_hash"),
                ("anon_profiles", "user_token_hash"),
                ("anonymous_users", "token_hash"),
            ):
                await db.execute(
                    text(f"DELETE FROM {table} WHERE {col} = ANY(:hs)"),
                    {"hs": [new_hash, legacy_hash]},
                )
            await db.commit()

    bot_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if bot_token and resolve_webapp_secret_bytes() is not None and r_bad.status_code == 401:
        try:
            now_ts = int(time.time())
            init_data = _sign_init_data(bot_token, test_uid, now_ts)
            r_ok = httpx.post(
                f"{API_BASE}/auth/telegram-webapp",
                json={"init_data": init_data},
                timeout=10.0,
            )
            assert r_ok.status_code == 200, (r_ok.status_code, r_ok.text[:200])
            payload = r_ok.json()
            assert payload == {"ok": True, "synced": True}, payload
            cookie_val = r_ok.cookies.get(COOKIE)
            assert cookie_val == new_token, cookie_val
            set_cookie_header = r_ok.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie_header, set_cookie_header

            # Профиль доступен по синхронизированному cookie.
            r_prof = httpx.get(
                f"{API_BASE}/me/profile",
                cookies={COOKIE: new_token},
                timeout=10.0,
            )
            assert r_prof.status_code == 200, (r_prof.status_code, r_prof.text[:200])

            # Просроченный и будущий auth_date -> 401.
            for label, bad_ts in (("expired", now_ts - 90_000), ("future", now_ts + 120)):
                r_err = httpx.post(
                    f"{API_BASE}/auth/telegram-webapp",
                    json={"init_data": _sign_init_data(bot_token, test_uid, bad_ts)},
                    timeout=10.0,
                )
                assert r_err.status_code == 401, (label, r_err.status_code, r_err.text[:200])
        finally:
            asyncio.run(_cleanup())
        return

    # На dev-стенде без TELEGRAM_BOT_TOKEN/TG_WEBAPP_DATA_SECRET HTTP обязан быть fail-closed (503).
    assert r_bad.status_code == 503, (r_bad.status_code, r_bad.text[:200])

    # In-process проверка полного сценария синхронизации и миграции legacy -> HMAC на живой БД.
    test_token = "424242:UNIT_TMA_TEST_TOKEN"
    saved_secret = settings.tg_webapp_data_secret
    settings.tg_webapp_data_secret = derive_webapp_secret_hex(test_token)

    async def _run_in_process() -> None:
        try:
            async with SessionLocal() as db:
                await db.execute(
                    text(
                        "INSERT INTO anonymous_users (token_hash, reputation, is_banned) "
                        "VALUES (:h, 0, false) ON CONFLICT (token_hash) DO NOTHING"
                    ),
                    {"h": legacy_hash},
                )
                await db.execute(
                    text(
                        "INSERT INTO anon_profiles (user_token_hash, course) "
                        "VALUES (:h, 3) ON CONFLICT (user_token_hash) DO UPDATE SET course = 3"
                    ),
                    {"h": legacy_hash},
                )
                await db.commit()

            from types import SimpleNamespace

            from app.auth import is_https_request
            from app.services.tg_identity import TG_VERIFIED_COOKIE

            assert is_https_request(
                SimpleNamespace(url=SimpleNamespace(scheme="https"), client=None, headers={})
            )
            now_ts = int(time.time())
            resp = Response()
            saved_cookie_secure = settings.cookie_secure
            settings.cookie_secure = True
            try:
                async with SessionLocal() as db:
                    out = await auth_telegram_webapp(
                        TmaAuthIn(init_data=_sign_init_data(test_token, test_uid, now_ts)),
                        resp,
                        db,
                    )
            finally:
                settings.cookie_secure = saved_cookie_secure
            assert out.ok is True and out.synced is True
            set_cookies = resp.headers.getlist("set-cookie")
            anon_hdr = next((h for h in set_cookies if h.startswith(f"{COOKIE}=")), "")
            tg_hdr = next((h for h in set_cookies if h.startswith(f"{TG_VERIFIED_COOKIE}=")), "")
            assert f"{COOKIE}={new_token}" in anon_hdr, set_cookies
            assert "httponly" in anon_hdr.lower() and "samesite=none" in anon_hdr.lower(), anon_hdr
            assert tg_hdr, f"Missing {TG_VERIFIED_COOKIE} cookie in {set_cookies}"
            assert "httponly" in tg_hdr.lower() and "samesite=none" in tg_hdr.lower(), tg_hdr
            assert "secure" in tg_hdr.lower(), tg_hdr

            async with SessionLocal() as db:
                migrated_course = (
                    await db.execute(
                        text("SELECT course FROM anon_profiles WHERE user_token_hash = :h"),
                        {"h": new_hash},
                    )
                ).scalar_one_or_none()
                old_left = (
                    await db.execute(
                        text("SELECT 1 FROM anon_profiles WHERE user_token_hash = :h"),
                        {"h": legacy_hash},
                    )
                ).first()
                assert migrated_course == 3, migrated_course
                assert old_left is None, "legacy profile must be migrated"

                # Невалидная и просроченная подпись -> HTTPException(401).
                for label, bad_init in (
                    ("bad_hash", "auth_date=1&hash=" + "0" * 64 + "&user=%7B%22id%22%3A1%7D"),
                    ("expired", _sign_init_data(test_token, test_uid, now_ts - 90_000)),
                ):
                    try:
                        await auth_telegram_webapp(TmaAuthIn(init_data=bad_init), Response(), db)
                        raise AssertionError(f"Expected HTTPException(401) for {label}")
                    except HTTPException as exc:
                        assert exc.status_code == 401, (label, exc.status_code)

            # Проверка, что строка пользователя реально создавалась (SQLAlchemy smoke).
            async with SessionLocal() as db:
                row = (
                    await db.execute(
                        select(AnonymousUser).where(AnonymousUser.token_hash == new_hash)
                    )
                ).scalar_one_or_none()
                assert row is not None
                await db.execute(delete(AnonymousUser).where(AnonymousUser.token_hash == new_hash))
                await db.commit()
        finally:
            await _cleanup()

    try:
        asyncio.run(_run_in_process())
    finally:
        settings.tg_webapp_data_secret = saved_secret


def main() -> int:
    tests = [
        ("tma_hmac_verification", test_tma_hmac_verification),
        ("init_prod_env_helper", test_init_prod_env_helper),
        ("tma_web_app_url_guard", test_tma_web_app_url_guard),
        ("live_tma_endpoint", test_live_tma_endpoint),
    ]
    for name, fn in tests:
        fn()
        print(f"OK {name}")
    print(f"W4-05 tests passed: {len(tests)}/{len(tests)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
