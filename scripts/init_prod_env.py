#!/usr/bin/env python3
"""Генерация `.env.prod` со случайными криптостойкими секретами.

Только стандартная библиотека (`secrets`). Берёт `.env.prod.example` и
подставляет значения для секретных ключей; существующий `.env.prod` не
перезаписывает без `--force`.

Использование:
    python scripts/init_prod_env.py
    python scripts/init_prod_env.py --force
    python scripts/init_prod_env.py --example .env.prod.example --output .env.prod

Секреты не печатаются в stdout — выводится только список сгенерированных ключей.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import secrets
import sys
from pathlib import Path


def derive_webapp_data_secret(bot_token: str) -> str:
    """Односторонний hex-ключ HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN) для prod backend."""
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).hexdigest()

#: Ключи, значения которых генерируются случайно (остальные переносятся из example).
SECRET_KEYS: tuple[str, ...] = (
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "MINIO_ROOT_PASSWORD",
    "ADMIN_API_TOKEN",
    "SCRAPER_INGEST_TOKEN",
    "BOT_INGEST_TOKEN",
    "ANON_TOKEN_HMAC_SECRET",
    "METRICS_TOKEN",
)

#: Длина случайного значения в байтах (token_urlsafe → ~1.33 × байт символов).
SECRET_BYTES = 32

ROOT_DIR = Path(__file__).resolve().parents[1]


def _generate_secret() -> str:
    # URL-safe алфавит [A-Za-z0-9_-] — безопасно вставляется в DATABASE_URL/Redis URL.
    return secrets.token_urlsafe(SECRET_BYTES)


def render(example_text: str, *, bot_token: str = "") -> tuple[str, list[str]]:
    """Возвращает (текст .env.prod, список сгенерированных ключей)."""
    lines: list[str] = []
    generated: list[str] = []
    seen: set[str] = set()
    clean_bot_token = str(bot_token or "").strip()
    webapp_secret = derive_webapp_data_secret(clean_bot_token) if clean_bot_token else ""
    for raw_line in example_text.splitlines():
        line = raw_line
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in SECRET_KEYS:
                if key in seen:
                    raise ValueError(f"дублирующийся секретный ключ в шаблоне: {key}")
                seen.add(key)
                line = f"{key}={_generate_secret()}"
                generated.append(key)
            elif key == "TG_WEBAPP_DATA_SECRET" and webapp_secret:
                line = f"TG_WEBAPP_DATA_SECRET={webapp_secret}"
                generated.append(key)
        lines.append(line)
    missing = [key for key in SECRET_KEYS if key not in seen]
    if missing:
        raise ValueError(f"в шаблоне нет секретных ключей: {', '.join(missing)}")
    return "\n".join(lines) + "\n", generated


def _write_secret_file(output_path: Path, content: str, *, force: bool) -> None:
    """Атомарно создаёт файл с правами 0o600 без окна 0o644."""
    data = content.encode("utf-8")
    if not force:
        fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        return

    tmp_path = output_path.with_name(f".{output_path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp_path, output_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сгенерировать .env.prod со случайными секретами")
    parser.add_argument(
        "--example",
        default=str(ROOT_DIR / ".env.prod.example"),
        help="шаблон (по умолчанию: .env.prod.example в корне репозитория)",
    )
    parser.add_argument(
        "--output",
        default=str(ROOT_DIR / ".env.prod"),
        help="выходной файл (по умолчанию: .env.prod в корне репозитория)",
    )
    parser.add_argument(
        "--bot-token",
        default="",
        help="опционально TELEGRAM_BOT_TOKEN для вычисления TG_WEBAPP_DATA_SECRET",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="перезаписать существующий выходной файл",
    )
    args = parser.parse_args(argv)

    example_path = Path(args.example)
    output_path = Path(args.output)
    if not example_path.is_file():
        print(f"ERROR: шаблон не найден: {example_path}", file=sys.stderr)
        return 1
    if output_path.exists() and not args.force:
        print(
            f"ERROR: {output_path} уже существует. Используйте --force для перезаписи.",
            file=sys.stderr,
        )
        return 1

    bot_token = (args.bot_token or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
    try:
        rendered, generated = render(example_path.read_text(encoding="utf-8"), bot_token=bot_token)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        _write_secret_file(output_path, rendered, force=bool(args.force))
    except FileExistsError:
        print(
            f"ERROR: {output_path} уже существует. Используйте --force для перезаписи.",
            file=sys.stderr,
        )
        return 1
    try:
        os.chmod(output_path, 0o600)
    except OSError:
        pass  # Windows/ограниченная ФС — не критично

    print(f"OK: создан {output_path}")
    print("Сгенерированы случайные значения для: " + ", ".join(generated))
    print(
        "Далее заполните вручную: SITE_ADDRESS, PUBLIC_WEB_URL, CORS_ORIGINS, "
        "TELEGRAM_BOT_TOKEN, TG_ADMIN_CHAT_ID, DEEPSEEK_API_KEY, TG_API_ID/TG_API_HASH/TG_SESSION_STRING."
    )
    print("Запуск: docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
