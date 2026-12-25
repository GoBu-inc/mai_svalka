"""AUTH для клиентов scraper на официальном SDK `redis` (Redis с --requirepass).

Прод-стек (docker-compose.prod.yml) требует пароль Redis: `REDIS_URL` вида
`redis://:pass@redis:6379/0`. В W5-02 `sync_queue.py` и `ai/budget.py`
переведены на официальный SDK `redis` (`protocol=2`, `health_check_interval=30`) —
эти тесты проверяют разбор учётных данных и реальный обмен AUTH/PING → LPOP с
фейковым Redis-сервером (без сети и БД).
"""
from __future__ import annotations

import socket
import threading

from scraper.ai import budget
from scraper.sync_queue import parse_redis_auth, parse_redis_url, redis_lpop


def test_parse_redis_auth_variants() -> None:
    assert parse_redis_url("redis://:secret@redis:6379/0") == ("redis", 6379)
    assert parse_redis_auth("redis://:secret@redis:6379/0") == ("AUTH", "secret")
    assert parse_redis_auth("redis://user:secret@redis:6379/0") == (
        "AUTH",
        "user",
        "secret",
    )
    assert parse_redis_auth("redis://redis:6379/0") == ()
    assert parse_redis_auth("redis:6380") == ()
    assert parse_redis_auth("") == ()
    assert budget._redis_auth_args("redis://:secret@redis:6379/0") == ("AUTH", "secret")
    assert budget._redis_auth_args("redis://redis:6379/0") == ()


class _FakeRedisServer:
    """Однопоточный фейковый Redis: пишет полученные команды и отвечает."""

    def __init__(self, expected_password: str | None, value: str = "job") -> None:
        self.expected_password = expected_password
        self.value = value
        self.commands: list[list[str]] = []
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @staticmethod
    def _read_command(stream) -> list[str] | None:
        line = stream.readline()
        if not line:
            return None
        if not line.startswith(b"*"):
            return None
        count = int(line[1:].strip())
        parts: list[str] = []
        for _ in range(count):
            size_line = stream.readline()
            if not size_line.startswith(b"$"):
                return None
            size = int(size_line[1:].strip())
            data = stream.read(size)
            stream.read(2)
            parts.append(data.decode("utf-8"))
        return parts

    def _serve(self) -> None:
        try:
            conn, _ = self._server.accept()
        except OSError:
            return
        with conn:
            stream = conn.makefile("rb")
            authed = self.expected_password is None
            while True:
                command = self._read_command(stream)
                if command is None:
                    return
                self.commands.append(command)
                name = command[0].upper()
                if name == "AUTH":
                    password = command[-1]
                    if self.expected_password and password == self.expected_password:
                        authed = True
                        conn.sendall(b"+OK\r\n")
                    else:
                        conn.sendall(b"-WRONGPASS invalid password\r\n")
                elif not authed:
                    conn.sendall(b"-NOAUTH Authentication required.\r\n")
                elif name == "PING":
                    conn.sendall(b"+PONG\r\n")
                elif name == "LPOP":
                    payload = self.value.encode("utf-8")
                    conn.sendall(b"$" + str(len(payload)).encode() + b"\r\n" + payload + b"\r\n")
                else:
                    conn.sendall(b"+OK\r\n")

    def close(self) -> None:
        try:
            self._server.close()
        except OSError:
            pass


def _clear_clients() -> None:
    from scraper import sync_queue

    for client in list(sync_queue._REDIS_CLIENTS.values()):
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    sync_queue._REDIS_CLIENTS.clear()


def test_redis_lpop_sends_auth_with_password() -> None:
    _clear_clients()
    server = _FakeRedisServer(expected_password="s3cret")
    try:
        value = redis_lpop(f"redis://:s3cret@127.0.0.1:{server.port}/0")
    finally:
        server.close()
        _clear_clients()
    assert value == "job"
    assert server.commands[0] == ["AUTH", "s3cret"]
    assert server.commands[1][0] == "LPOP"


def test_redis_lpop_without_password_still_works() -> None:
    _clear_clients()
    server = _FakeRedisServer(expected_password=None)
    try:
        value = redis_lpop(f"redis://127.0.0.1:{server.port}/0")
    finally:
        server.close()
        _clear_clients()
    assert value == "job"
    non_ping = [cmd for cmd in server.commands if cmd[0].upper() != "PING"]
    assert non_ping and non_ping[0][0] == "LPOP"


def test_redis_lpop_wrong_password_returns_none() -> None:
    _clear_clients()
    server = _FakeRedisServer(expected_password="right")
    try:
        value = redis_lpop(f"redis://:wrong@127.0.0.1:{server.port}/0")
    finally:
        server.close()
        _clear_clients()
    assert value is None
    assert server.commands[0] == ["AUTH", "wrong"]
