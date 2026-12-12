"""schedule structure, anon profiles and favorites

Revision ID: f3a7c1d9e5b2
Revises: d9a4c1b7e2f5
Create Date: 2026-12-13 10:00:00.000000

Фаза 7A: фундамент под реальную структуру МАИ
«Институт → Курс → Группа → Предметы → Преподаватели».

* `institutes.is_active_schedule` / `institutes.kind`; добавляется Институт №14
  (Передовая инженерная школа, `kind='school'`), И12 помечается
  `is_active_schedule=false` (в расписании МАИ его больше нет, но данные сохраняем);
* `teachers.schedule_guid` (UUID из `ppc.php?guid=…`) + частичный уникальный индекс,
  backfill из `official_url` (1116 записей с полным UUID);
* `study_groups` — группы расписания (курс, номер, ступень, форма, год набора, `track_key`);
* `group_subject_teachers` — агрегированные связи «группа ↔ предмет ↔ преподаватель»
  с массивом типов занятий (`ЛК`/`ПЗ`/`ЛР`/`Иное`); идемпотентный upsert через
  функциональный уникальный индекс `(group_id, subject_id, COALESCE(teacher_id, 0))`;
* `anon_profiles` / `anon_favorites` — анонимный личный кабинет на существующей
  cookie `anon_token` (`anonymous_users.token_hash`, sha256-hex);
* `materials.track_key` — задел под привязку материалов к потоку/профилю.

Миграция идемпотентна на уровне данных: INSERT Института №14 и backfill
`schedule_guid` перепроверяют состояние (`ON CONFLICT`, `IS NULL`).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "f3a7c1d9e5b2"
down_revision: Union[str, None] = "d9a4c1b7e2f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


#: Регулярка UUID в ссылке расписания преподавателя.
_GUID_REGEX = "guid=([0-9a-fA-F-]{36})"


def upgrade() -> None:
    # --- 1. Институты: активность в расписании + тип подразделения ---------------
    op.add_column(
        "institutes",
        sa.Column(
            "is_active_schedule",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.add_column(
        "institutes",
        sa.Column(
            "kind",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'institute'"),
        ),
    )
    op.execute(
        """
        INSERT INTO institutes (number, name, short_name, is_active_schedule, kind)
        VALUES (14, 'Передовая инженерная школа', 'И14', true, 'school')
        ON CONFLICT (number) DO UPDATE
        SET name = EXCLUDED.name,
            short_name = EXCLUDED.short_name,
            kind = 'school'
        """
    )
    # И12 в расписании МАИ отсутствует: не удаляем (материалы/кафедры), но помечаем.
    op.execute("UPDATE institutes SET is_active_schedule = false WHERE number = 12")

    # --- 2. Преподаватели: UUID из расписания ------------------------------------
    op.add_column(
        "teachers",
        sa.Column("schedule_guid", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.execute(
        f"""
        UPDATE teachers
        SET schedule_guid = substring(official_url from '{_GUID_REGEX}')::uuid
        WHERE schedule_guid IS NULL
          AND official_url ~ '{_GUID_REGEX}'
        """
    )
    op.create_index(
        "uq_teachers_schedule_guid",
        "teachers",
        ["schedule_guid"],
        unique=True,
        postgresql_where=sa.text("schedule_guid IS NOT NULL"),
    )

    # --- 3. Группы расписания ----------------------------------------------------
    op.create_table(
        "study_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(length=40), nullable=False, unique=True),
        sa.Column("institute_id", sa.Integer(), nullable=True),
        sa.Column("course", sa.SmallInteger(), nullable=False),
        sa.Column("group_no", sa.String(length=10), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("raw_suffix", sa.String(length=16), nullable=True),
        sa.Column("form", sa.String(length=16), nullable=True),
        sa.Column("enrollment_year", sa.SmallInteger(), nullable=True),
        sa.Column("track_key", sa.String(length=40), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["institute_id"],
            ["institutes.id"],
            name="fk_study_groups_institute",
            ondelete="SET NULL",
        ),
    )
    op.create_index(
        "ix_study_groups_institute_course", "study_groups", ["institute_id", "course"]
    )
    op.create_index("ix_study_groups_track_key", "study_groups", ["track_key"])

    # --- 4. Связи «группа ↔ предмет ↔ преподаватель» -----------------------------
    op.create_table(
        "group_subject_teachers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_id", sa.Integer(), nullable=False),
        sa.Column("subject_id", sa.Integer(), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=True),
        sa.Column(
            "lesson_types",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["group_id"], ["study_groups.id"], name="fk_gst_group", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"], ["subjects.id"], name="fk_gst_subject", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["teacher_id"], ["teachers.id"], name="fk_gst_teacher", ondelete="SET NULL"
        ),
    )
    op.create_index(
        "ix_gst_group_subject", "group_subject_teachers", ["group_id", "subject_id"]
    )
    op.create_index(
        "ix_gst_subject_teacher", "group_subject_teachers", ["subject_id", "teacher_id"]
    )
    # Функциональный уникальный индекс: NULL-преподаватель не должен дублироваться,
    # иначе INSERT ... ON CONFLICT не сможет объединять lesson_types.
    op.execute(
        "CREATE UNIQUE INDEX uq_gst_group_subject_teacher "
        "ON group_subject_teachers (group_id, subject_id, COALESCE(teacher_id, 0))"
    )

    # --- 5. Анонимный профиль студента -------------------------------------------
    op.create_table(
        "anon_profiles",
        sa.Column("user_token_hash", sa.String(length=64), primary_key=True),
        sa.Column("institute_id", sa.Integer(), nullable=True),
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.Column("course", sa.SmallInteger(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["user_token_hash"],
            ["anonymous_users.token_hash"],
            name="fk_anon_profiles_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["institute_id"],
            ["institutes.id"],
            name="fk_anon_profiles_institute",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["study_groups.id"],
            name="fk_anon_profiles_group",
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_anon_profiles_group", "anon_profiles", ["group_id"])

    # --- 6. Избранное -------------------------------------------------------------
    op.create_table(
        "anon_favorites",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_token_hash", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=20), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["user_token_hash"],
            ["anonymous_users.token_hash"],
            name="fk_anon_favorites_user",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_token_hash", "entity_type", "entity_id", name="uq_anon_favorites"
        ),
    )
    op.create_index("ix_anon_favorites_user", "anon_favorites", ["user_token_hash"])

    # --- 7. Материалы: задел под поток/профиль -----------------------------------
    op.add_column("materials", sa.Column("track_key", sa.String(length=40), nullable=True))
    op.create_index("ix_materials_track_key", "materials", ["track_key"])


def downgrade() -> None:
    op.drop_index("ix_materials_track_key", table_name="materials")
    op.drop_column("materials", "track_key")

    op.drop_index("ix_anon_favorites_user", table_name="anon_favorites")
    op.drop_table("anon_favorites")

    op.drop_index("ix_anon_profiles_group", table_name="anon_profiles")
    op.drop_table("anon_profiles")

    op.execute("DROP INDEX IF EXISTS uq_gst_group_subject_teacher")
    op.drop_index("ix_gst_subject_teacher", table_name="group_subject_teachers")
    op.drop_index("ix_gst_group_subject", table_name="group_subject_teachers")
    op.drop_table("group_subject_teachers")

    op.drop_index("ix_study_groups_track_key", table_name="study_groups")
    op.drop_index("ix_study_groups_institute_course", table_name="study_groups")
    op.drop_table("study_groups")

    op.drop_index("uq_teachers_schedule_guid", table_name="teachers")
    op.drop_column("teachers", "schedule_guid")

    op.execute("DELETE FROM institutes WHERE number = 14")
    op.execute("UPDATE institutes SET is_active_schedule = true WHERE number = 12")
    op.drop_column("institutes", "kind")
    op.drop_column("institutes", "is_active_schedule")


