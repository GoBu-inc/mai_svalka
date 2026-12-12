import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Clock,
  FileText,
  Network,
  Users,
} from "lucide-react";
import {
  getStats,
  getTreeInstitutes,
  getTreeSubjectTeachers,
  getTreeSubjects,
  isAbortError,
  type Stats,
  type TreeInstitute,
  type TreeSubject,
  type TreeTeacher,
} from "../api";
import TeacherCard from "../components/TeacherCard";
import { SkeletonLine } from "../components/Skeleton";
import { useToast } from "../components/ToastProvider";

const PAGE_SIZE = 12;

const EMPTY_STATS: Stats = {
  materials: 0,
  teachers: 0,
  teachers_with_profile: 0,
  institutes: 0,
  articles: 0,
};

function toNumber(value: string | null): number | null {
  const parsed = Number(value ?? "");
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

/** P2-6: у И11/И12 пока нет ни кафедр, ни преподавателей, ни материалов. */
function isEmptyInstitute(institute: TreeInstitute): boolean {
  return (
    institute.departments_count === 0 &&
    institute.teachers_count === 0 &&
    institute.materials_count === 0
  );
}

/** Телеметрия уровня 1: подсвечиваем ненулевые значения. */
function Telemetry({ label, value }: { label: string; value: number }) {
  return (
    <span className="flex flex-col gap-1">
      <span className={`font-mono text-sm ${value > 0 ? "text-ink" : "text-ink-dim"}`}>
        {value}
      </span>
      <span className="font-mono text-[9px] uppercase tracking-[0.1em] text-ink-dim">{label}</span>
    </span>
  );
}

export default function TreePage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();

  const instituteId = toNumber(searchParams.get("institute_id"));
  const subjectId = toNumber(searchParams.get("subject_id"));
  const page = Math.max(1, Number(searchParams.get("page") ?? "1") || 1);

  const [institutes, setInstitutes] = useState<TreeInstitute[]>([]);
  const [subjects, setSubjects] = useState<TreeSubject[]>([]);
  const [teachers, setTeachers] = useState<TreeTeacher[]>([]);
  const [teachersTotal, setTeachersTotal] = useState(0);
  const [stats, setStats] = useState<Stats>(EMPTY_STATS);

  const [loadingInstitutes, setLoadingInstitutes] = useState(true);
  const [loadingSubjects, setLoadingSubjects] = useState(false);
  const [loadingTeachers, setLoadingTeachers] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Живые счётчики стенда — те же цифры, что в PostgreSQL (P1-6).
  useEffect(() => {
    const controller = new AbortController();
    getStats(controller.signal)
      .then(setStats)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[tree] счётчики стенда недоступны", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // Уровень 1: 12 институтов.
  useEffect(() => {
    const controller = new AbortController();
    setLoadingInstitutes(true);
    getTreeInstitutes(controller.signal)
      .then(setInstitutes)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить институты";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingInstitutes(false);
      });
    return () => controller.abort();
  }, [toast]);

  // Уровень 2: предметы выбранного института.
  useEffect(() => {
    if (instituteId === null) {
      setSubjects([]);
      return;
    }
    const controller = new AbortController();
    setLoadingSubjects(true);
    getTreeSubjects(instituteId, controller.signal)
      .then(setSubjects)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить предметы";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSubjects(false);
      });
    return () => controller.abort();
  }, [instituteId, toast]);

  // Уровень 3: преподаватели предмета (+ total из X-Total-Count).
  useEffect(() => {
    if (subjectId === null) {
      setTeachers([]);
      setTeachersTotal(0);
      return;
    }
    const controller = new AbortController();
    setLoadingTeachers(true);
    getTreeSubjectTeachers(
      subjectId,
      { institute_id: instituteId ?? undefined, page, page_size: PAGE_SIZE },
      controller.signal,
    )
      .then(({ items, total }) => {
        setTeachers(items);
        setTeachersTotal(total ?? items.length);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить преподавателей";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingTeachers(false);
      });
    return () => controller.abort();
  }, [subjectId, instituteId, page, toast]);

  const updateParams = useCallback(
    (patch: Record<string, string | null>) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [key, value] of Object.entries(patch)) {
            if (value === null || value === "") next.delete(key);
            else next.set(key, value);
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const openInstitute = (id: number) => updateParams({ institute_id: String(id), subject_id: null });
  const openSubject = (id: number) => updateParams({ subject_id: String(id), page: null });

  const currentInstitute = institutes.find((item) => item.id === instituteId) ?? null;
  const currentSubject = subjects.find((item) => item.id === subjectId) ?? null;
  const totalPages = Math.max(1, Math.ceil(teachersTotal / PAGE_SIZE));
  const teachersSum = institutes.reduce((sum, item) => sum + item.teachers_count, 0);
  const teachersTotalLive = stats.teachers > 0 ? stats.teachers : teachersSum;
  // P1-3: сумма «предметы + Без предмета» обязана совпадать с плашкой института.
  const subjectsMaterials = subjects.reduce((sum, item) => sum + item.materials_count, 0);
  const noSubjectMaterials = currentInstitute
    ? Math.max(0, currentInstitute.materials_count - subjectsMaterials)
    : 0;

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">01 / ДЕРЕВО ЗНАНИЙ МАИ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Институт → предмет → преподаватель
          </h1>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-muted">
          {institutes.length || stats.institutes} институтов · {teachersTotalLive} преподавателей ·{" "}
          {stats.materials} материалов
        </p>
      </div>

      <nav className="mt-5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.12em]">
        <button
          type="button"
          onClick={() => updateParams({ institute_id: null, subject_id: null, page: null })}
          className={`transition-colors ${currentInstitute ? "text-ink-dim hover:text-cyan" : "text-cyan"}`}
        >
          МАИ / ВСЕ ИНСТИТУТЫ
        </button>
        {currentInstitute && (
          <>
            <ChevronRight size={11} className="text-ink-dim" />
            <button
              type="button"
              onClick={() => updateParams({ subject_id: null, page: null })}
              className={`transition-colors ${currentSubject ? "text-ink-dim hover:text-cyan" : "text-cyan"}`}
            >
              ИНСТИТУТ №{currentInstitute.number}
            </button>
          </>
        )}
        {currentSubject && (
          <>
            <ChevronRight size={11} className="text-ink-dim" />
            <span className="text-cyan">{currentSubject.canonical_name}</span>
          </>
        )}
      </nav>

      {error && (
        <div className="tech-panel mt-6 border-signal-red/40 p-4">
          <p className="flex items-start gap-2 text-sm text-signal-red">
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            {error}
          </p>
        </div>
      )}

      {/* Уровень 1 — институты */}
      {!currentInstitute && (
        <section className="mt-6" aria-label="Институты МАИ">
          {loadingInstitutes ? (
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 6 }, (_, index) => (
                <div key={index} className="tech-panel space-y-3 p-5">
                  <SkeletonLine className="w-12" />
                  <SkeletonLine className="w-3/4" />
                  <SkeletonLine className="w-1/2" />
                </div>
              ))}
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {institutes.map((institute) => {
                // P2-6: И11/И12 пока пустые — неактивная плашка вместо пустого экрана.
                if (isEmptyInstitute(institute)) {
                  return (
                    <div
                      key={institute.id}
                      className="tech-card flex flex-col border-t-2 border-t-mai/30 p-5 opacity-70"
                      aria-disabled="true"
                    >
                      <span className="flex items-start justify-between gap-3">
                        <span className="font-mono text-2xl font-semibold leading-none text-ink-dim">
                          {String(institute.number).padStart(2, "0")}
                        </span>
                        <Clock size={16} className="text-ink-dim" />
                      </span>
                      <span className="mt-3 block text-sm font-semibold leading-snug text-ink-muted">
                        {institute.name}
                      </span>
                      <span className="mt-4 flex items-end justify-between gap-3 border-t border-line pt-3">
                        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                          Материалы собираются
                        </span>
                        <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                          скоро
                        </span>
                      </span>
                    </div>
                  );
                }
                return (
                  <button
                    key={institute.id}
                    type="button"
                    onClick={() => openInstitute(institute.id)}
                    className={`tech-card group flex flex-col border-t-2 p-5 text-left ${
                      institute.materials_count > 0 ? "border-t-cyan" : "border-t-mai/60"
                    }`}
                  >
                    <span className="flex items-start justify-between gap-3">
                      <span className="font-mono text-2xl font-semibold leading-none text-ink">
                        {String(institute.number).padStart(2, "0")}
                      </span>
                      <Network
                        size={16}
                        className={institute.materials_count > 0 ? "text-cyan" : "text-ink-dim"}
                      />
                    </span>
                    <span className="mt-3 block text-sm font-semibold leading-snug text-ink">
                      {institute.name}
                    </span>
                    <span className="mt-4 flex items-end justify-between gap-3 border-t border-line pt-3">
                      <span className="flex gap-5">
                        <Telemetry label="Кафедр" value={institute.departments_count} />
                        <Telemetry label="Преподавателей" value={institute.teachers_count} />
                        <Telemetry label="Материалов" value={institute.materials_count} />
                      </span>
                      <ArrowRight
                        size={15}
                        className="text-ink-dim transition-transform group-hover:translate-x-0.5 group-hover:text-cyan"
                      />
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* Уровень 2 — предметы института */}
      {currentInstitute && (
        <section className="mt-6" aria-label="Предметы института">
          <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-3">
            <div>
              <p className="tech-kicker">ИНСТИТУТ №{currentInstitute.number}</p>
              <h2 className="mt-2 text-xl font-bold text-ink sm:text-2xl">{currentInstitute.name}</h2>
            </div>
            <Link
              to={`/library?institute_id=${currentInstitute.id}`}
              className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan transition-colors hover:text-ink"
            >
              Все материалы института в библиотеке
              <ArrowRight size={13} />
            </Link>
          </div>

          {loadingSubjects && (
            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {Array.from({ length: 3 }, (_, index) => (
                <div key={index} className="tech-panel space-y-3 p-4">
                  <SkeletonLine className="w-3/4" />
                  <SkeletonLine className="w-1/2" />
                </div>
              ))}
            </div>
          )}

          {!loadingSubjects && subjects.length === 0 && noSubjectMaterials === 0 && (
            <div className="tech-panel mt-4 border-dashed p-8 text-center">
              <p className="text-sm font-semibold text-ink">Предметы пока не привязаны</p>
              <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
                У этого института нет предметов в дереве, но материалы кафедр доступны в
                библиотеке.
              </p>
              <Link to={`/library?institute_id=${currentInstitute.id}`} className="tech-btn-primary mt-4 text-xs">
                Открыть библиотеку
                <ArrowRight size={13} />
              </Link>
            </div>
          )}

          {!loadingSubjects && (subjects.length > 0 || noSubjectMaterials > 0) && (
            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {subjects.map((subject) => {
                // `teachers_count` теперь считается по предмету (кафедра + subjects_json
                // + материалы); fallback на преподавателей кафедры оставлен для
                // совместимости со старыми ответами API.
                const teachersCount =
                  subject.teachers_count > 0
                    ? subject.teachers_count
                    : subject.department_teachers_count;
                return (
                  <div key={subject.id} className="tech-card flex flex-col gap-3 p-4">
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-sm font-semibold leading-snug text-ink">
                        {subject.canonical_name}
                      </span>
                      {subject.department_code && (
                        <span className="tech-badge shrink-0 border-line bg-surface-2 text-ink-muted">
                          Каф. {subject.department_code}
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      {/* Нули не показываем: «0 преподавателей» выглядело как баг (P1-4). */}
                      {teachersCount > 0 && (
                        <span
                          className="tech-badge border-line text-ink-dim"
                          title="Преподаватели предмета: кафедра + досье + материалы"
                        >
                          <Users size={11} />
                          {teachersCount}
                        </span>
                      )}
                      <span className="tech-badge border-line text-ink-dim" title="Материалы предмета">
                        <FileText size={11} />
                        {subject.materials_count}
                      </span>
                    </div>

                    <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-line pt-3">
                      <button
                        type="button"
                        onClick={() => openSubject(subject.id)}
                        className="tech-btn-ghost px-3 py-1.5 text-xs"
                      >
                        <Users size={13} />
                        Преподаватели
                      </button>
                      <Link
                        to={`/library?institute_id=${currentInstitute.id}&subject_id=${subject.id}`}
                        className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan transition-colors hover:text-ink"
                      >
                        Материалы предмета
                        <ArrowRight size={12} />
                      </Link>
                    </div>
                  </div>
                );
              })}

              {noSubjectMaterials > 0 && (
                // P1-3: без этой карточки материалы института с `subject_id IS NULL`
                // были не видны, и сумма по предметам не сходилась с плашкой института.
                <Link
                  to={`/library?institute_id=${currentInstitute.id}&no_subject=true`}
                  className="tech-card flex flex-col gap-3 border-t-2 border-t-mai/60 p-4"
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="text-sm font-semibold leading-snug text-ink">
                      Без предмета
                    </span>
                    <span className="tech-badge shrink-0 border-line bg-surface-2 text-ink-muted">
                      Прочее
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className="tech-badge border-line text-ink-dim"
                      title="Материалы института без привязки к предмету"
                    >
                      <FileText size={11} />
                      {noSubjectMaterials}
                    </span>
                  </div>

                  <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-line pt-3">
                    <span className="text-xs leading-relaxed text-ink-muted">
                      Материалы института вне предметов
                    </span>
                    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan">
                      В библиотеку
                      <ArrowRight size={12} />
                    </span>
                  </div>
                </Link>
              )}
            </div>
          )}
        </section>
      )}

      {/* Уровень 3 — преподаватели предмета */}
      {currentSubject && (
        <section className="mt-6" aria-label="Преподаватели предмета">
          <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-3">
            <div>
              <p className="tech-kicker">
                ПРЕДМЕТ{currentInstitute ? ` · ИНСТИТУТ №${currentInstitute.number}` : ""}
              </p>
              <h2 className="mt-2 text-xl font-bold text-ink sm:text-2xl">
                {currentSubject.canonical_name}
              </h2>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => updateParams({ subject_id: null, page: null })}
                className="tech-btn-ghost text-xs"
              >
                <ArrowLeft size={13} />
                Назад к предметам
              </button>
              <Link
                to={`/library?institute_id=${currentInstitute?.id ?? ""}&subject_id=${currentSubject.id}`}
                className="tech-btn-primary text-xs"
              >
                <FileText size={13} />
                Материалы предмета
              </Link>
            </div>
          </div>

          <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
            Найдено: {loadingTeachers ? "…" : teachersTotal}
          </p>

          {loadingTeachers && teachers.length === 0 && (
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              {Array.from({ length: 4 }, (_, index) => (
                <div key={index} className="tech-panel flex gap-3 p-4">
                  <div className="h-12 w-12 shrink-0 animate-pulse rounded-[2px] bg-surface-2" />
                  <div className="flex-1 space-y-2">
                    <SkeletonLine className="w-3/4" />
                    <SkeletonLine className="w-1/2" />
                  </div>
                </div>
              ))}
            </div>
          )}

          {teachers.length > 0 && (
            <div
              aria-busy={loadingTeachers}
              className={`mt-4 grid gap-3 transition-opacity duration-150 sm:grid-cols-2 ${
                loadingTeachers ? "pointer-events-none opacity-60" : "opacity-100"
              }`}
            >
              {teachers.map((teacher) => (
                <TeacherCard key={teacher.id} teacher={teacher} />
              ))}
            </div>
          )}

          {!loadingTeachers && teachers.length === 0 && (
            <div className="tech-panel mt-4 border-dashed p-8 text-center">
              <Users size={20} className="mx-auto text-ink-dim" />
              <p className="mt-3 text-sm font-semibold text-ink">Преподаватели не привязаны</p>
              <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
                Ни у материалов, ни у кафедры предмета нет преподавателей. Найдите человека в
                общем каталоге.
              </p>
              <Link to="/teachers" className="tech-btn-primary mt-4 text-xs">
                Открыть каталог преподавателей
                <ArrowRight size={13} />
              </Link>
            </div>
          )}

          {totalPages > 1 && (
            <div className="mt-6 flex items-center justify-between gap-3 border-t border-line pt-4">
              <button
                type="button"
                disabled={page <= 1 || loadingTeachers}
                onClick={() =>
                  updateParams({ page: page - 1 > 1 ? String(page - 1) : null })
                }
                className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft size={14} />
                Назад
              </button>
              <span className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-muted">
                Стр. {page} из {totalPages}
              </span>
              <button
                type="button"
                disabled={page >= totalPages || loadingTeachers}
                onClick={() => updateParams({ page: String(page + 1) })}
                className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
              >
                Вперёд
                <ChevronRight size={14} />
              </button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
