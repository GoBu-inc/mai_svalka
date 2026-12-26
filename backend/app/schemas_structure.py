"""Pydantic-схемы API структуры МАИ (Фаза 7A).

Дерево: Институт → Курс → Группа → Предмет → Преподаватели и материалы.
Схемы только описывают ответы: тяжёлых импортов (torch) здесь нет.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from .schemas import PositiveInt32
from .services.text_safety import NulSafeModel


class InstituteStructureOut(BaseModel):
    """Институт со счётчиками структуры расписания."""

    id: int
    number: int
    name: str
    short_name: str | None = None
    kind: str = "institute"
    is_active_schedule: bool = True
    groups_count: int = 0
    courses: list[int] = Field(default_factory=list)
    subjects_count: int = 0
    teachers_count: int = 0
    materials_count: int = 0
    origin_materials_count: int = 0
    shared_materials_count: int = 0


class GroupOut(BaseModel):
    """Учебная группа (`М8О-101БВ-26`)."""

    id: int
    code: str
    institute_id: int | None = None
    institute_number: int | None = None
    course: int
    group_no: str
    level: str
    form: str | None = None
    enrollment_year: int | None = None
    track_key: str


class GroupListOut(BaseModel):
    items: list[GroupOut] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    limit: int = 50
    has_more: bool = False


class TeacherBriefOut(BaseModel):
    id: int
    full_name: str
    department_code: str | None = None
    lesson_types: list[str] = Field(default_factory=list)
    reviews_count: int = 0
    has_profile: bool = False


class GroupSubjectOut(BaseModel):
    subject_id: int
    canonical_name: str
    lesson_types: list[str] = Field(default_factory=list)
    teachers_count: int = 0
    materials_count: int = 0
    teachers: list[TeacherBriefOut] = Field(default_factory=list)


class GroupSubjectsOut(BaseModel):
    group: GroupOut
    subjects: list[GroupSubjectOut] = Field(default_factory=list)
    teachers_total: int = 0


class SubjectTeacherOut(TeacherBriefOut):
    """Преподаватель в контексте предмета группы (досье + стиль)."""

    strictness_score: float | None = None
    teaching_style: str | None = None
    official_url: str | None = None
    department_name: str | None = None
    institute_number: int | None = None


class MaterialBriefOut(BaseModel):
    id: int
    title: str
    # Короткое описание (Фаза 7D-1): 1–2 строки под названием в карточке.
    description: str | None = None
    type: str | None = None
    course: int | None = None
    semester: int | None = None
    score: int = 0
    created_at: datetime | None = None
    teacher_id: int | None = None


class SubjectShortOut(BaseModel):
    id: int
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)


class GroupSubjectDetailOut(BaseModel):
    group: GroupOut
    subject: SubjectShortOut
    group_teachers: list[SubjectTeacherOut] = Field(default_factory=list)
    institute_teachers: list[SubjectTeacherOut] = Field(default_factory=list)
    relevant_materials: list[MaterialBriefOut] = Field(default_factory=list)
    other_materials_count: int = 0
    other_materials: list[MaterialBriefOut] = Field(default_factory=list)


# --- Профиль и избранное -------------------------------------------------------


class ProfileInstituteOut(BaseModel):
    id: int
    number: int
    name: str
    short_name: str | None = None


class FavoriteRefOut(BaseModel):
    entity_type: str
    entity_id: int
    created_at: datetime | None = None


class ProfileOut(BaseModel):
    institute: ProfileInstituteOut | None = None
    group: GroupOut | None = None
    course: int | None = None
    favorites: list[FavoriteRefOut] = Field(default_factory=list)


class FavoriteTeacherOut(BaseModel):
    id: int
    full_name: str
    department_code: str | None = None
    reviews_count: int = 0
    has_profile: bool = False


class FavoriteSubjectOut(BaseModel):
    id: int
    canonical_name: str


class FavoritesOut(BaseModel):
    groups: list[GroupOut] = Field(default_factory=list)
    subjects: list[FavoriteSubjectOut] = Field(default_factory=list)
    teachers: list[FavoriteTeacherOut] = Field(default_factory=list)
    materials: list[MaterialBriefOut] = Field(default_factory=list)


class ProfileUpdateIn(NulSafeModel):
    """Либо `group_id`, либо пара `institute_id` + `course`."""

    group_id: PositiveInt32 | None = None
    institute_id: PositiveInt32 | None = None
    course: int | None = Field(default=None, ge=1, le=6)


class FavoriteIn(NulSafeModel):
    entity_type: str = Field(pattern="^(group|subject|teacher|material)$")
    entity_id: PositiveInt32


class FavoriteMutationOut(BaseModel):
    ok: bool = True
    created: bool | None = None
    deleted: bool | None = None
