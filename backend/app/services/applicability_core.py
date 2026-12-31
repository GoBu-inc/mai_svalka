"""Чистое доменное ядро расчёта центроида и `material_applicability` (Трек A.2, только stdlib).

Содержит константы, пороги W2-05, строгие DTO, векторную математику (L2-норма,
центроид, косинусное сходство), правила Уровней 1–4 (`MaterialApplicabilityUpdater`)
и вычисление минимального diff для идемпотентной синхронизации.
0 импортов БД/ML/numpy.
"""
from __future__ import annotations

import math
import operator
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

#: Размерность эмбеддингов USER-bge-m3 (`document_chunks.embedding`, `halfvec(1024)`).
EMBEDDING_DIM = 1024
#: Пороги косинусного сходства USER-bge-m3 (W2-05, Проект C.1 §2.2).
TAU_PROGRAM = 0.62
TAU_INSTITUTE = 0.58
#: Оценка релевантности Уровня 4 (`general_mai`) для `university_core`.
GENERAL_MAI_SCORE = 0.50
#: Зарезервированный предмет «Общее» — запрещён для кросс-институтской раздачи.
FALLBACK_SUBJECT_ID = 24
#: Допустимые `subjects.scope_kind` для Уровней 3–4 (`cross_institute_similar` / `general_mai`).
CROSS_INSTITUTE_ALLOWED_SCOPE_KINDS = frozenset({"multi_institute", "university_core"})
#: Барьерные `subjects.scope_kind` (кросс-институтская раздача запрещена).
BARRIER_SCOPE_KINDS = frozenset({"narrow_dept", "unknown"})
#: Источник ручных переопределений администратора (не перезаписывается авторасчётом).
MANUAL_ADMIN_SOURCE = "manual_admin"

Vector = tuple[float, ...]
ApplicabilityKey = tuple[int, str, int | None, int | None, int | None, int | None, str]


@dataclass(frozen=True, slots=True)
class TeacherGroupBinding:
    """Связь `(teacher_id, subject_id) -> (group_id, institute_id)` из `group_subject_teachers`."""

    group_id: int
    institute_id: int | None


@dataclass(frozen=True, slots=True)
class ProgramSubjectEmbedding:
    """Запись `study_program_subjects` с L2-нормированным вектором аннотации (если есть)."""

    program_id: int
    institute_id: int | None
    embedding: Vector | None
    semesters: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class SubjectApplicabilityContext:
    """Справочный контекст для расчёта применимости одного материала."""

    teacher_bindings: tuple[TeacherGroupBinding, ...] = ()
    program_subjects: tuple[ProgramSubjectEmbedding, ...] = ()
    confirmed_institutes: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class MaterialApplicabilityInput:
    """Снимок полей материала для детерминированного расчёта `material_applicability`."""

    material_id: int
    moderation_status: str
    subject_id: int | None
    scope_kind: str
    origin_institute_id: int | None
    origin_department_id: int | None
    origin_teacher_id: int | None
    teacher_id: int | None = None
    centroid: Vector | None = None
    course: int | None = None
    semester: int | None = None


@dataclass(frozen=True, slots=True)
class ApplicabilityRow:
    """Нормализованная строка таблицы `material_applicability`."""

    material_id: int
    scope_type: str
    match_kind: str
    relevance_score: float
    source: str
    institute_id: int | None = None
    department_id: int | None = None
    program_id: int | None = None
    group_id: int | None = None

    @property
    def unique_key(self) -> ApplicabilityKey:
        return (
            self.material_id, self.scope_type, self.institute_id,
            self.department_id, self.program_id, self.group_id, self.match_kind,
        )

    @property
    def target_id(self) -> int | None:
        return {
            "institute": self.institute_id,
            "department": self.department_id,
            "program": self.program_id,
            "group": self.group_id,
        }.get(self.scope_type)

    def to_sql_params(self) -> dict[str, Any]:
        return {
            "material_id": self.material_id, "scope_type": self.scope_type,
            "institute_id": self.institute_id, "department_id": self.department_id,
            "program_id": self.program_id, "group_id": self.group_id,
            "match_kind": self.match_kind, "relevance_score": self.relevance_score,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class ApplicabilityRefreshResult:
    """Структурированный отчёт инкрементального пересчёта одного материала."""

    material_id: int
    moderation_status: str
    centroid_updated: bool
    has_centroid: bool
    rows_written: int
    rows_deleted: int
    kinds_counts: dict[str, int] = field(default_factory=dict)
    subject_teacher_synced: bool = False


@dataclass(frozen=True, slots=True)
class MissingApplicabilitySummary:
    """Отчёт страховочного добора `missing` и очистки устаревших non-approved строк."""

    dry_run: bool
    candidates_found: int
    stale_non_approved_found: int
    materials_refreshed: int
    stale_materials_cleared: int
    centroids_updated: int
    rows_written: int
    rows_deleted: int
    kinds_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "candidates_found": self.candidates_found,
            "stale_non_approved_found": self.stale_non_approved_found,
            "materials_refreshed": self.materials_refreshed,
            "stale_materials_cleared": self.stale_materials_cleared,
            "centroids_updated": self.centroids_updated,
            "rows_written": self.rows_written,
            "rows_deleted": self.rows_deleted,
            "kinds_counts": dict(self.kinds_counts),
        }


def parse_pg_vector(raw: Any, *, expected_dim: int = EMBEDDING_DIM) -> Vector | None:
    """Парсит `vector`/`halfvec` из PostgreSQL (`[0.1,0.2,...]`) или Python-последовательности."""
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped.startswith("[") or not stripped.endswith("]"):
            return None
        body = stripped[1:-1].strip()
        if not body:
            return None
        try:
            values = [float(part) for part in body.split(",")]
        except ValueError:
            return None
    else:
        try:
            values = [float(x) for x in raw]
        except (TypeError, ValueError):
            return None
    if expected_dim > 0 and len(values) != expected_dim:
        return None
    if not values or not all(math.isfinite(x) for x in values):
        return None
    return tuple(values)


def l2_normalize(vec: Sequence[float] | None) -> Vector | None:
    """L2-нормализация вектора; для нулевого или невалидного вектора возвращает `None`."""
    if vec is None or len(vec) == 0:
        return None
    norm_sq = math.fsum(x * x for x in vec)
    if not math.isfinite(norm_sq):
        return None
    norm = math.sqrt(norm_sq)
    if not math.isfinite(norm) or norm <= 1e-12:
        return None
    inv = 1.0 / norm
    return tuple(x * inv for x in vec)


def compute_centroid_vector(
    raw_vectors: Iterable[Any], *, expected_dim: int = EMBEDDING_DIM
) -> Vector | None:
    """L2-нормированный центроид из чанков (строгий паритет с W2-05)."""
    acc: list[float] | None = None
    count = 0
    for raw in raw_vectors:
        normed = l2_normalize(parse_pg_vector(raw, expected_dim=expected_dim))
        if normed is None:
            continue
        acc = list(normed) if acc is None else [a + b for a, b in zip(acc, normed)]
        count += 1
    if acc is None or count == 0:
        return None
    inv_cnt = 1.0 / count
    return l2_normalize([x * inv_cnt for x in acc])


def format_pg_vector(vec: Sequence[float]) -> str:
    """Форматирует вектор в литерал pgvector (`[0.123456,...]`)."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Скалярное произведение двух L2-нормированных векторов одинаковой длины."""
    return float(sum(map(operator.mul, a, b)))


class MaterialApplicabilityUpdater:
    """Чистые доменные правила расчёта `material_applicability` (Уровни 1–4, W2-05)."""

    def __init__(
        self,
        *,
        tau_program: float = TAU_PROGRAM,
        tau_institute: float = TAU_INSTITUTE,
        general_mai_score: float = GENERAL_MAI_SCORE,
    ) -> None:
        self.tau_program = float(tau_program)
        self.tau_institute = float(tau_institute)
        self.general_mai_score = float(general_mai_score)

    @staticmethod
    def is_cross_institute_allowed(
        subject_id: int | None, scope_kind: str | None
    ) -> bool:
        """Жёсткий барьер W2-05: `narrow_dept` / `unknown` / `id=24` / `NULL` запрещены."""
        if subject_id is None or int(subject_id) == FALLBACK_SUBJECT_ID:
            return False
        return str(scope_kind or "unknown") in CROSS_INSTITUTE_ALLOWED_SCOPE_KINDS

    def compute_rows(
        self,
        item: MaterialApplicabilityInput,
        ctx: SubjectApplicabilityContext,
        *,
        sim_out: list[float] | None = None,
    ) -> list[ApplicabilityRow]:
        """Вычисляет детерминированный набор строк `material_applicability` для материала."""
        if str(item.moderation_status or "").strip().lower() != "approved":
            return []

        rows: list[ApplicabilityRow] = []
        seen: set[ApplicabilityKey] = set()
        mid = int(item.material_id)

        def _add(
            scope_type: str,
            match_kind: str,
            relevance_score: float,
            source: str,
            *,
            institute_id: int | None = None,
            department_id: int | None = None,
            program_id: int | None = None,
            group_id: int | None = None,
        ) -> None:
            row = ApplicabilityRow(
                material_id=mid, scope_type=scope_type,
                institute_id=institute_id, department_id=department_id,
                program_id=program_id, group_id=group_id,
                match_kind=match_kind,
                relevance_score=max(0.0, min(1.0, round(float(relevance_score), 4))),
                source=source,
            )
            if row.unique_key not in seen:
                seen.add(row.unique_key)
                rows.append(row)

        # Уровень 1: exact_teacher (GST пары teacher_id + subject_id).
        if item.origin_teacher_id is not None and item.subject_id is not None:
            for binding in ctx.teacher_bindings:
                _add("group", "exact_teacher", 1.0, "gst_rule", group_id=int(binding.group_id))
                if binding.institute_id is not None:
                    _add(
                        "institute", "exact_teacher", 1.0, "gst_rule",
                        institute_id=int(binding.institute_id),
                    )

        # Уровень 2: фактическое происхождение (origin — БЕЗ COALESCE из subjects.department_id).
        if item.origin_institute_id is not None:
            _add(
                "institute", "same_program", 1.0, "origin",
                institute_id=int(item.origin_institute_id),
            )
        if item.origin_department_id is not None:
            _add(
                "department", "same_department", 1.0, "origin",
                department_id=int(item.origin_department_id),
            )

        # Жёсткий барьер W2-05: narrow_dept / unknown / id=24 / NULL запрещены для Уровней 3–4.
        if not self.is_cross_institute_allowed(item.subject_id, item.scope_kind):
            return rows

        # Уровень 3: cross_institute_similar (USER-bge-m3 по центроиду материала).
        covered_insts: set[int] = set()
        if item.origin_institute_id is not None:
            covered_insts.add(int(item.origin_institute_id))

        if item.centroid is not None:
            target_sems: set[int] = set()
            if item.semester is not None and 1 <= int(item.semester) <= 12:
                target_sems = {int(item.semester)}
            elif item.course is not None and 1 <= int(item.course) <= 6:
                c = int(item.course)
                target_sems = {c * 2 - 1, c * 2}
            best_by_inst: dict[int, float] = {}
            for ps in ctx.program_subjects:
                if ps.embedding is None or len(ps.embedding) != len(item.centroid):
                    continue
                if target_sems and ps.semesters and not (target_sems & set(ps.semesters)):
                    continue
                sim = cosine_similarity(ps.embedding, item.centroid)
                if sim_out is not None:
                    sim_out.append(sim)
                if sim >= self.tau_program:
                    _add(
                        "program", "cross_institute_similar", sim, "program_bge",
                        program_id=int(ps.program_id),
                    )
                if ps.institute_id is not None and sim >= self.tau_institute:
                    inst_id = int(ps.institute_id)
                    if sim > best_by_inst.get(inst_id, -1.0):
                        best_by_inst[inst_id] = sim
            for target_inst, max_sim in best_by_inst.items():
                if item.origin_institute_id is not None and target_inst == int(item.origin_institute_id):
                    continue
                _add(
                    "institute", "cross_institute_similar", max_sim, "program_bge",
                    institute_id=target_inst,
                )
                covered_insts.add(target_inst)

        # Уровень 4: general_mai (score=0.50) для непокрытых подтверждённых институтов university_core.
        if str(item.scope_kind) == "university_core":
            for target_inst in sorted(ctx.confirmed_institutes):
                if target_inst not in covered_insts:
                    _add(
                        "institute", "general_mai", self.general_mai_score, "gst_rule",
                        institute_id=int(target_inst),
                    )
        return rows


DEFAULT_UPDATER = MaterialApplicabilityUpdater()


def int_or_none(val: Any) -> int | None:
    return int(val) if val is not None else None


def build_context(
    teacher_rows: Sequence[Any], sps_rows: Sequence[Any], gst_inst_rows: Sequence[Any]
) -> SubjectApplicabilityContext:
    bindings = tuple(
        TeacherGroupBinding(group_id=int(r[0]), institute_id=int_or_none(r[1]))
        for r in teacher_rows
    )
    prog_subjects: list[ProgramSubjectEmbedding] = []
    confirmed: set[int] = {int(r[0]) for r in gst_inst_rows if r[0] is not None}
    for row in sps_rows:
        pid, iid, emb_txt = row[0], row[1], row[2]
        raw_sems = row[3] if len(row) > 3 else ()
        sems_tuple = tuple(int(s) for s in (raw_sems or ()) if s is not None)
        inst_id = int_or_none(iid)
        if inst_id is not None:
            confirmed.add(inst_id)
        emb = l2_normalize(parse_pg_vector(emb_txt)) if emb_txt else None
        prog_subjects.append(ProgramSubjectEmbedding(int(pid), inst_id, emb, sems_tuple))
    return SubjectApplicabilityContext(bindings, tuple(prog_subjects), frozenset(confirmed))


def build_input_from_row(
    mat_row: dict[str, Any], *, effective_centroid: Vector | None
) -> MaterialApplicabilityInput:
    return MaterialApplicabilityInput(
        material_id=int(mat_row["id"]),
        moderation_status=str(mat_row["moderation_status"] or "approved"),
        subject_id=int_or_none(mat_row["subject_id"]),
        scope_kind=str(mat_row["scope_kind"] or "unknown"),
        origin_institute_id=int_or_none(mat_row["origin_institute_id"]),
        origin_department_id=int_or_none(mat_row["origin_department_id"]),
        origin_teacher_id=int_or_none(mat_row["origin_teacher_id"]),
        teacher_id=int_or_none(mat_row["teacher_id"]),
        centroid=effective_centroid,
        course=int_or_none(mat_row.get("course")),
        semester=int_or_none(mat_row.get("semester")),
    )


def diff_applicability_rows(
    material_id: int,
    existing_rows: Sequence[dict[str, Any]],
    desired_rows: Sequence[ApplicabilityRow],
    *,
    allow_cross: bool = True,
) -> tuple[list[int], list[dict[str, Any]]]:
    """Вычисляет минимальный diff `(ids_to_delete, to_upsert)` для строгой идемпотентности.

    Сохраняет ручные строки `source='manual_admin'`, кроме случаев прямого нарушения
    жёсткого барьера W2-05 (`allow_cross=False` запрещает `cross_institute_similar`/`general_mai`).
    """
    desired_by_key = {row.unique_key: row for row in desired_rows}
    existing_by_key: dict[ApplicabilityKey, tuple[float, str]] = {}
    manual_keys: set[ApplicabilityKey] = set()
    ids_to_delete: list[int] = []
    for er in existing_rows:
        mk = str(er["match_kind"])
        key: ApplicabilityKey = (
            int(material_id), str(er["scope_type"]), int_or_none(er["institute_id"]),
            int_or_none(er["department_id"]), int_or_none(er["program_id"]),
            int_or_none(er["group_id"]), mk,
        )
        src = str(er["source"])
        if src == MANUAL_ADMIN_SOURCE:
            if not allow_cross and mk in ("cross_institute_similar", "general_mai"):
                ids_to_delete.append(int(er["id"]))
            else:
                manual_keys.add(key)
            continue
        if key not in desired_by_key:
            ids_to_delete.append(int(er["id"]))
        else:
            existing_by_key[key] = (float(er["relevance_score"]), src)

    to_upsert = [
        row.to_sql_params()
        for row in desired_rows
        if row.unique_key not in manual_keys
        and (
            (prev := existing_by_key.get(row.unique_key)) is None
            or abs(prev[0] - row.relevance_score) >= 1e-6
            or prev[1] != row.source
        )
    ]
    return ids_to_delete, to_upsert


def build_refresh_result(
    mid: int,
    status: str,
    *,
    centroid_updated: bool = False,
    has_centroid: bool = False,
    rows_written: int = 0,
    rows_deleted: int = 0,
    desired_rows: Sequence[ApplicabilityRow] = (),
    subject_teacher_synced: bool = False,
) -> ApplicabilityRefreshResult:
    return ApplicabilityRefreshResult(
        material_id=int(mid),
        moderation_status=status,
        centroid_updated=centroid_updated,
        has_centroid=has_centroid,
        rows_written=rows_written,
        rows_deleted=rows_deleted,
        kinds_counts=dict(Counter(r.match_kind for r in desired_rows)),
        subject_teacher_synced=subject_teacher_synced,
    )
