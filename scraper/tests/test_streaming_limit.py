"""Потоковое скачивание: обрыв по лимиту и отсутствие роста памяти."""
import dataclasses
import threading
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from scraper.extract.attachments import FileTooLarge, download_attachment
from scraper.settings import get_settings

LIMIT_MB = 1
PAYLOAD_MB = 30


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _write_stream(self, total_bytes: int) -> None:
        """Пишет тело чанками, не материализуя гигабайты в памяти (важно для tracemalloc)."""
        chunk = b"A" * 65536
        written = 0
        try:
            while written < total_bytes:
                self.wfile.write(chunk)
                written += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self) -> None:  # noqa: N802
        total = PAYLOAD_MB * 1024 * 1024
        if "/big-no-length" in self.path:
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Connection", "close")
            self.end_headers()
            self._write_stream(total)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(total))
        self.end_headers()
        self._write_stream(total)

    def log_message(self, *args) -> None:
        return


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture()
def settings():
    # Тест поднимает локальный HTTP-сервер на 127.0.0.1: SSRF-защита Пакета D
    # по умолчанию запрещает loopback, поэтому явно разрешаем локальные домены.
    return dataclasses.replace(
        get_settings(), max_file_mb=LIMIT_MB, http_timeout=10.0, allow_local_domains=True
    )


def _expect_too_large(client, url, settings, max_bytes):
    with pytest.raises(FileTooLarge):
        with download_attachment(client, url, settings) as downloaded:
            assert downloaded.size <= max_bytes


def test_content_length_guard(server, settings):
    with httpx.Client(timeout=10.0) as client:
        _expect_too_large(client, f"{server}/big.pdf", settings, settings.max_file_bytes)


def test_stream_abort_without_content_length(server, settings):
    with httpx.Client(timeout=10.0) as client:
        _expect_too_large(
            client, f"{server}/big-no-length.pdf", settings, settings.max_file_bytes
        )


def test_memory_stays_low(server, settings):
    tracemalloc.start()
    try:
        with httpx.Client(timeout=10.0) as client:
            _expect_too_large(client, f"{server}/big.pdf", settings, settings.max_file_bytes)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # 1 МБ spool + 64 КБ чанк + накладные; загрузки 30 МБ в память быть не должно
    assert peak < 5 * 1024 * 1024, f"пик памяти {peak} байт"
