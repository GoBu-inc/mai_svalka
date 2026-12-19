"""Пакет W0-05 (P1-27, P1-29): SSRF-харденинг backend и безопасность backup/restore.

Запуск: `docker compose exec -T backend python -m tests.test_w0_05_ssrf_and_backup`.
Все проверки офлайн (без внешних запросов и без записи в живую БД/MinIO).
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile

import httpcore
import httpx

from app.services import discovery_autopilot, source_commands

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _fake_addrinfo(ips: list[str]):
    rows = []
    for ip in ips:
        if ":" in ip:
            rows.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0)))
        else:
            rows.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)))
    return rows


# --- 1. source_commands: полная матрица SSRF-векторов + DNS + async pinning ---


def test_source_commands_ssrf_vectors() -> None:
    forbidden_hosts = (
        "127.0.0.1.nip.io",
        "169.254.169.254.nip.io",
        "localtest.me",
        "foo.sslip.io",
        "0x7f000001",
        "0x7f.0.0.1",
        "0177.0.0.1",
        "127.1",
        "10.1",
        "::ffff:127.0.0.1",
        "2002:7f00:0001::",
        "100.64.0.1",
        "198.18.0.5",
        "fe80::1%eth0",
        "proxy",
        "gateway",
        "caddy",
    )
    for host in forbidden_hosts:
        assert source_commands.is_forbidden_host(host), f"expected forbidden: {host}"
        assert asyncio.run(source_commands.is_forbidden_host_async(host)), (
            f"expected async forbidden: {host}"
        )

    forbidden_urls = (
        "http://127.0.0.1.nip.io/",
        "http://169.254.169.254.nip.io/latest/meta-data/",
        "http://localtest.me/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://[::ffff:127.0.0.1]/",
        "http://proxy/",
        "http://gateway/",
        "https://mai.ru@127.0.0.1/",
        "https://mai.ru\\@127.0.0.1/",
    )
    for url in forbidden_urls:
        normalized, err = source_commands.parse_add_site(url)
        assert normalized == "" and err, f"parse_add_site must reject {url}"
        normalized_a, err_a = asyncio.run(source_commands.parse_add_site_async(url))
        assert normalized_a == "" and err_a, f"parse_add_site_async must reject {url}"


def test_source_commands_dns_and_async_pinning() -> None:
    orig_getaddrinfo = socket.getaddrinfo
    try:
        # Round-robin с приватным IP → fail-closed.
        socket.getaddrinfo = lambda *a, **kw: _fake_addrinfo(  # type: ignore[assignment]
            ["93.184.215.14", "127.0.0.1"]
        )
        assert source_commands.is_forbidden_host("mixed.example.com") is True
        assert source_commands.parse_add_site("https://mixed.example.com/")[1]

        # Ошибка DNS → fail-closed.
        def _fail(*args, **kwargs):
            raise socket.gaierror(-2, "DNS down")

        socket.getaddrinfo = _fail  # type: ignore[assignment]
        assert source_commands.is_forbidden_host("broken.example.com") is True
        assert asyncio.run(source_commands.is_forbidden_host_async("broken.example.com"))

        # Async IP-pinning: защита от DNS rebinding.
        source_commands.clear_pinned_ips()
        state = {"ips": ["93.184.215.14"]}
        socket.getaddrinfo = lambda *a, **kw: _fake_addrinfo(state["ips"])  # type: ignore[assignment]

        class _SpyAsyncBackend(httpcore.AsyncNetworkBackend):
            def __init__(self) -> None:
                self.calls: list[tuple[str, int]] = []

            async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
                self.calls.append((host, int(port)))
                return object()  # type: ignore[return-value]

            async def connect_unix_socket(self, path, timeout=None, socket_options=None):
                raise AssertionError("unix socket forbidden")

            async def sleep(self, seconds: float) -> None:
                return None

        async def _scenario() -> None:
            client = httpx.AsyncClient()
            spy = _SpyAsyncBackend()
            client._transport._pool._network_backend = spy  # type: ignore[union-attr]
            source_commands.install_ssrf_pinning(client)
            try:
                await source_commands.assert_public_url_async("https://rebind-backend.test/")
                state["ips"] = ["127.0.0.1"]
                await client._transport._pool._network_backend.connect_tcp(  # type: ignore[union-attr]
                    "rebind-backend.test", 443
                )
                assert spy.calls == [("93.184.215.14", 443)], spy.calls

                source_commands.clear_pinned_ips()
                before = len(spy.calls)
                try:
                    await client._transport._pool._network_backend.connect_tcp(  # type: ignore[union-attr]
                        "rebind-backend.test", 443
                    )
                except source_commands.SsrfError:
                    pass
                else:
                    raise AssertionError("ожидался SsrfError для DNS -> 127.0.0.1")
                assert len(spy.calls) == before
            finally:
                await client.aclose()

        asyncio.run(_scenario())
    finally:
        socket.getaddrinfo = orig_getaddrinfo  # type: ignore[assignment]
        source_commands.clear_pinned_ips()


# --- 2. discovery_autopilot._check_site_availability: 302 + streaming cap -----


def test_autopilot_blocks_302_and_caps_stream() -> None:
    orig_getaddrinfo = socket.getaddrinfo
    orig_async_client = discovery_autopilot.httpx.AsyncClient
    try:
        socket.getaddrinfo = lambda *a, **kw: _fake_addrinfo(["93.184.215.14"])  # type: ignore[assignment]

        # 2a) 302 на внутренний IP → отказ ДО второго запроса (0 хитов на internal).
        for evil_loc in (
            "http://127.0.0.1:8000/health",
            "http://169.254.169.254/latest/meta-data/",
        ):
            seen: list[str] = []

            def _redirect_handler(request: httpx.Request, _loc: str = evil_loc) -> httpx.Response:
                seen.append(str(request.url))
                return httpx.Response(302, headers={"location": _loc})

            def _make_redirect_client(*args, _h=_redirect_handler, **kwargs):
                kwargs.pop("verify", None)
                kwargs.pop("timeout", None)
                kwargs.pop("follow_redirects", None)
                return orig_async_client(
                    transport=httpx.MockTransport(_h), follow_redirects=False
                )

            discovery_autopilot.httpx.AsyncClient = _make_redirect_client  # type: ignore[assignment]
            result = asyncio.run(
                discovery_autopilot._check_site_availability("https://example.com/start")
            )
            assert result.get("ok") is False, result
            assert "ssrf" in str(result.get("reason") or ""), result
            assert seen == ["https://example.com/start"], seen

        # 2b) Огромный потоковый ответ (3.2 MiB): обрывается около 64 KiB.
        emitted = {"bytes": 0}

        class _HugeStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                header = (
                    "<html><body><h1>Московский авиационный институт</h1>"
                    "<p>Конспекты лекций и лабораторные работы МАИ</p>"
                ).encode("utf-8")
                emitted["bytes"] += len(header)
                yield header
                chunk = b"A" * 16384
                for _ in range(200):
                    emitted["bytes"] += len(chunk)
                    yield chunk

            async def aclose(self) -> None:
                return None

        def _huge_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                stream=_HugeStream(),
            )

        def _make_huge_client(*args, **kwargs):
            kwargs.pop("verify", None)
            kwargs.pop("timeout", None)
            kwargs.pop("follow_redirects", None)
            return orig_async_client(
                transport=httpx.MockTransport(_huge_handler), follow_redirects=False
            )

        discovery_autopilot.httpx.AsyncClient = _make_huge_client  # type: ignore[assignment]
        result = asyncio.run(
            discovery_autopilot._check_site_availability("https://example.com/huge")
        )
        assert result.get("ok") is True and result.get("status") == 200, result
        assert "mai" in (result.get("signals") or {}).get("markers", []) or (
            (result.get("signals") or {}).get("edu") is True
        ), result
        assert emitted["bytes"] <= discovery_autopilot.MAX_SITE_CHECK_BYTES + 24_576, (
            f"поток прочитал слишком много: {emitted['bytes']} байт"
        )
    finally:
        discovery_autopilot.httpx.AsyncClient = orig_async_client  # type: ignore[assignment]
        socket.getaddrinfo = orig_getaddrinfo  # type: ignore[assignment]


# --- 3. Безопасность backup.sh / restore.sh и шифрование openssl --------------


def test_backup_encryption_roundtrip_and_manifest_guard() -> None:
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="w0_05_backup_test_"))
    try:
        os.chmod(tmp_dir, 0o700)
        old_umask = os.umask(0o077)
        try:
            pass_file = tmp_dir / "pass.txt"
            pass_file.write_text("w0-05-test-passphrase-not-a-prod-secret\n", encoding="utf-8")
            os.chmod(pass_file, 0o600)

            src_dir = tmp_dir / "20261220T000000Z"
            minio_dir = src_dir / "minio"
            minio_dir.mkdir(parents=True, mode=0o700)
            (src_dir / "db.dump").write_bytes(b"PGDMP-fake-dump-for-roundtrip")
            (src_dir / "db.toc.txt").write_text("1; 0 0 TABLE public materials forum\n", encoding="utf-8")
            (minio_dir / "sample.pdf").write_bytes(b"%PDF-1.4 sample")
            subprocess.run(
                "find db.dump db.toc.txt minio -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS",
                shell=True,
                cwd=src_dir,
                check=True,
            )
            for root, dirs, files in os.walk(src_dir):
                os.chmod(root, 0o700)
                for d in dirs:
                    os.chmod(pathlib.Path(root) / d, 0o700)
                for f in files:
                    os.chmod(pathlib.Path(root) / f, 0o600)

            if sys.platform != "win32":
                assert (src_dir.stat().st_mode & 0o777) == 0o700
                assert ((src_dir / "db.dump").stat().st_mode & 0o777) == 0o600
                assert ((src_dir / "SHA256SUMS").stat().st_mode & 0o777) == 0o600

            archive = tmp_dir / "20261220T000000Z.tar.gz.enc"
            sha_side = tmp_dir / "20261220T000000Z.tar.gz.enc.sha256"
            subprocess.run(
                [
                    "bash",
                    "-c",
                    'set -euo pipefail; umask 077; '
                    'tar -C "$1" -czf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 '
                    '-salt -pass "file:$2" -out "$3"; '
                    'cd "$(dirname "$3")"; sha256sum "$(basename "$3")" > "$4"',
                    "_",
                    str(src_dir),
                    str(pass_file),
                    str(archive),
                    str(sha_side),
                ],
                check=True,
            )
            assert archive.is_file() and archive.stat().st_size > 0
            assert sha_side.is_file() and sha_side.stat().st_size > 0

            # Расшифровка + проверка SHA256SUMS + точное совпадение списка minio/.
            ext_dir = tmp_dir / "extracted"
            ext_dir.mkdir(mode=0o700)
            subprocess.run(
                [
                    "bash",
                    "-c",
                    'set -euo pipefail; '
                    'cd "$(dirname "$1")"; sha256sum -c "$(basename "$2")"; '
                    'openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 '
                    '-pass "file:$3" -in "$1" | tar -xzf - --no-same-owner --no-same-permissions -C "$4"; '
                    'cd "$4"; sha256sum -c SHA256SUMS; '
                    'awk \'{ sub(/^[0-9a-fA-F]+ [ *]/, "", $0); sub(/^\\.\\//, "", $0); if ($0 ~ /^minio\\//) print $0 }\' SHA256SUMS | LC_ALL=C sort > "$5/m.txt"; '
                    'find minio -type f | LC_ALL=C sort > "$5/a.txt"; '
                    'diff -u "$5/m.txt" "$5/a.txt"',
                    "_",
                    str(archive),
                    str(sha_side),
                    str(pass_file),
                    str(ext_dir),
                    str(tmp_dir),
                ],
                check=True,
            )

            # Подброшенный лишний файл в minio/ обязан отклоняться сверкой манифеста.
            (ext_dir / "minio" / "injected.bin").write_bytes(b"rogue")
            bad = subprocess.run(
                [
                    "bash",
                    "-c",
                    'set -euo pipefail; cd "$1"; '
                    'awk \'{ sub(/^[0-9a-fA-F]+ [ *]/, "", $0); sub(/^\\.\\//, "", $0); if ($0 ~ /^minio\\//) print $0 }\' SHA256SUMS | LC_ALL=C sort > "$2/m.txt"; '
                    'find minio -type f | LC_ALL=C sort > "$2/a.txt"; '
                    'diff -u "$2/m.txt" "$2/a.txt"',
                    "_",
                    str(ext_dir),
                    str(tmp_dir),
                ],
                capture_output=True,
                text=True,
            )
            assert bad.returncode != 0, "подброшенный файл в minio/ не обнаружен"

            # Если scripts/ смонтирован (хост/CI) — проверяем bash -n и защиту от инъекции.
            backup_sh = REPO_ROOT / "scripts" / "backup.sh"
            restore_sh = REPO_ROOT / "scripts" / "restore.sh"
            if backup_sh.is_file() and restore_sh.is_file():
                subprocess.run(["bash", "-n", str(backup_sh), str(restore_sh)], check=True)
                pwned = tmp_dir / "pwned"
                env = dict(os.environ)
                env["MINIO_BUCKET"] = f"materials'; touch {pwned}; '"
                for script, args in (
                    (backup_sh, ["--dry-run"]),
                    (restore_sh, ["--verify-only", str(src_dir)]),
                ):
                    res = subprocess.run(
                        ["bash", str(script), *args],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    assert res.returncode != 0, f"{script.name} принял инъекционный MINIO_BUCKET"
                    assert not pwned.exists(), f"shell-инъекция создала {pwned}"
        finally:
            os.umask(old_umask)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> int:
    checks = [
        ("source_commands_ssrf_vectors", test_source_commands_ssrf_vectors),
        ("source_commands_dns_and_async_pinning", test_source_commands_dns_and_async_pinning),
        ("autopilot_blocks_302_and_caps_stream", test_autopilot_blocks_302_and_caps_stream),
        ("backup_encryption_roundtrip_and_manifest_guard", test_backup_encryption_roundtrip_and_manifest_guard),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
