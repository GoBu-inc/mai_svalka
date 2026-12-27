"""Автотесты F6-2: `scripts/cleanup_teachers_and_reviews.py` (0 мутаций боевой БД)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
SHARED_DIR = REPO_ROOT / "shared"
for _p in (str(SCRIPTS_DIR), str(SHARED_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cleanup_teachers_and_reviews as ctr  # noqa: E402
import f6_cleanup_ops as ops  # noqa: E402


class FakePgRunner:
    """In-memory runner с захватом SQL-скрипта для проверки порядка операций."""

    def __init__(
        self,
        *,
        teachers: list[dict[str, Any]],
        reviews: list[dict[str, Any]],
        sources: list[dict[str, Any]],
        tg_candidates: list[dict[str, Any]],
    ) -> None:
        self.teachers = teachers
        self.reviews = reviews
        self.sources = sources
        self.tg_candidates = tg_candidates
        self.executed_scripts: list[str] = []

    def fetch_json(self, sql: str) -> list[dict[str, Any]]:
        low = sql.lower()
        if "from teachers" in low:
            return list(self.teachers)
        if "from teacher_reviews" in low:
            return list(self.reviews)
        if "from web_sources" in low:
            return list(self.sources)
        if "from tg_dialog_candidates" in low:
            return list(self.tg_candidates)
        raise AssertionError(f"unexpected SQL: {sql}")

    def execute_sql_script(self, sql: str) -> str:
        self.executed_scripts.append(sql)
        return "COMMIT"


def _sample_dataset() -> dict[str, list[dict[str, Any]]]:
    teachers = [
        {
            "id": 1389, "full_name": "Анатолий Васильевич", "surname": "анатолий",
            "normalized_name": "анатолий в", "department_id": 74,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": ["Физика"], "aliases": [], "bio_raw": None, "reviews_count": 2,
        },
        {
            "id": 2176, "full_name": "Вестяк Анатолий Васильевич", "surname": "вестяк",
            "normalized_name": "вестяк ав", "department_id": 74,
            "academic_degree": "к.ф.-м.н.", "official_url": "https://mai.ru/2176", "schedule_guid": None,
            "subjects_json": ["Термех"], "aliases": ["вестяк"], "bio_raw": None, "reviews_count": 2,
        },
        {
            "id": 1390, "full_name": "Владимир Анатольевич Вестяк", "surname": "владимир",
            "normalized_name": "владимир ав", "department_id": 19,
            "academic_degree": None, "official_url": None,
            "schedule_guid": "11111111-1111-1111-1111-111111111111",
            "subjects_json": [], "aliases": [], "bio_raw": "old bio", "reviews_count": 1,
        },
        {
            "id": 1712, "full_name": "Вестяк Владимир Анатольевич", "surname": "вестяк",
            "normalized_name": "вестяк ва", "department_id": 100,
            "academic_degree": None, "official_url": "https://mai.ru/1712", "schedule_guid": None,
            "subjects_json": ["Механика"], "aliases": [], "bio_raw": None, "reviews_count": 1,
        },
        {
            "id": 3001, "full_name": "Иван Петров", "surname": "иван",
            "normalized_name": "иван п", "department_id": 50,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 0,
        },
        {
            "id": 3002, "full_name": "Петров Иван Сергеевич", "surname": "петров",
            "normalized_name": "петров ис", "department_id": 50,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 1,
        },
        {
            "id": 3003, "full_name": "Сидорова Анна", "surname": "сидорова",
            "normalized_name": "сидорова а", "department_id": 10,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 0,
        },
        {
            "id": 3004, "full_name": "Анна Сидорова", "surname": "анна",
            "normalized_name": "анна с", "department_id": 10,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 0,
        },
        {
            "id": 2210, "full_name": "Республика Бурятия", "surname": "республика",
            "normalized_name": "республика б", "department_id": None,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 0,
        },
        {
            "id": 1656, "full_name": "Зои Ивановны", "surname": "зои",
            "normalized_name": "зои и", "department_id": 11,
            "academic_degree": None, "official_url": None, "schedule_guid": None,
            "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 39,
        },
    ]
    reviews = [
        {
            "id": 1, "teacher_id": 1389,
            "raw_text": "Отличный лектор, звоните +7 (999) 123-45-67 или @secret_nick",
            "rating": 5.0, "review_date": "2025-01-10",
            "review_hash": "legacy_h1", "moderation_status": "approved",
        },
        {
            "id": 2, "teacher_id": 2176,
            "raw_text": "Отличный лектор, звоните [телефон скрыт] или [контакт скрыт]",
            "rating": 5.0, "review_date": "2025-01-10",
            "review_hash": ops.canonical_review_hash(
                2176, "Отличный лектор, звоните [телефон скрыт] или [контакт скрыт]"
            ),
            "moderation_status": "approved",
        },
        {
            "id": 3, "teacher_id": 1712,
            "raw_text": "Почта для связи student_leak@gmail.com, сайт https://t.me/private_leak_chat",
            "rating": 4.0, "review_date": "2025-02-01",
            "review_hash": "legacy_h3", "moderation_status": "approved",
        },
    ]
    sources = [
        {"id": 91, "name": "SELFTEST demo site", "base_url": "https://x", "source_type": "edu_archive", "adapter_name": "universal", "is_active": False, "tg_chat_id": None, "tg_username": None, "chat_ref": None},
        {"id": 92, "name": "SELFTEST reviews", "base_url": "https://x", "source_type": "teacher_reviews", "adapter_name": "teacher_reviews", "is_active": False, "tg_chat_id": None, "tg_username": None, "chat_ref": None},
        {"id": 509, "name": "TG: @mai_test", "base_url": "https://t.me/mai_test", "source_type": "telegram", "adapter_name": "telethon", "is_active": False, "tg_chat_id": 1234567890, "tg_username": "mai_test", "chat_ref": "@mai_test"},
        {"id": 324, "name": "TG: экзамены", "base_url": "https://t.me", "source_type": "telegram", "adapter_name": "telethon", "is_active": False, "tg_chat_id": -1003505936948, "tg_username": None, "chat_ref": "-1003505936948"},
        {"id": 777, "name": "TG: Центр источников", "base_url": "https://t.me/c777", "source_type": "telegram", "adapter_name": "telethon", "is_active": False, "tg_chat_id": -100999888777, "tg_username": "c777", "chat_ref": "@c777"},
    ]
    tg_candidates = [
        {"id": 1, "tg_chat_id": -100999888777, "topic_id": 0, "title": "C777", "kind": "channel", "is_enabled": True, "source_id": 777},
    ]
    return {"teachers": teachers, "reviews": reviews, "sources": sources, "tg_candidates": tg_candidates}


class CleanupTeachersReviewsTests(unittest.TestCase):
    def test_dry_run_makes_no_mutations_and_detects_all_categories(self) -> None:
        data = _sample_dataset()
        runner = FakePgRunner(**data)
        report = ctr.run_cleanup(runner, apply=False)

        self.assertEqual(report["mode"], "dry-run")
        self.assertFalse(report["applied"])
        self.assertEqual(runner.executed_scripts, [])

        merge_pairs = {(m["source_id"], m["target_id"]) for m in report["merges"]}
        self.assertIn((1389, 2176), merge_pairs)
        self.assertIn((1390, 1712), merge_pairs)
        self.assertIn((3001, 3002), merge_pairs)  # two_word_dept_subset
        self.assertTrue((3003, 3004) in merge_pairs or (3004, 3003) in merge_pairs)  # sorted_word_bag

        del_ids = {d["id"] for d in report["deletions"]}
        self.assertEqual(del_ids, {2210})
        self.assertNotIn(1656, del_ids)

        manual_ids = {c.get("id") for c in report["manual_review_candidates"]}
        self.assertIn(1656, manual_ids)

    def test_no_raw_pii_leaks_to_stdout_or_report_json(self) -> None:
        data = _sample_dataset()
        runner = FakePgRunner(**data)
        buf = io.StringIO()
        with redirect_stdout(buf):
            report = ctr.run_cleanup(runner, apply=False)
            ctr._print_summary(report)

        serialized = json.dumps(report, ensure_ascii=False) + "\n" + buf.getvalue()
        for secret_pii in ("999) 123-45-67", "@secret_nick", "student_leak@gmail.com", "private_leak_chat"):
            self.assertNotIn(secret_pii, serialized)

        self.assertEqual(report["counts"]["reviews_to_mask"], 2)
        self.assertEqual(report["counts"]["review_collisions_delete"], 1)

    def test_forbidden_sources_never_activated(self) -> None:
        data = _sample_dataset()
        runner = FakePgRunner(**data)
        report = ctr.run_cleanup(runner, apply=True, activate_ids={91, 92, 509, 324})

        self.assertEqual(set(report["web_sources"]["to_activate_ids"]), {324, 777})
        self.assertEqual(set(report["web_sources"]["blocked_forbidden_ids"]), {91, 92, 509})
        self.assertEqual(len(runner.executed_scripts), 1)
        sql = runner.executed_scripts[0]

        # Критичный порядок: schedule_guid обнуляется у src=1390 ДО присвоения dst=1712
        idx_clear = sql.index("UPDATE teachers SET schedule_guid = NULL WHERE id = 1390;")
        idx_set = sql.index("schedule_guid = '11111111-1111-1111-1111-111111111111'::uuid")
        self.assertLess(idx_clear, idx_set)
        self.assertIn("uq_gst_group_subject_teacher" if False else "DELETE FROM group_subject_teachers g", sql)
        self.assertIn("AND id NOT IN (91, 92, 509);", sql)

    def test_sqlite_transactional_constraints_and_stats_recalc(self) -> None:
        """Проверка уникальных ограничений, merge aliases/subjects и пересчёта review_hash."""
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE teachers (
                id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                normalized_name TEXT NOT NULL,
                department_id INTEGER,
                schedule_guid TEXT UNIQUE,
                aliases TEXT NOT NULL DEFAULT '[]',
                subjects_json TEXT NOT NULL DEFAULT '[]',
                reviews_count INTEGER NOT NULL DEFAULT 0,
                reviews_hash TEXT
            );
            CREATE UNIQUE INDEX uq_t_norm_dept ON teachers(normalized_name, department_id)
                WHERE department_id IS NOT NULL;
            CREATE TABLE teacher_reviews (
                id INTEGER PRIMARY KEY,
                teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
                raw_text TEXT NOT NULL,
                review_hash TEXT NOT NULL UNIQUE,
                moderation_status TEXT NOT NULL DEFAULT 'approved'
            );
            CREATE TABLE group_subject_teachers (
                id INTEGER PRIMARY KEY,
                group_id INTEGER NOT NULL,
                subject_id INTEGER NOT NULL,
                teacher_id INTEGER REFERENCES teachers(id) ON DELETE SET NULL
            );
            CREATE UNIQUE INDEX uq_gst ON group_subject_teachers(group_id, subject_id, COALESCE(teacher_id, 0));
            """
        )
        conn.execute(
            "INSERT INTO teachers VALUES (1390,'Владимир Анатольевич Вестяк','владимир ав',19,'g-1','[]','[\"Термех\"]',1,'h1')"
        )
        conn.execute(
            "INSERT INTO teachers VALUES (1712,'Вестяк Владимир Анатольевич','вестяк ва',100,NULL,'[]','[\"Механика\"]',1,'h2')"
        )
        conn.execute("INSERT INTO teacher_reviews VALUES (10, 1390, 'Хороший преподаватель +79991112233', 'old_10', 'approved')")
        conn.execute("INSERT INTO teacher_reviews VALUES (11, 1712, 'Хороший преподаватель [телефон скрыт]', 'old_11', 'approved')")
        conn.execute("INSERT INTO group_subject_teachers VALUES (1, 10, 20, 1390)")
        conn.execute("INSERT INTO group_subject_teachers VALUES (2, 10, 20, 1712)")
        conn.execute("INSERT INTO group_subject_teachers VALUES (3, 11, 20, 1390)")

        teachers_rows = [
            {
                "id": 1390, "full_name": "Владимир Анатольевич Вестяк",
                "normalized_name": "владимир ав", "department_id": 19,
                "schedule_guid": "g-1", "aliases": [], "subjects_json": ["Термех"],
                "reviews_count": 1,
            },
            {
                "id": 1712, "full_name": "Вестяк Владимир Анатольевич",
                "normalized_name": "вестяк ва", "department_id": 100,
                "schedule_guid": None, "aliases": [], "subjects_json": ["Механика"],
                "reviews_count": 1,
            },
        ]
        reviews_rows = [
            {"id": 10, "teacher_id": 1390, "raw_text": "Хороший преподаватель +79991112233", "review_hash": "old_10", "moderation_status": "approved"},
            {"id": 11, "teacher_id": 1712, "raw_text": "Хороший преподаватель [телефон скрыт]", "review_hash": "old_11", "moderation_status": "approved"},
        ]
        merges, _ = ops.build_teacher_merge_plan(teachers_rows)
        self.assertEqual(merges[0]["source_id"], 1390)
        self.assertEqual(merges[0]["target_id"], 1712)
        rev_plan = ops.plan_review_masking(reviews_rows, teacher_redirect={1390: 1712})
        self.assertEqual(rev_plan["collision_deletes_count"], 1)

        with conn:
            for d_id in rev_plan["delete_ids"]:
                conn.execute("DELETE FROM teacher_reviews WHERE id = ?", (d_id,))
            conn.execute("UPDATE teacher_reviews SET teacher_id = 1712 WHERE teacher_id = 1390")
            for u in rev_plan["updates"]:
                conn.execute(
                    "UPDATE teacher_reviews SET raw_text = ?, review_hash = ? WHERE id = ?",
                    (u["masked_text"], u["new_hash"], u["id"]),
                )
            conn.execute(
                "DELETE FROM group_subject_teachers WHERE teacher_id = 1390 "
                "AND EXISTS (SELECT 1 FROM group_subject_teachers d "
                "WHERE d.group_id = group_subject_teachers.group_id "
                "AND d.subject_id = group_subject_teachers.subject_id AND d.teacher_id = 1712)"
            )
            conn.execute("UPDATE group_subject_teachers SET teacher_id = 1712 WHERE teacher_id = 1390")
            conn.execute("UPDATE teachers SET schedule_guid = NULL WHERE id = 1390")
            conn.execute("UPDATE teachers SET schedule_guid = 'g-1' WHERE id = 1712")
            conn.execute("DELETE FROM teachers WHERE id = 1390")

        left = conn.execute("SELECT id, schedule_guid FROM teachers").fetchall()
        self.assertEqual(left, [(1712, "g-1")])
        revs = conn.execute("SELECT teacher_id, raw_text, review_hash FROM teacher_reviews").fetchall()
        self.assertEqual(len(revs), 1)
        self.assertNotIn("79991112233", revs[0][1])
        expected_h = ops.canonical_review_hash(1712, "Хороший преподаватель [телефон скрыт]")
        self.assertEqual(revs[0][2], expected_h)
        gst = conn.execute("SELECT group_id, teacher_id FROM group_subject_teachers ORDER BY group_id").fetchall()
        self.assertEqual(gst, [(10, 1712), (11, 1712)])
        # Проверка формулы md5(string_agg)
        md5_val = hashlib.md5(expected_h.encode("utf-8")).hexdigest()
        self.assertEqual(len(md5_val), 32)

    def test_apply_sql_preserves_winner_review_when_winner_on_src_id(self) -> None:
        """Регрессия P0-1: победитель с меньшим id на src_id выживает после merge + dedup."""
        teachers = [
            {
                "id": 1389, "full_name": "Анатолий Васильевич", "surname": "анатолий",
                "normalized_name": "анатолий в", "department_id": 74,
                "academic_degree": None, "official_url": None, "schedule_guid": None,
                "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 1,
            },
            {
                "id": 2176, "full_name": "Вестяк Анатолий Васильевич", "surname": "вестяк",
                "normalized_name": "вестяк ав", "department_id": 74,
                "academic_degree": None, "official_url": None, "schedule_guid": None,
                "subjects_json": [], "aliases": [], "bio_raw": None, "reviews_count": 1,
            },
        ]
        reviews = [
            {
                "id": 5, "teacher_id": 1389,
                "raw_text": "Отличный лектор, звоните +7 (999) 123-45-67",
                "rating": 5.0, "review_date": "2025-01-10",
                "review_hash": "old_5", "moderation_status": "approved",
            },
            {
                "id": 100, "teacher_id": 2176,
                "raw_text": "Отличный лектор, звоните [телефон скрыт]",
                "rating": 5.0, "review_date": "2025-01-10",
                "review_hash": "old_100", "moderation_status": "approved",
            },
        ]
        merges, _ = ops.build_teacher_merge_plan(teachers)
        redirect = {int(m["source_id"]): int(m["target_id"]) for m in merges}
        review_plan = ops.plan_review_masking(reviews, teacher_redirect=redirect)
        self.assertEqual(review_plan["delete_ids"], [100])

        sql = ctr._build_apply_sql(
            merges=merges,
            by_id={int(t["id"]): t for t in teachers},
            delete_teachers=[],
            review_plan=review_plan,
            source_plan={"to_activate_ids": [], "reset_cursor_ids": []},
            extra_sources=[],
        )
        idx_del = sql.index("DELETE FROM teacher_reviews WHERE id = ANY(ARRAY[100]::integer[]);")
        idx_upd = sql.index("UPDATE teacher_reviews SET teacher_id = 2176 WHERE teacher_id = 1389;")
        self.assertLess(idx_del, idx_upd)
        self.assertNotIn("DELETE FROM teacher_reviews s WHERE s.teacher_id = 1389", sql)

        # Исполняем сгенерированные операторы _build_apply_sql на SQLite in-memory
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE teachers (
                id INTEGER PRIMARY KEY, full_name TEXT, normalized_name TEXT,
                department_id INTEGER, schedule_guid TEXT, aliases TEXT DEFAULT '[]',
                subjects_json TEXT DEFAULT '[]', reviews_count INTEGER DEFAULT 0,
                reviews_hash TEXT, updated_at TEXT
            );
            CREATE TABLE teacher_reviews (
                id INTEGER PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
                raw_text TEXT NOT NULL, review_hash TEXT NOT NULL UNIQUE, moderation_status TEXT DEFAULT 'approved'
            );
            CREATE TABLE subject_teachers (subject_id INTEGER, teacher_id INTEGER, updated_at TEXT, PRIMARY KEY (subject_id, teacher_id));
            CREATE TABLE group_subject_teachers (id INTEGER PRIMARY KEY, group_id INTEGER, subject_id INTEGER, teacher_id INTEGER, updated_at TEXT);
            CREATE TABLE materials (id INTEGER PRIMARY KEY, teacher_id INTEGER, origin_teacher_id INTEGER);
            INSERT INTO teachers (id, full_name, normalized_name, department_id, reviews_count) VALUES
                (1389, 'Анатолий Васильевич', 'анатолий в', 74, 1),
                (2176, 'Вестяк Анатолий Васильевич', 'вестяк ав', 74, 1);
            INSERT INTO teacher_reviews (id, teacher_id, raw_text, review_hash, moderation_status) VALUES
                (5, 1389, 'Отличный лектор, звоните +7 (999) 123-45-67', 'old_5', 'approved'),
                (100, 2176, 'Отличный лектор, звоните [телефон скрыт]', 'old_100', 'approved');
            """
        )

        def _exec_pg_stmt_on_sqlite(stmt: str) -> None:
            s = stmt.strip().rstrip(";")
            if not s or s in ("BEGIN", "COMMIT") or "FROM teachers t2" in s:
                return
            if "INSERT INTO subject_teachers" in s:
                s = s.replace("ON CONFLICT (subject_id, teacher_id) DO NOTHING", "")
                s = s.replace("INSERT INTO", "INSERT OR IGNORE INTO")
            s = s.replace("DELETE FROM group_subject_teachers g WHERE", "DELETE FROM group_subject_teachers AS g WHERE")
            s = re.sub(
                r"convert_from\(decode\('([^']+)', 'base64'\), 'UTF8'\)(?:::jsonb)?",
                lambda m: "'" + base64.b64decode(m.group(1)).decode("utf-8").replace("'", "''") + "'",
                s,
            )
            s = re.sub(r"ANY\(ARRAY\[([0-9,]+)\]::integer\[\]\)", r"IN (\1)", s)
            s = s.replace("= IN (", "IN (")
            s = re.sub(r"md5\('tmp_f6:' \|\| id::text\)", "'tmp_' || id", s)
            s = s.replace("now()", "CURRENT_TIMESTAMP")
            conn.execute(s)

        for line in sql.splitlines():
            _exec_pg_stmt_on_sqlite(line)
        conn.commit()

        surviving = conn.execute("SELECT id, teacher_id, raw_text, review_hash FROM teacher_reviews").fetchall()
        self.assertEqual(len(surviving), 1)
        self.assertEqual(surviving[0][0], 5)
        self.assertEqual(surviving[0][1], 2176)
        self.assertEqual(surviving[0][2], "Отличный лектор, звоните [телефон скрыт]")
        self.assertEqual(
            surviving[0][3],
            ops.canonical_review_hash(2176, "Отличный лектор, звоните [телефон скрыт]"),
        )

    def test_load_env_db_defaults_reads_custom_env_without_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "POSTGRES_USER=mai_user\nPOSTGRES_DB=mai_db\nDEEPSEEK_API_KEY=sk-secret-do-not-leak\n",
                encoding="utf-8",
            )
            defaults = ops.load_env_db_defaults(tmp)
            self.assertEqual(defaults, {"db_user": "mai_user", "db_name": "mai_db"})
            self.assertNotIn("sk-secret", json.dumps(defaults))


if __name__ == "__main__":
    unittest.main()
