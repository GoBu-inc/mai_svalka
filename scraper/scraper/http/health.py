"""Health-эндпоинт на stdlib: возвращает HTTP 503 при `ok: false` / `db: false` (W5-04)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from ..scheduler_state import loops_health_status

_HEALTH_DEFAULTS: dict[str, object] = {
    "tg_loop_alive": False,
    "github_loop_alive": False,
    "web_loop_alive": False,
    "tg_last_tick": None,
    "github_last_tick": None,
    "web_last_tick": None,
    "tg_iterations": 0,
    "github_iterations": 0,
    "web_iterations": 0,
    "tg_items_staged": 0,
    "github_items_staged": 0,
    "web_items_staged": 0,
    "tg_has_more": False,
    "github_has_more": False,
    "web_has_more": False,
    "github_held": None,
    "web_held": None,
    "maintenance_held": None,
    "backpressure_pauses": 0,
    "http_2xx": 0,
    "http_3xx": 0,
    "http_429": 0,
    "http_4xx": 0,
    "http_5xx": 0,
    "dns_failures": 0,
    "sources_frozen": 0,
}


def start_health_server(
    port: int,
    state_provider: Callable[[], dict],
    ping_db: Callable[[], bool],
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 3.0

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.settimeout(3.0)
            except OSError:
                pass

        def do_GET(self) -> None:  # noqa: N802 — API stdlib
            self.close_connection = True
            if self.path not in ("/", "/health"):
                self.send_error(404)
                return
            try:
                db_ok = bool(ping_db())
                payload = {"ok": db_ok, "db": db_ok}
                extra = state_provider() or {}
                payload.update(extra)
                for key, default_val in _HEALTH_DEFAULTS.items():
                    payload.setdefault(key, default_val)
                loops_ok, loops_reason = loops_health_status(payload)
                if not loops_ok:
                    payload["loops_ok"] = False
                    payload.setdefault("loops_error", loops_reason)
                    payload["ok"] = False
                elif extra.get("ok") is False or not db_ok:
                    payload["ok"] = False
            except Exception as exc:  # noqa: BLE001
                payload = {"ok": False, "error": type(exc).__name__}

            status_code = 200 if payload.get("ok") is True else 503
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # noqa: D401 — тишина в логах
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="health").start()
    return server
