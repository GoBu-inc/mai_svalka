#!/usr/bin/env python3
"""Host CLI wrapper for `backend/app/seeds/sync_pillars_mai.py` (Pillars 1, 3, 4).

По умолчанию работает в режиме `--dry-run`. Запись выполняется только при `--apply`.
При запуске на хосте делегирует выполнение в контейнер `backend` (`docker compose exec -T backend`).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]


def _extract_service_arg(argv: list[str]) -> tuple[str, list[str]]:
    service = "backend"
    rest: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("--service="):
            service = tok.split("=", 1)[1].strip() or "backend"
        elif tok == "--service" and i + 1 < len(argv):
            service = argv[i + 1].strip() or "backend"
            i += 1
        else:
            rest.append(tok)
        i += 1
    return service, rest


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    service, args = _extract_service_arg(raw_args)
    try:
        from app.seeds import sync_pillars_mai  # type: ignore[import-not-found]
    except ImportError:
        sync_pillars_mai = None

    if sync_pillars_mai is not None:
        return int(sync_pillars_mai.main(args))

    cmd = [
        "docker",
        "compose",
        "exec",
        "-T",
        service,
        "python",
        "-m",
        "app.seeds.sync_pillars_mai",
        *args,
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
