"""Self-hosted SHA-256 Proof-of-Work (ALTCHA-стиль, 0 внешних CDN) для `anon_web` (Трек A.3).

Защищает браузерные write-ручки от неавторизованного скриптового спама без
зависимости от внешних капч (Turnstile/reCAPTCHA):
* `GET /auth/pow-challenge` выдаёт HMAC-подписанную задачу (`salt`, `difficulty_bits`,
  `expires_at`, `signature`); для `verified_tg` возвращает `required=False` (0 CPU).
* `verify_pow_header(request)` проверяет заголовок `X-Pow-Solution` (base64 JSON):
  HMAC-подпись (constant-time), TTL, ведущие нулевые биты `sha256(f"{salt}:{nonce}")`
  и атомарно гасит replay в Redis (`SET pow:used:{sig[:32]} 1 NX EX ttl`) с
  ограниченным in-memory LRU fallback при падении Redis.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import OrderedDict
from typing import Any

from fastapi import HTTPException, Request

from ..config import settings
from ..redis_client import get_async_redis
from .tg_identity import (
    _coerce_strict_secret,
    _header_get,
    resolve_rate_limit_identity,
)

logger = logging.getLogger(__name__)

POW_HEADER = "X-Pow-Solution"
POW_CODE_REQUIRED = "pow_required"
POW_DEFAULT_MESSAGE = (
    "Требуется подтверждение защиты от спама (Proof-of-Work). Повторите отправку."
)
POW_MAX_HEADER_LEN = 2048
POW_DEFAULT_MAX_MEMORY_ENTRIES = 10_000
_MIN_DIFFICULTY = 1
_MAX_DIFFICULTY = 32
_MAX_REPLAY_TTL_SECONDS = 3600


class PowRequiredError(HTTPException):
    """HTTP 428 Precondition Required при отсутствии или невалидности PoW."""

    def __init__(
        self,
        message: str = POW_DEFAULT_MESSAGE,
        *,
        code: str = POW_CODE_REQUIRED,
    ) -> None:
        self.message = str(message or POW_DEFAULT_MESSAGE)
        self.code = str(code or POW_CODE_REQUIRED)
        super().__init__(
            status_code=428,
            detail={"code": self.code, "detail": self.message},
            headers={"X-Pow-Required": "1"},
        )


def has_leading_zero_bits(digest: bytes, difficulty_bits: int) -> bool:
    """Проверяет, что `digest` начинается минимум с `difficulty_bits` нулевых бит."""
    bits = int(difficulty_bits)
    if bits <= 0:
        return True
    if bits > len(digest) * 8:
        return False
    full_bytes, rem_bits = divmod(bits, 8)
    for idx in range(full_bytes):
        if digest[idx] != 0:
            return False
    if rem_bits:
        mask = (0xFF << (8 - rem_bits)) & 0xFF
        if (digest[full_bytes] & mask) != 0:
            return False
    return True


def sign_pow_challenge(
    *,
    salt: str,
    difficulty_bits: int,
    expires_at: int,
    secret: bytes | str | None = None,
) -> str | None:
    """HMAC-SHA256 подпись параметров PoW-challenge (fail-closed при пустом секрете)."""
    secret_bytes = _coerce_strict_secret(secret)
    if secret_bytes is None:
        return None
    payload = f"pow:v1:{salt}:{int(difficulty_bits)}:{int(expires_at)}".encode("utf-8")
    return hmac.new(secret_bytes, payload, hashlib.sha256).hexdigest()


def issue_pow_challenge(
    request: Any,
    *,
    now: int | None = None,
    difficulty_bits: int | None = None,
    ttl_seconds: int | None = None,
    secret: bytes | str | None = None,
) -> dict[str, Any]:
    """Формирует payload для `GET /auth/pow-challenge` (0 SQL)."""
    enabled = bool(getattr(settings, "pow_write_enabled", False))
    identity = resolve_rate_limit_identity(request, now=now)
    if not enabled or identity.is_verified_tg:
        return {
            "enabled": enabled,
            "required": False,
            "algorithm": "SHA-256",
            "salt": "",
            "challenge": "",
            "difficulty_bits": 0,
            "expires_at": 0,
            "signature": "",
        }

    raw_diff = (
        getattr(settings, "pow_difficulty_bits", 18)
        if difficulty_bits is None
        else difficulty_bits
    )
    diff = max(10, min(24, int(raw_diff)))
    raw_ttl = (
        getattr(settings, "pow_challenge_ttl_seconds", 300)
        if ttl_seconds is None
        else ttl_seconds
    )
    ttl = max(30, min(_MAX_REPLAY_TTL_SECONDS, int(raw_ttl)))
    current_ts = int(time.time()) if now is None else int(now)
    expires_at = current_ts + ttl
    salt = secrets.token_hex(16)
    signature = sign_pow_challenge(
        salt=salt,
        difficulty_bits=diff,
        expires_at=expires_at,
        secret=secret,
    )
    if signature is None:
        raise HTTPException(
            status_code=503,
            detail="Защита Proof-of-Work временно не настроена",
        )
    challenge = f"v1:{salt}:{diff}:{expires_at}"
    return {
        "enabled": True,
        "required": True,
        "algorithm": "SHA-256",
        "salt": salt,
        "challenge": challenge,
        "difficulty_bits": diff,
        "expires_at": expires_at,
        "signature": signature,
    }


def _decode_base64_json(raw_header: str) -> dict[str, Any] | None:
    cleaned = str(raw_header or "").strip()
    if not cleaned or len(cleaned) > POW_MAX_HEADER_LEN or not cleaned.isascii():
        return None
    if any(ch.isspace() for ch in cleaned):
        return None
    pad = (-len(cleaned)) % 4
    padded = cleaned + ("=" * pad)
    if "-" in padded or "_" in padded:
        if "+" in padded or "/" in padded:
            return None
        candidate = padded.replace("-", "+").replace("_", "/")
    else:
        candidate = padded
    try:
        decoded = base64.b64decode(candidate.encode("ascii"), validate=True)
    except (ValueError, binascii.Error):
        return None
    if not decoded or len(decoded) > POW_MAX_HEADER_LEN:
        return None
    try:
        parsed = json.loads(decoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def decode_pow_header(raw_header: str | None) -> dict[str, Any] | None:
    """Разбирает и валидирует структуру заголовка `X-Pow-Solution`."""
    if not raw_header:
        return None
    data = _decode_base64_json(raw_header)
    if data is None:
        return None

    salt = data.get("salt")
    nonce = data.get("nonce")
    expires_at = data.get("expires_at")
    difficulty_bits = data.get("difficulty_bits")
    signature = data.get("signature")

    if (
        not isinstance(salt, str)
        or not (1 <= len(salt) <= 128)
        or not salt.isascii()
        or ":" in salt
        or any(ch.isspace() for ch in salt)
    ):
        return None

    if isinstance(nonce, bool) or nonce is None:
        return None
    if isinstance(nonce, int):
        if nonce < 0:
            return None
        nonce_str = str(nonce)
    elif isinstance(nonce, str):
        nonce_str = nonce.strip()
        if not (1 <= len(nonce_str) <= 64) or not nonce_str.isascii() or any(ch.isspace() for ch in nonce_str):
            return None
    else:
        return None

    if isinstance(expires_at, bool) or not isinstance(expires_at, int) or expires_at <= 0:
        return None
    if (
        isinstance(difficulty_bits, bool)
        or not isinstance(difficulty_bits, int)
        or not (_MIN_DIFFICULTY <= difficulty_bits <= _MAX_DIFFICULTY)
    ):
        return None
    if not isinstance(signature, str) or len(signature) != 64 or not signature.isascii():
        return None

    return {
        "salt": salt,
        "nonce": nonce_str,
        "expires_at": expires_at,
        "difficulty_bits": difficulty_bits,
        "signature": signature,
    }


class PowReplayStore:
    """Атомарное гашение повторного использования PoW-решений (`SET NX EX` + LRU fallback)."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        client: object | None = None,
        max_entries: int = POW_DEFAULT_MAX_MEMORY_ENTRIES,
    ) -> None:
        self._redis_url = redis_url or settings.redis_url
        self._client = client
        self.max_entries = max(1, int(max_entries))
        self._memory: OrderedDict[str, float] = OrderedDict()

    def _redis(self):
        if self._client is not None:
            return self._client
        return get_async_redis(self._redis_url, decode_responses=True)

    def _memory_consume(self, key: str, ttl: int, now: float) -> bool:
        existing = self._memory.get(key)
        if existing is not None:
            if existing >= now:
                self._memory.move_to_end(key)
                return False
            self._memory.pop(key, None)

        if len(self._memory) >= self.max_entries:
            expired = [k for k, exp in self._memory.items() if exp < now]
            for k in expired:
                self._memory.pop(k, None)
            while len(self._memory) >= self.max_entries:
                self._memory.popitem(last=False)

        self._memory[key] = now + ttl
        return True

    async def consume(self, signature: str, ttl_seconds: int, *, now: float | None = None) -> bool:
        """Возвращает `True`, если подпись использована впервые; `False` при replay."""
        key = f"pow:used:{signature[:32]}"
        ttl = max(1, min(_MAX_REPLAY_TTL_SECONDS, int(ttl_seconds)))
        cur_now = time.time() if now is None else float(now)
        try:
            client = self._redis()
            ok = await client.set(key, "1", nx=True, ex=ttl)
            return bool(ok)
        except Exception as exc:  # noqa: BLE001 — Redis упал: работаем по памяти процесса
            logger.debug("PowReplayStore: fallback на память (%s)", exc)
            return self._memory_consume(key, ttl, cur_now)


pow_replay_store = PowReplayStore()


def solve_pow_sync(salt: str, difficulty_bits: int, *, max_iterations: int = 5_000_000) -> int:
    """Синхронный решатель SHA-256 PoW (для тестов и утилит)."""
    prefix = f"{salt}:".encode("utf-8")
    for nonce in range(max_iterations):
        digest = hashlib.sha256(prefix + str(nonce).encode("ascii")).digest()
        if has_leading_zero_bits(digest, difficulty_bits):
            return nonce
    raise RuntimeError(f"PoW solution not found within {max_iterations} iterations")


def encode_pow_solution(
    *,
    salt: str,
    nonce: int | str,
    expires_at: int,
    difficulty_bits: int,
    signature: str,
) -> str:
    """Кодирует решение в формат заголовка `X-Pow-Solution` (`base64` JSON)."""
    raw = json.dumps(
        {
            "salt": salt,
            "nonce": nonce,
            "expires_at": int(expires_at),
            "difficulty_bits": int(difficulty_bits),
            "signature": signature,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


async def verify_pow_header(
    request: Any,
    *,
    now: int | None = None,
    replay_store: PowReplayStore | None = None,
    secret: bytes | str | None = None,
    force_enabled: bool | None = None,
) -> bool:
    """Проверяет `X-Pow-Solution` для `anon_web`; `verified_tg` пропускается автоматически."""
    enabled = (
        bool(getattr(settings, "pow_write_enabled", False))
        if force_enabled is None
        else bool(force_enabled)
    )
    if not enabled:
        return True

    identity = resolve_rate_limit_identity(request, now=now)
    if identity.is_verified_tg:
        return True

    raw_header = _header_get(getattr(request, "headers", None), POW_HEADER)
    parsed = decode_pow_header(raw_header)
    if parsed is None:
        raise PowRequiredError()

    expected_sig = sign_pow_challenge(
        salt=parsed["salt"],
        difficulty_bits=parsed["difficulty_bits"],
        expires_at=parsed["expires_at"],
        secret=secret,
    )
    if expected_sig is None or not hmac.compare_digest(expected_sig, parsed["signature"]):
        raise PowRequiredError("Недействительная подпись проверки (Proof-of-Work). Повторите отправку.")

    current_ts = int(time.time()) if now is None else int(now)
    if parsed["expires_at"] <= current_ts:
        raise PowRequiredError("Срок действия проверки (Proof-of-Work) истёк. Повторите отправку.")

    digest = hashlib.sha256(f"{parsed['salt']}:{parsed['nonce']}".encode("utf-8")).digest()
    if not has_leading_zero_bits(digest, parsed["difficulty_bits"]):
        raise PowRequiredError("Некорректное решение проверки (Proof-of-Work). Повторите отправку.")

    replay_ttl = max(1, min(parsed["expires_at"] - current_ts + 5, _MAX_REPLAY_TTL_SECONDS))
    store = replay_store or pow_replay_store
    first_use = await store.consume(parsed["signature"], replay_ttl, now=float(current_ts))
    if not first_use:
        raise PowRequiredError("Решение проверки (Proof-of-Work) уже использовано. Повторите отправку.")
    return True


async def require_pow_for_anon(request: Request) -> None:
    """FastAPI-зависимость: требует PoW от `anon_web` при `POW_WRITE_ENABLED=true`."""
    await verify_pow_header(request)


__all__ = [
    "POW_CODE_REQUIRED",
    "POW_DEFAULT_MESSAGE",
    "POW_HEADER",
    "PowReplayStore",
    "PowRequiredError",
    "decode_pow_header",
    "encode_pow_solution",
    "has_leading_zero_bits",
    "issue_pow_challenge",
    "pow_replay_store",
    "require_pow_for_anon",
    "sign_pow_challenge",
    "solve_pow_sync",
    "verify_pow_header",
]
