"""Автотесты F6-5: `scripts/diff_old_vs_new.py` (0 мутаций боевой БД)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import diff_old_vs_new as dvn  # noqa: E402
import diff_old_vs_new_ops as dops  # noqa: E402


class DiffOldVsNewTests(unittest.TestCase):
    def test_five_level_matching_and_leaked_junk(self) -> None:
        old_rows = [
            # L1: sha256
            {
                "material_id": 1, "moderation_status": "approved", "title": "Лекции 1",
                "subject_name": "Физика", "sha256s": ["a" * 64], "phash": None,
                "tg_coords": [], "urls": [],
            },
            # L2: dhash <= 4 (diff 1 bit: 0000 -> 0001)
            {
                "material_id": 2, "moderation_status": "approved", "title": "Скан 2",
                "subject_name": "Матан", "sha256s": [], "phash": "0000000000000000",
                "tg_coords": [], "urls": [],
            },
            # L3: tg_chat_id + tg_message_id
            {
                "material_id": 3, "moderation_status": "approved", "title": "ТГ конспект",
                "subject_name": "Химия", "sha256s": [], "phash": None,
                "tg_coords": [[-1003505936948, 42]], "urls": [], "adapter_name": "telethon",
            },
            # L4: canonical url (отличаются query и trailing slash)
            {
                "material_id": 4, "moderation_status": "approved", "title": "Репо",
                "subject_name": "Информатика", "sha256s": [], "phash": None,
                "tg_coords": [], "urls": ["https://GITHUB.com/mai/lab1/?ref=main"],
            },
            # L5: title + subject Jaccard >= 0.85
            {
                "material_id": 5, "moderation_status": "approved",
                "title": "Экзаменационные билеты по высшей математике за второй семестр",
                "subject_name": "Высшая математика", "sha256s": [], "phash": None,
                "tg_coords": [], "urls": [],
            },
            # Leaked rejected
            {
                "material_id": 10, "moderation_status": "rejected", "title": "Спам",
                "subject_name": "Физика", "sha256s": ["b" * 64], "phash": None,
                "tg_coords": [], "urls": [],
            },
            # Leaked Basket C (titlepage)
            {
                "material_id": 11, "moderation_status": "approved", "title": "titlepage.pdf",
                "subject_name": "Физика", "sha256s": ["c" * 64], "phash": None,
                "tg_coords": [], "urls": [],
            },
            # Missing valuable (не матчится, с legacy_storage_key)
            {
                "material_id": 101, "moderation_status": "approved",
                "title": "[Фото 3 стр.] Конспект по термеху",
                "description": "Хороший конспект",
                "discipline": "Теоретическая механика",
                "subject_name": "Теоретическая механика",
                "type": "lecture", "course": 2, "teacher": "Вестяк",
                "adapter_name": "telethon", "uploader_kind": "scraper",
                "tags": ["scraper", "anonymous-source"],
                "sha256s": ["d" * 64], "phash": None,
                "tg_coords": [[-1003505936948, 999]], "urls": [],
                "filename": "konspect.md", "original_ext": "docx",
                "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "old_storage_key": "clean/101/konspect.md",
                "old_legacy_storage_key": "legacy/101/orig.docx",
                "sanitization_status": "clean", "sanitization_note": None,
            },
            # Missing official (mai_official -> is_anonymous_source=False)
            {
                "material_id": 205, "moderation_status": "approved",
                "title": "Методичка МАИ", "subject_name": "Физика",
                "adapter_name": "mai_official", "tags": ["official"],
                "sha256s": ["e" * 64], "phash": None, "tg_coords": [],
                "urls": ["https://mai.ru/doc.pdf"],
                "filename": "method.pdf", "original_ext": "pdf",
                "mime_type": "application/pdf",
                "old_storage_key": "clean/205/method.pdf",
                "old_legacy_storage_key": None,
            },
        ]
        new_rows = [
            {"material_id": 501, "moderation_status": "approved", "title": "Лекции 1 NEW", "subject_name": "Физика", "sha256s": ["a" * 64], "phash": None, "tg_coords": [], "urls": []},
            {"material_id": 502, "moderation_status": "approved", "title": "Скан 2 NEW", "subject_name": "Матан", "sha256s": [], "phash": "0000000000000001", "tg_coords": [], "urls": []},
            {"material_id": 503, "moderation_status": "approved", "title": "ТГ конспект NEW", "subject_name": "Химия", "sha256s": [], "phash": None, "tg_coords": [[-1003505936948, 42]], "urls": []},
            {"material_id": 504, "moderation_status": "approved", "title": "Репо NEW", "subject_name": "Информатика", "sha256s": [], "phash": None, "tg_coords": [], "urls": ["https://github.com/mai/lab1"]},
            {"material_id": 505, "moderation_status": "approved", "title": "Экзаменационные билеты по высшей математике за второй семестр!", "subject_name": "Высшая математика", "sha256s": [], "phash": None, "tg_coords": [], "urls": []},
            {"material_id": 510, "moderation_status": "approved", "title": "Спам утекший", "subject_name": "Физика", "sha256s": ["b" * 64], "phash": None, "tg_coords": [], "urls": []},
            {"material_id": 511, "moderation_status": "approved", "title": "titlepage.pdf", "subject_name": "Физика", "sha256s": ["c" * 64], "phash": None, "tg_coords": [], "urls": []},
        ]

        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            (bdir / "minio" / "clean" / "101").mkdir(parents=True)
            (bdir / "minio" / "legacy" / "101").mkdir(parents=True)
            (bdir / "minio" / "clean" / "205").mkdir(parents=True)
            (bdir / "minio" / "clean" / "101" / "konspect.md").write_bytes(b"md" * 100)
            (bdir / "minio" / "legacy" / "101" / "orig.docx").write_bytes(b"PK_ORIG_DOCX_" + b"x" * 200)
            (bdir / "minio" / "clean" / "205" / "method.pdf").write_bytes(b"%PDF-1.4_" + b"x" * 200)

            rep = dops.compare_catalogs(old_rows, new_rows, backup_dir=bdir)

            self.assertEqual(rep["summary"]["matched_approved"], 5)
            self.assertEqual(rep["summary"]["match_levels"], {1: 1, 2: 1, 3: 1, 4: 1, 5: 1})
            self.assertEqual(rep["summary"]["leaked_junk_count"], 2)
            leaked_ids = {x["old_material_id"]: x for x in rep["leaked_junk"]}
            self.assertEqual(leaked_ids[10]["old_moderation_status"], "rejected")
            self.assertIn("titlepage", leaked_ids[11]["basket_c_reason"])

            self.assertEqual(rep["summary"]["missing_valuable_count"], 2)
            miss_by_id = {x["old_material_id"]: x for x in rep["missing_valuable"]}
            # Приоритет old_legacy_storage_key > old_storage_key
            self.assertEqual(miss_by_id[101]["resolved_backup_relpath"], "legacy/101/orig.docx")
            self.assertTrue(miss_by_id[101]["used_legacy_key"])
            self.assertTrue(miss_by_id[101]["is_anonymous_source"])
            self.assertEqual(miss_by_id[205]["resolved_backup_relpath"], "clean/205/method.pdf")
            self.assertFalse(miss_by_id[205]["used_legacy_key"])
            self.assertFalse(miss_by_id[205]["is_anonymous_source"])

            # Проверка добора через mock HTTP POST /internal/ingest/material
            manifest_path = bdir / "missing_valuable.json"
            manifest_path.write_text(json.dumps(rep["missing_valuable"], ensure_ascii=False), encoding="utf-8")

            captured_requests: list[dict[str, Any]] = []

            def fake_post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
                captured_requests.append({"url": url, "headers": headers, "body": body})
                return 200, {"material_id": 9000 + len(captured_requests), "duplicate": False}

            res = dvn.restore_missing_materials(
                manifest_path=manifest_path,
                backup_dir=bdir,
                ids={101, 205},
                backend_url="http://127.0.0.1:8000",
                ingest_token="test-ingest-tok",
                post_fn=fake_post,
            )
            self.assertEqual(res["ingested"], 2)
            self.assertEqual(res["errors"], 0)
            self.assertEqual(len(captured_requests), 2)

            req101 = captured_requests[0]
            self.assertEqual(req101["url"], "http://127.0.0.1:8000/internal/ingest/material")
            self.assertEqual(req101["headers"]["X-Ingest-Token"], "test-ingest-tok")
            body_text_101 = req101["body"].decode("utf-8", errors="replace")
            self.assertIn('filename="konspect.docx"', body_text_101)
            self.assertIn('name="quarantine_raw"\r\n\r\n1', body_text_101)
            self.assertIn('name="is_anonymous_source"\r\n\r\n1', body_text_101)
            self.assertIn("Конспект по термеху", body_text_101)
            self.assertNotIn("[Фото 3 стр.]", body_text_101)
            self.assertIn(b"PK_ORIG_DOCX_", req101["body"])

            req205 = captured_requests[1]
            body_text_205 = req205["body"].decode("utf-8", errors="replace")
            self.assertIn('filename="method.pdf"', body_text_205)
            self.assertIn('name="is_anonymous_source"\r\n\r\n0', body_text_205)

    def test_snapshot_runner_enforces_readonly_and_protects_prod_db(self) -> None:
        runner = dvn.DockerSnapshotRunner(REPO_ROOT, "forum", "forum")
        with self.assertRaises(ValueError):
            runner.restore_snapshot(REPO_ROOT, "forum")
        with self.assertRaises(ValueError):
            runner.cleanup_snapshot("forum")

        captured_inputs: list[str] = []

        def fake_run(cmd: list[str], *, input_text: str | None = None, timeout: int = 600, check: bool = True) -> str:
            if input_text:
                captured_inputs.append(input_text)
            return "SET\n[]"

        runner._run = fake_run  # type: ignore[method-assign]
        rows = runner.fetch_catalog("forum", read_only=True)
        self.assertEqual(rows, [])
        self.assertTrue(captured_inputs[0].startswith("SET default_transaction_read_only = on;"))

    def test_fetch_catalog_parses_multiline_psql_json(self) -> None:
        runner = dvn.DockerSnapshotRunner(REPO_ROOT, "forum", "forum")
        multiline_out = 'SET\n[\n  {"material_id": 1},\n  {"material_id": 2}\n]\n'
        runner._run = lambda *a, **kw: multiline_out  # type: ignore[method-assign]
        rows = runner.fetch_catalog("forum", read_only=True)
        self.assertEqual(rows, [{"material_id": 1}, {"material_id": 2}])

    def test_path_traversal_blocked_in_resolve_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bdir = Path(tmp) / "backup"
            (bdir / "minio").mkdir(parents=True)
            (Path(tmp) / "secret.txt").write_bytes(b"SECRET_" * 40)

            for bad_path in (
                "../secret.txt",
                "a/../../secret.txt",
                r"C:\Windows\win.ini",
                "C:/secret.txt",
                "/etc/passwd",
                r"\\server\share\file.bin",
            ):
                self.assertIsNone(dops.validate_safe_relpath(bad_path), bad_path)
                rel, _ = dops.resolve_backup_file_relpath(
                    bdir, legacy_storage_key=bad_path, storage_key=bad_path
                )
                self.assertIsNone(rel, bad_path)

            manifest = bdir / "missing.json"
            manifest.write_text(
                json.dumps([
                    {"old_material_id": 1, "resolved_backup_relpath": "../secret.txt"},
                    {"old_material_id": 2, "resolved_backup_relpath": r"C:\Windows\win.ini"},
                    {"old_material_id": 3, "resolved_backup_relpath": "C:/secret.txt"},
                ]),
                encoding="utf-8",
            )
            called: list[str] = []

            def never_post(url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
                called.append(url)
                return 200, {}

            res = dvn.restore_missing_materials(
                manifest_path=manifest,
                backup_dir=bdir,
                ids={1, 2, 3},
                backend_url="http://127.0.0.1:8000",
                ingest_token="tok",
                post_fn=never_post,
            )
            self.assertEqual(called, [])
            self.assertEqual(res["errors"], 3)
            self.assertTrue(all(r["status"] == "invalid_backup_path" for r in res["results"]))

    def test_compute_is_anonymous_source_adapters_and_tags(self) -> None:
        for student_ad in ("telethon", "tg_harvester", "github_mai", "gitlab_mai", "gitlab", "yandex_disk", "google_drive"):
            self.assertTrue(dops.compute_is_anonymous_source({"adapter_name": student_ad}), student_ad)
            self.assertFalse(dops.compute_is_anonymous_source({"adapter_name": student_ad, "tags": ["official"]}), student_ad)
            self.assertFalse(dops.compute_is_anonymous_source({"adapter_name": student_ad, "tags": ["official-mai"]}), student_ad)

        for official_ad in ("mai_official", "mai_sveden", "universal", "wiki_guide"):
            self.assertFalse(dops.compute_is_anonymous_source({"adapter_name": official_ad}), official_ad)
            self.assertTrue(dops.compute_is_anonymous_source({"adapter_name": official_ad, "tags": ["anonymous-source"]}), official_ad)


if __name__ == "__main__":
    unittest.main()
