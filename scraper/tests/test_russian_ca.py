"""Пакет E: сертификаты Минцифры РФ (Russian Trusted Root/Sub CA) без `verify=False`.

Проверяем:
* PEM-цепочка из репозитория валидна (Root + Sub CA, 2 блока, грузятся в `ssl`);
* `tls_ca.combined_ca_bundle()` = `certifi` + Минцифры, а `make_client` по умолчанию
  использует именно этот бандл (проверка TLS включена);
* самоподписанный сертификат отклоняется клиентом по умолчанию;
* `verify=False` остаётся только при явном отключении (`--insecure` / env);
* в коде scraper больше нет зашитых `verify=False`.
"""
from __future__ import annotations

import base64
import http.server
import os
import re
import ssl
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import certifi
import httpx
import pytest

from scraper import tls_ca
from scraper.fetching import make_client

REPO_ROOT = Path(__file__).resolve().parents[2]
# В контейнере bind-mount `./scraper:/app` — репозиторный `deploy/` недоступен,
# поэтому берём ближайший существующий каталог сертификатов.
DEPLOY_CERTS = (
    REPO_ROOT / "deploy" / "certs"
    if (REPO_ROOT / "deploy" / "certs").is_dir()
    else tls_ca.CERT_DIR
)
SCRAPER_CERTS = (
    REPO_ROOT / "scraper" / "certs"
    if (REPO_ROOT / "scraper" / "certs").is_dir()
    else tls_ca.CERT_DIR
)
SELFSIGNED = Path(__file__).resolve().parent / "fixtures" / "selfsigned.pem"

_PEM_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", re.DOTALL
)


def _settings(**overrides):
    base = dict(user_agent="test-agent-e", http_timeout=5.0, verify_ssl=True)
    base.update(overrides)
    return SimpleNamespace(**base)


def _cert_der_blocks(text: str) -> list[bytes]:
    return [base64.b64decode("".join(block.split())) for block in _PEM_RE.findall(text)]


def _ca_count(ssl_context: ssl.SSLContext) -> int:
    return int(ssl_context.cert_store_stats().get("x509_ca", 0))


def test_repo_certificates_valid_pem_chain() -> None:
    root = DEPLOY_CERTS / "russian_trusted_root_ca.pem"
    sub = DEPLOY_CERTS / "russian_trusted_sub_ca.pem"
    combined = DEPLOY_CERTS / "russian_trusted_ca.pem"
    for path in (root, sub):
        assert path.is_file(), f"нет файла {path}"
    assert (SCRAPER_CERTS / "russian_trusted_root_ca.pem").read_text(
        encoding="utf-8"
    ) == root.read_text(encoding="utf-8")
    assert (SCRAPER_CERTS / "russian_trusted_sub_ca.pem").read_text(
        encoding="utf-8"
    ) == sub.read_text(encoding="utf-8")

    chain_text = combined.read_text(encoding="utf-8") if combined.is_file() else (
        root.read_text(encoding="utf-8") + "\n" + sub.read_text(encoding="utf-8")
    )
    blocks = _cert_der_blocks(chain_text)
    assert len(blocks) == 2, "PEM-цепочка должна содержать ровно Root + Sub CA"
    assert b"Russian Trusted Root CA" in blocks[0]
    assert b"Russian Trusted Sub CA" in blocks[1]

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(root))
    context.load_verify_locations(cafile=str(sub))
    assert _ca_count(context) >= 2


def test_combined_bundle_contains_certifi_and_russian_ca() -> None:
    bundle = tls_ca.combined_ca_bundle()
    bundle_path = Path(bundle)
    assert bundle_path.is_file()
    text = bundle_path.read_text(encoding="utf-8")
    assert text.count("-----BEGIN CERTIFICATE-----") >= (
        Path(certifi.where()).read_text(encoding="utf-8").count("-----BEGIN CERTIFICATE-----") + 2
    )

    base_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    base_ctx.load_verify_locations(cafile=certifi.where())
    bundle_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bundle_ctx.load_verify_locations(cafile=bundle)
    assert _ca_count(bundle_ctx) == _ca_count(base_ctx) + 2
    assert tls_ca.russian_ca_pem().count("-----BEGIN CERTIFICATE-----") == 2


def test_make_client_verifies_with_combined_bundle() -> None:
    base_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    base_ctx.load_verify_locations(cafile=certifi.where())
    base_count = _ca_count(base_ctx)

    client = make_client(_settings())
    try:
        context = client._transport._pool._ssl_context
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert _ca_count(context) == base_count + 2, "Минцифры CA не попали в клиент"
    finally:
        client.close()

    insecure = make_client(_settings(), verify=False)
    try:
        assert insecure._transport._pool._ssl_context.verify_mode == ssl.CERT_NONE
    finally:
        insecure.close()

    disabled = make_client(_settings(verify_ssl=False))
    try:
        assert disabled._transport._pool._ssl_context.verify_mode == ssl.CERT_NONE
    finally:
        disabled.close()

    assert tls_ca.verify_value(False) is False
    assert tls_ca.verify_value(None, settings_verify=False) is False
    verify_ctx = tls_ca.verify_value(True)
    assert isinstance(verify_ctx, ssl.SSLContext)
    assert _ca_count(verify_ctx) == base_count + 2


def test_configure_ca_env_sets_env_vars(monkeypatch) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    bundle = tls_ca.configure_ca_env()
    assert os.environ["SSL_CERT_FILE"] == bundle
    assert os.environ["REQUESTS_CA_BUNDLE"] == bundle
    assert Path(bundle).is_file()


def _start_https_server() -> tuple[http.server.ThreadingHTTPServer, int]:
    pem = SELFSIGNED.read_text(encoding="utf-8")
    cert_end = pem.index("-----END CERTIFICATE-----") + len("-----END CERTIFICATE-----")
    cert_pem = pem[:cert_end]
    key_pem = "-----BEGIN " + pem[pem.index("-----BEGIN ", cert_end) + len("-----BEGIN ") :]
    tmp_dir = Path(tempfile.mkdtemp(prefix="selfsigned-"))
    cert_file = tmp_dir / "cert.pem"
    key_file = tmp_dir / "key.pem"
    cert_file.write_text(cert_pem + "\n", encoding="utf-8")
    key_file.write_text(key_pem, encoding="utf-8")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — stdlib API
            body = b"self-signed ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # noqa: D401 — тишина в тестовом выводе
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1])


def test_self_signed_certificate_rejected_by_default_client() -> None:
    server, port = _start_https_server()
    url = f"https://127.0.0.1:{port}/"
    try:
        # Тест поднимает локальный HTTPS-сервер на 127.0.0.1: явно разрешаем loopback,
        # чтобы проверить именно отклонение самоподписанного сертификата.
        client = make_client(_settings(allow_local_domains=True))
        try:
            with pytest.raises(httpx.ConnectError) as exc_info:
                client.get(url, timeout=5)
            message = str(exc_info.value).lower()
            assert "certificate" in message or "ssl" in message
        finally:
            client.close()

        # Контроль: только явный verify=False открывает самоподписанный сервер.
        with httpx.Client(verify=False, timeout=5) as insecure:
            response = insecure.get(url)
        assert response.status_code == 200 and response.text == "self-signed ok"
    finally:
        server.shutdown()
        server.server_close()


def test_no_hardcoded_verify_false_in_scraper_code() -> None:
    offenders: list[str] = []
    for path in (REPO_ROOT / "scraper" / "scraper").rglob("*.py"):
        if path.name == "tls_ca.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"') or stripped.startswith("'"):
                continue
            if re.search(r"verify\s*=\s*False", stripped):
                offenders.append(f"{path.name}:{number}: {stripped}")
    assert not offenders, "остались зашитые verify=False: " + "; ".join(offenders)

