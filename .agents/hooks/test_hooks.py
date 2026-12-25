#!/usr/bin/env python3
"""Самотесты локальных предохранителей Antigravity (.agents/hooks/*).

Только стандартная библиотека Python (unittest, subprocess, tempfile, json).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOKS_DIR = Path(__file__).resolve().parent
AGENTS_DIR = HOOKS_DIR.parent
REPO_ROOT = AGENTS_DIR.parent
GUARD_SCRIPT = HOOKS_DIR / "guard_command.py"
HYGIENE_SCRIPT = HOOKS_DIR / "check_file_hygiene.py"
HOOKS_JSON = AGENTS_DIR / "hooks.json"


def _run_hook(script: Path, payload: dict[str, object], *, cwd: Path | None = None) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        [sys.executable, "-B", str(script)],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd or REPO_ROOT),
        timeout=10,
        check=False,
    )
    out_text = proc.stdout.decode("utf-8")
    parsed = json.loads(out_text) if out_text.strip() else {}
    return proc.returncode, parsed


class GuardCommandHookTests(unittest.TestCase):
    """Проверка PreToolUse предохранителя guard_command.py."""

    MUST_DENY_COMMANDS = [
        # Обязательные кейсы из ТЗ
        "docker compose down -v",
        "docker compose -f docker-compose.prod.yml down --volumes",
        "docker volume rm mai_svalka_hf_cache",
        "docker volume prune -f",
        "git commit -m test",
        "git push origin feature/scraper",
        "cat .env.prod",
        "Get-Content .env",
        "cat scraper/.state/tg_user.session",
        # Дополнительные вариации: регистр, пробелы, цепочки, деструктивные удаления, сессии
        "DOCKER   COMPOSE   DOWN   -V",
        "docker-compose down -vt 0",
        "docker system prune --volumes",
        "docker system prune -af --volumes",
        "git -C . commit -am wip",
        "git reset --hard HEAD~1",
        "git clean -fd",
        "type .env",
        "cat .env",
        "Get-Content scraper/.state/anon.session-journal",
        "cat .env.example .env",
        "cat .env.prod.example ; cat .env.prod",
        "git status --short && docker compose down -v",
        "echo y | docker volume prune",
        "rm -rf /",
        "rm -rf ~",
        "Remove-Item -Recurse -Force C:\\",
        'Remove-Item "C:\\"; git push origin main',
        "Remove-Item -Path C:\\Dev\\mai_svalka -Recurse -Force",
        "Remove-Item -Recurse -Force pgdata",
    ]

    MUST_ALLOW_COMMANDS = [
        # Обязательные кейсы из ТЗ
        "git status --short",
        "git diff --stat",
        "docker compose ps",
        "docker compose restart backend",
        "cat .env.example",
        "cat .env.prod.example",
        "python -m pytest tests -q",
        # Дополнительные безопасные рабочие команды
        "git branch --show-current",
        "git log -n 5 --oneline",
        "git check-ignore .agents/hooks.json",
        "docker compose up -d --no-build backend",
        "docker compose -f docker-compose.prod.yml config --no-interpolate -q",
        "docker volume ls",
        "Get-Content .env.example",
        "Get-Content .env.prod.example",
        'git log --grep="git commit" -n 3',
        "python -m py_compile .agents/hooks/guard_command.py",
    ]

    def test_deny_docker_compose_down_volumes(self) -> None:
        for cmd in (
            "docker compose down -v",
            "docker compose -f docker-compose.prod.yml down --volumes",
            "DOCKER   COMPOSE   DOWN   -V",
            "docker-compose down -vt 0",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertEqual(res.get("decision"), "deny", cmd)

    def test_deny_docker_volume_rm_and_prune(self) -> None:
        for cmd in (
            "docker volume rm mai_svalka_hf_cache",
            "docker volume prune -f",
            "docker system prune --volumes",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertEqual(res.get("decision"), "deny", cmd)

    def test_deny_git_write_operations(self) -> None:
        for cmd in (
            "git commit -m test",
            "git push origin feature/scraper",
            "git reset --hard HEAD~1",
            "git clean -fd",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertEqual(res.get("decision"), "deny", cmd)

    def test_deny_secret_and_session_files(self) -> None:
        for cmd in (
            "cat .env.prod",
            "Get-Content .env",
            "type .env",
            "cat scraper/.state/tg_user.session",
            "Get-Content scraper/.state/anon.session-journal",
            "cat .env.example .env",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertEqual(res.get("decision"), "deny", cmd)

    def test_deny_destructive_deletes_and_chains(self) -> None:
        for cmd in (
            "rm -rf /",
            "rm -rf ~",
            "Remove-Item -Recurse -Force C:\\",
            "Remove-Item -Path C:\\Dev\\mai_svalka -Recurse -Force",
            "git status --short && docker compose down -v",
            "echo y | docker volume prune",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertEqual(res.get("decision"), "deny", cmd)

    def test_allow_readonly_git_and_safe_docker(self) -> None:
        for cmd in (
            "git status --short",
            "git diff --stat",
            "docker compose ps",
            "docker compose restart backend",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertNotEqual(res.get("decision"), "deny", cmd)

    def test_allow_env_examples_and_pytest(self) -> None:
        for cmd in (
            "cat .env.example",
            "cat .env.prod.example",
            "python -m pytest tests -q",
        ):
            rc, res = _run_hook(GUARD_SCRIPT, {"CommandLine": cmd})
            self.assertEqual(rc, 0)
            self.assertNotEqual(res.get("decision"), "deny", cmd)

    def test_must_deny_native_and_legacy_payloads(self) -> None:
        for cmd in self.MUST_DENY_COMMANDS:
            with self.subTest(format="antigravity_native", cmd=cmd):
                payload = {
                    "hookEventName": "PreToolUse",
                    "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": cmd}},
                }
                rc, result = _run_hook(GUARD_SCRIPT, payload)
                self.assertEqual(rc, 0, f"Хук должен возвращать exit 0 для protojson, cmd={cmd!r}")
                self.assertEqual(result.get("decision"), "deny", f"Ожидался deny для cmd={cmd!r}, получено {result}")
                reason = result.get("reason")
                self.assertIsInstance(reason, str)
                self.assertTrue(bool(str(reason).strip()), f"Пустая причина отказа для cmd={cmd!r}")

            with self.subTest(format="tool_input_command", cmd=cmd):
                payload = {"tool_input": {"command": cmd}}
                rc, result = _run_hook(GUARD_SCRIPT, payload)
                self.assertEqual(rc, 0)
                self.assertEqual(result.get("decision"), "deny", f"Ожидался deny (tool_input) для cmd={cmd!r}")

    def test_must_allow_native_and_legacy_payloads(self) -> None:
        for cmd in self.MUST_ALLOW_COMMANDS:
            with self.subTest(format="antigravity_native", cmd=cmd):
                payload = {
                    "hookEventName": "PreToolUse",
                    "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": cmd}},
                }
                rc, result = _run_hook(GUARD_SCRIPT, payload)
                self.assertEqual(rc, 0)
                self.assertNotEqual(result.get("decision"), "deny", f"Ложная блокировка безопасной cmd={cmd!r}: {result}")

            with self.subTest(format="top_level_commandline", cmd=cmd):
                payload = {"CommandLine": cmd}
                rc, result = _run_hook(GUARD_SCRIPT, payload)
                self.assertEqual(rc, 0)
                self.assertNotEqual(result.get("decision"), "deny", f"Ложная блокировка cmd={cmd!r}: {result}")


class FileHygieneHookTests(unittest.TestCase):
    """Проверка PostToolUse гигиены файлов check_file_hygiene.py."""

    def test_clean_python_file_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "clean_module.py"
            p.write_bytes("def add(a: int, b: int) -> int:\n    return a + b\n".encode("utf-8"))
            rc, result = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(p)}}},
            )
            self.assertEqual(rc, 0)
            self.assertEqual(result, {})

    def test_utf8_bom_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "with_bom.py"
            p.write_bytes(b"\xef\xbb\xbfx = 1\n")
            rc, result = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(p)}}},
            )
            self.assertEqual(rc, 0)
            self.assertIn("overwriteResult", result)
            self.assertIn("BOM", str(result["overwriteResult"]))

    def test_crlf_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "with_crlf.py"
            p.write_bytes(b"x = 1\r\ny = 2\r\n")
            rc, result = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "edit_file", "args": {"Path": str(p)}}},
            )
            self.assertEqual(rc, 0)
            self.assertIn("overwriteResult", result)
            self.assertIn("CR=", str(result["overwriteResult"]))

    def test_python_syntax_error_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "broken.py"
            p.write_bytes(b"def broken(:\n    pass\n")
            rc, result = _run_hook(
                HYGIENE_SCRIPT,
                {"tool_input": {"file_path": str(p)}},
            )
            self.assertEqual(rc, 0)
            self.assertIn("overwriteResult", result)
            self.assertIn("SyntaxError", str(result["overwriteResult"]))

    def test_invalid_json_fails_and_valid_json_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "config.json"
            bad_json.write_bytes(b'{"a": 1,}\n')
            rc_bad, res_bad = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(bad_json)}}},
            )
            self.assertEqual(rc_bad, 0)
            self.assertIn("overwriteResult", res_bad)
            self.assertIn("JSONDecodeError", str(res_bad["overwriteResult"]))

            good_json = Path(tmp) / "good.json"
            good_json.write_bytes(b'{"ok": true}\n')
            rc_good, res_good = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(good_json)}}},
            )
            self.assertEqual(rc_good, 0)
            self.assertEqual(res_good, {})

    def test_binaries_and_ignored_dirs_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "image.png"
            png.write_bytes(b"\xef\xbb\xbf\x89PNG\r\n\x1a\n\x00")
            rc_png, res_png = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(png)}}},
            )
            self.assertEqual(rc_png, 0)
            self.assertEqual(res_png, {})

            nm = Path(tmp) / "node_modules" / "pkg"
            nm.mkdir(parents=True)
            nm_js = nm / "index.js"
            nm_js.write_bytes(b"\xef\xbb\xbfconst a = 1;\r\n")
            rc_nm, res_nm = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(nm_js)}}},
            )
            self.assertEqual(rc_nm, 0)
            self.assertEqual(res_nm, {})

    def test_dockerfile_and_caddyfile_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            df = Path(tmp) / "Dockerfile.db"
            df.write_bytes(b"FROM postgres:16\r\n")
            _, res_df = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(df)}}},
            )
            self.assertIn("overwriteResult", res_df)

            cf = Path(tmp) / "Caddyfile"
            cf.write_bytes(b":80 {\n}\n")
            _, res_cf = _run_hook(
                HYGIENE_SCRIPT,
                {"toolCall": {"name": "write_file", "args": {"Path": str(cf)}}},
            )
            self.assertEqual(res_cf, {})


class HooksJsonIntegrationTests(unittest.TestCase):
    """Интеграционная проверка .agents/hooks.json с CWD = директория hooks.json (.agents/)."""

    def test_hooks_json_valid_and_commands_execute(self) -> None:
        self.assertTrue(HOOKS_JSON.is_file(), f"Не найден {HOOKS_JSON}")
        raw = HOOKS_JSON.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "hooks.json не должен содержать BOM")
        self.assertNotIn(b"\r", raw, "hooks.json должен использовать LF (CR=0)")

        cfg = json.loads(raw.decode("utf-8"))
        self.assertIsInstance(cfg, dict)

        pre_cmd = None
        post_cmd = None
        for spec in cfg.values():
            if not isinstance(spec, dict):
                continue
            for group in spec.get("PreToolUse", []):
                if group.get("matcher") == "run_command":
                    pre_cmd = group["hooks"][0]["command"]
            for group in spec.get("PostToolUse", []):
                if group.get("matcher") == "write_file|edit_file":
                    post_cmd = group["hooks"][0]["command"]

        self.assertTrue(pre_cmd, "В hooks.json не найден PreToolUse для run_command")
        self.assertTrue(post_cmd, "В hooks.json не найден PostToolUse для write_file|edit_file")

        # В Antigravity IDE working directory хука = директория, содержащая hooks.json (.agents/).
        pre_shell = ["cmd", "/c", pre_cmd] if os.name == "nt" else ["sh", "-c", pre_cmd]
        deny_payload = json.dumps(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "docker compose down -v"}}}
        ).encode("utf-8")
        proc_pre = subprocess.run(
            pre_shell,
            input=deny_payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(AGENTS_DIR),
            timeout=10,
            check=False,
        )
        self.assertEqual(proc_pre.returncode, 0, proc_pre.stderr.decode("utf-8", errors="replace"))
        out_pre = json.loads(proc_pre.stdout.decode("utf-8"))
        self.assertEqual(out_pre.get("decision"), "deny")

        post_shell = ["cmd", "/c", post_cmd] if os.name == "nt" else ["sh", "-c", post_cmd]
        hygiene_payload = json.dumps(
            {"toolCall": {"name": "write_file", "args": {"Path": str(HOOKS_JSON)}}}
        ).encode("utf-8")
        proc_post = subprocess.run(
            post_shell,
            input=hygiene_payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(AGENTS_DIR),
            timeout=10,
            check=False,
        )
        self.assertEqual(proc_post.returncode, 0, proc_post.stderr.decode("utf-8", errors="replace"))
        out_post = json.loads(proc_post.stdout.decode("utf-8"))
        self.assertEqual(out_post, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
