"""ORM-модели подсистемы сбора знаний МАИ (scraper) и досье преподавателей.

Регистрируются в Base.metadata через import в app/models.py — это необходимо Alembic.
Источник истины по фактической схеме — соответствующая миграция Alembic.
"""
from datetime import date, datetime
from decimal import Decimal

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Institute(Base):
    """Институт МАИ (номер 1..12 + ПИШ №14)."""

    __tablename__ = "institutes"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(SmallInteger, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    short_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # Фаза 7A: И12 больше нет в расписании МАИ (is_active_schedule=false),
    # Институт №14 — «Передовая инженерная школа» (kind='school').
    is_active_schedule: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'institute'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    departments: Mapped[list["Department"]] = relationship(back_populates="institute")


class Department(Base):
    """Кафедра МАИ (код вида 304, 806, И-11)."""

    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    institute: Mapped[Institute | None] = relationship(back_populates="departments")
    teachers: Mapped[list["Teacher"]] = relationship(back_populates="department")


class Subject(Base):
    """Канонический предмет + алиасы (матан / матанализ / математический анализ)."""

    __tablename__ = "subjects"
    __table_args__ = (
        CheckConstraint(
            "scope_kind IN ('unknown', 'narrow_dept', 'multi_institute', 'university_core')",
            name="ck_subjects_scope_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    canonical_name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scope_kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="unknown", server_default=text("'unknown'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Teacher(Base):
    """Досье преподавателя."""

    __tablename__ = "teachers"
    __table_args__ = (
        UniqueConstraint("normalized_name", "department_id", name="uq_teachers_norm_dept"),
        Index(
            "uq_teachers_norm_nodept",
            "normalized_name",
            unique=True,
            postgresql_where=text("department_id IS NULL"),
        ),
        Index(
            "ix_teachers_normalized_pattern",
            "normalized_name",
            postgresql_ops={"normalized_name": "varchar_pattern_ops"},
        ),
        Index(
            "ix_teachers_subjects_gin",
            "subjects_json",
            postgresql_using="gin",
            postgresql_ops={"subjects_json": "jsonb_path_ops"},
        ),
        Index(
            "ix_teachers_full_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
        Index(
            "uq_teachers_schedule_guid",
            "schedule_guid",
            unique=True,
            postgresql_where=text("schedule_guid IS NOT NULL"),
        ),
        Index(
            "ix_teachers_department_id",
            "department_id",
            postgresql_where=text("department_id IS NOT NULL"),
        ),
        CheckConstraint("length(surname) >= 2", name="ck_teachers_surname_len"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Нормализованная фамилия (lower, ё→е) — для индексного поиска в /search/ai.
    surname: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True
    )
    academic_degree: Mapped[str | None] = mapped_column(String(200), nullable=True)
    official_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    # Фаза 7A: UUID из расписания МАИ (`ppc.php?guid=…`) — точный ключ стыковки
    # преподавателя с парами. Backfill из `official_url` делает миграция.
    schedule_guid: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    subjects_json: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # Студенческие прозвища в нижнем регистре («чеча»): источник — ИИ-профилировщик
    # и ручная правка через PATCH /teachers/{id}. Используются O(1)-индексом /search/ai.
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    bio_raw: Mapped[str | None] = mapped_column(Text, nullable=True)

    teaching_style: Mapped[str | None] = mapped_column(String(60), nullable=True)
    strictness_score: Mapped[Decimal | None] = mapped_column(Numeric(3, 1), nullable=True)
    requirements_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    exam_tips: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_assistant_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)

    reviews_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    reviews_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    profile_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    department: Mapped[Department | None] = relationship(back_populates="teachers")
    reviews: Mapped[list["TeacherReview"]] = relationship(
        back_populates="teacher", cascade="all, delete-orphan"
    )


class TeacherReview(Base):
    """Сырой отзыв о преподавателе с внешнего источника."""

    __tablename__ = "teacher_reviews"
    __table_args__ = (
        Index("ix_reviews_teacher_date", "teacher_id", text("review_date DESC")),
        Index(
            "ix_reviews_approved_teacher_date",
            "teacher_id",
            text("review_date DESC"),
            postgresql_where=text("moderation_status = 'approved'"),
        ),
        CheckConstraint(
            "moderation_status IN ('pending', 'approved', 'rejected')",
            name="ck_teacher_reviews_moderation_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    teacher_id: Mapped[int] = mapped_column(
        ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sources.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(3, 1), nullable=True)
    review_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    review_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Пакет C: `rejected` = скрытый отзыв (жёсткий блок/спам), публичная выдача
    # `GET /teachers/{id}` и досье фильтруют только `approved`.
    moderation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved", server_default="approved"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    teacher: Mapped[Teacher] = relationship(back_populates="reviews")


# Источниковые модели вынесены в models_sources.py для удержания размера <= 650 L.
from . import models_sources  # noqa: E402,F401
from .models_sources import (  # noqa: E402,F401
    CrawlRun,
    CrawledPage,
    DiscoveredSource,
    KnowledgeArticle,
    ScrapedItem,
    TelegramMessage,
    TgDialogCandidate,
    TrackedRepository,
    WebSource,
)


# --- Фаза 7A: структура расписания МАИ ---------------------------------------


class StudyGroup(Base):
    """Учебная группа из расписания МАИ (`М8О-101БВ-26`).

    `level` — нормализованная ступень (`Б`, `БВ`, `С`, `СВ`, `М`, `А`),
    `raw_suffix` — исходный буквенный суффикс (`БВк`, `Аапки`, …),
    `form` — `О` (очная) / `В` (вечерняя), `track_key` — ключ преемственности
    курсов одного потока (`8-01-БВ`): по нему материалы привязываются к потоку.
    """

    __tablename__ = "study_groups"
    __table_args__ = (
        Index("ix_study_groups_institute_course", "institute_id", "course"),
        Index("ix_study_groups_track_key", "track_key"),
        Index(
            "ix_study_groups_program_id",
            "program_id",
            postgresql_where=text("program_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    program_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_programs.id", ondelete="SET NULL"), nullable=True
    )
    course: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    group_no: Mapped[str] = mapped_column(String(10), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_suffix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    form: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enrollment_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    track_key: Mapped[str] = mapped_column(String(40), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class GroupSubjectTeacher(Base):
    """Агрегированная связь «группа ↔ предмет ↔ преподаватель» с типами занятий."""

    __tablename__ = "group_subject_teachers"
    __table_args__ = (
        Index("ix_gst_subject_teacher", "subject_id", "teacher_id"),
        Index(
            "uq_gst_group_subject_teacher",
            "group_id",
            "subject_id",
            text("COALESCE(teacher_id, 0)"),
            unique=True,
        ),
        Index(
            "ix_gst_teacher_id",
            "teacher_id",
            postgresql_where=text("teacher_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("study_groups.id", ondelete="CASCADE"), nullable=False
    )
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey("teachers.id", ondelete="SET NULL"), nullable=True
    )
    lesson_types: Mapped[list[str]] = mapped_column(
        ARRAY(Text()), nullable=False, server_default=text("'{}'::text[]")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AnonProfile(Base):
    """Анонимный профиль студента (cookie `anon_token` → sha256)."""

    __tablename__ = "anon_profiles"
    __table_args__ = (
        Index("ix_anon_profiles_group", "group_id"),
        Index(
            "ix_anon_profiles_institute_id",
            "institute_id",
            postgresql_where=text("institute_id IS NOT NULL"),
        ),
    )

    user_token_hash: Mapped[str] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="CASCADE"), primary_key=True
    )
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_groups.id", ondelete="SET NULL"), nullable=True
    )
    course: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AnonFavorite(Base):
    """Избранное анонимного пользователя: группа/предмет/преподаватель/материал."""

    __tablename__ = "anon_favorites"
    __table_args__ = (
        UniqueConstraint("user_token_hash", "entity_type", "entity_id", name="uq_anon_favorites"),
        CheckConstraint(
            "entity_type IN ('group', 'subject', 'teacher', 'material')",
            name="ck_anon_favorites_entity_type",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_token_hash: Mapped[str] = mapped_column(
        ForeignKey("anonymous_users.token_hash", ondelete="CASCADE"), nullable=False
    )
    # group | subject | teacher | material
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )





class StudyProgram(Base):
    """Образовательная программа МАИ из `sveden/education/obrazovanie_5` (Фаза 7D-1).

    Справочник метаданных и прямых ссылок на PDF (`EP_*`, `Annotations_*`,
    `Description_*`, `EGr_*`). Сами PDF не скачиваются — это карта документов.
    """

    __tablename__ = "study_programs"
    __table_args__ = (
        UniqueConstraint("code", "name", "level", "form", name="uq_study_programs_key"),
        Index("ix_study_programs_level", "level"),
        Index("ix_study_programs_institute", "institute_id"),
        Index("ix_study_programs_department", "department_id"),
        CheckConstraint(
            "sync_status IN ('pending', 'parsed', 'partial', 'no_docs', 'error')",
            name="ck_study_programs_sync_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(400), nullable=False)
    level: Mapped[str] = mapped_column(String(120), nullable=False)
    form: Mapped[str] = mapped_column(String(60), nullable=False)
    description_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    curriculum_urls: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    annotations_urls: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    schedule_graph_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="SET NULL"), nullable=True
    )
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True
    )
    program_embedding = mapped_column(HALFVEC(1024), nullable=True)
    sync_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MaterialApplicability(Base):
    """Реляционная таблица применимости материалов M:N (W2-01 / M1, Проект C.1 §1.2)."""

    __tablename__ = "material_applicability"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('group', 'program', 'department', 'institute', 'general_mai')",
            name="ck_mat_app_scope_type",
        ),
        CheckConstraint(
            "match_kind IN ('exact_teacher', 'same_department', 'same_program', "
            "'cross_institute_similar', 'general_mai')",
            name="ck_mat_app_match_kind",
        ),
        CheckConstraint(
            "relevance_score >= 0.0 AND relevance_score <= 1.0",
            name="ck_mat_app_relevance_score",
        ),
        CheckConstraint(
            "source IN ('origin', 'gst_rule', 'program_bge', 'manual_admin')",
            name="ck_mat_app_source",
        ),
        CheckConstraint(
            "(scope_type = 'institute'   AND institute_id  IS NOT NULL AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR "
            "(scope_type = 'department'  AND department_id IS NOT NULL AND institute_id  IS NULL     AND program_id IS NULL     AND group_id IS NULL) OR "
            "(scope_type = 'program'     AND program_id    IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND group_id IS NULL) OR "
            "(scope_type = 'group'       AND group_id      IS NOT NULL AND institute_id  IS NULL     AND department_id IS NULL  AND program_id IS NULL) OR "
            "(scope_type = 'general_mai' AND institute_id  IS NULL     AND department_id IS NULL     AND program_id IS NULL     AND group_id IS NULL)",
            name="ck_mat_app_scope_target",
        ),
        Index(
            "uq_mat_app_target_kind",
            "material_id",
            "scope_type",
            "institute_id",
            "department_id",
            "program_id",
            "group_id",
            "match_kind",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_mat_app_inst_score",
            "institute_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'institute'"),
        ),
        Index(
            "ix_mat_app_dept_score",
            "department_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'department'"),
        ),
        Index(
            "ix_mat_app_material_program",
            "material_id",
            "program_id",
            postgresql_where=text("program_id IS NOT NULL"),
        ),
        Index(
            "ix_mat_app_program_id",
            "program_id",
            postgresql_where=text("program_id IS NOT NULL"),
        ),
        Index(
            "ix_mat_app_group_score",
            "group_id",
            text("relevance_score DESC"),
            "material_id",
            postgresql_where=text("scope_type = 'group'"),
        ),
        Index(
            "ix_mat_app_general",
            "material_id",
            text("relevance_score DESC"),
            postgresql_where=text("scope_type = 'general_mai'"),
        ),
        Index("ix_mat_app_source", "source", "material_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", ondelete="CASCADE"), nullable=False
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    institute_id: Mapped[int | None] = mapped_column(
        ForeignKey("institutes.id", ondelete="CASCADE"), nullable=True
    )
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="CASCADE"), nullable=True
    )
    program_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_programs.id", ondelete="CASCADE"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_groups.id", ondelete="CASCADE"), nullable=True
    )
    match_kind: Mapped[str] = mapped_column(String(28), nullable=False)
    relevance_score: Mapped[float] = mapped_column(REAL, nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StudyProgramSubject(Base):
    """Матрица «Программа ↔ Дисциплина» + вектор аннотации РП (W2-01 / M1, Проект C.1 §2.1)."""

    __tablename__ = "study_program_subjects"
    __table_args__ = (
        CheckConstraint(
            "source_kind IN ('annotation_pdf', 'ep_pdf', 'gst_inferred')",
            name="ck_sps_source_kind",
        ),
        Index("ix_sps_subject_id", "subject_id"),
    )

    program_id: Mapped[int] = mapped_column(
        ForeignKey("study_programs.id", ondelete="CASCADE"), primary_key=True
    )
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    annotation_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    annotation_embedding = mapped_column(HALFVEC(1024), nullable=True)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    source_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    is_core_general: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    semesters: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), nullable=False, server_default=text("'{}'::smallint[]"), default=list
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class SubjectAlias(Base):
    """Нормализованный реестр синонимов, сленга и опечаток предметов (W2-01 / M2)."""

    __tablename__ = "subject_aliases"
    __table_args__ = (
        CheckConstraint(
            "alias_type IN ('slang', 'abbr', 'official_variant', 'typo')",
            name="ck_subject_aliases_type",
        ),
        CheckConstraint(
            "priority BETWEEN 0 AND 1000",
            name="ck_subject_aliases_priority",
        ),
        Index("uq_subject_aliases_norm", "alias_norm", unique=True),
        Index(
            "ix_subject_aliases_norm_trgm",
            "alias_norm",
            postgresql_using="gin",
            postgresql_ops={"alias_norm": "gin_trgm_ops"},
        ),
        Index("ix_subject_aliases_subject_id", "subject_id", text("priority DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_norm: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_type: Mapped[str] = mapped_column(String(20), nullable=False)
    priority: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=100, server_default=text("100")
    )
    created_by: Mapped[str] = mapped_column(
        String(64), nullable=False, default="seed", server_default=text("'seed'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SubjectRedirect(Base):
    """Редиректы слитых дублей `subjects` (W2-01 / M2)."""

    __tablename__ = "subject_redirects"
    __table_args__ = (Index("ix_subject_redirects_canonical", "canonical_subject_id"),)

    old_subject_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False
    )
    old_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    merged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SubjectTeacher(Base):
    """Лёгкая проекция «предмет ↔ преподаватель» из GST (W2-01 / M3)."""

    __tablename__ = "subject_teachers"
    __table_args__ = (Index("ix_subject_teachers_teacher_id", "teacher_id"),)

    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    teacher_id: Mapped[int] = mapped_column(
        ForeignKey("teachers.id", ondelete="CASCADE"), primary_key=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


