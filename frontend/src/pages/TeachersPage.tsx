import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, ChevronLeft, ChevronRight, FilterX, Network, Search, Sparkles } from "lucide-react";
import {
  getInstitutes,
  getStats,
  getSubjects,
  getTeacherList,
  isAbortError,
  type Institute,
  type Subject,
  type TeacherListItem,
  type TeacherSort,
} from "../api";
import { instituteLabel } from "../lib/labels";
import SearchableSelect from "../components/SearchableSelect";
import TeacherCard from "../components/TeacherCard";
import { SkeletonLine } from "../components/Skeleton";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

const PAGE_SIZE = 12;

const TEACHER_SORT_OPTIONS: Array<{ value: TeacherSort; label: string }> = [
  { value: "relevance", label: "По релевантности" },
  { value: "name", label: "По алфавиту" },
  { value: "reviews", label: "По числу отзывов" },
  { value: "rating", label: "По рейтингу" },
];

const VALID_TEACHER_SORTS = new Set<TeacherSort>(
  TEACHER_SORT_OPTIONS.map((option) => option.value),
);

type ParamPatch = Record<string, string | null>;

function TeacherGridSkeleton({ count = 6 }: { count?: number }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2" aria-hidden="true">
      {Array.from({ length: count }, (_, index) => (
        <div key={index} className="tech-panel flex gap-3 p-4">
          <div className="h-12 w-12 shrink-0 animate-pulse rounded-[2px] bg-surface-2" />
          <div className="flex-1 space-y-2">
            <SkeletonLine className="w-3/4" />
            <SkeletonLine className="w-1/2" />
            <SkeletonLine className="w-2/3" />
          </div>
        </div>
      ))}
    </div>
  );
}

export default function TeachersPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();

  usePageTitle("Преподаватели");

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [items, setItems] = useState<TeacherListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  // L-2: единый счётчик преподавателей с главной (оба экрана — из `/stats`).
  const [statsTeachers, setStatsTeachers] = useState<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    getStats(controller.signal)
      .then((data) => setStatsTeachers(data.teachers))
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[teachers] счётчик /stats недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // M-5: полный список предметов (без обрезки на 500) — поиск внутри SearchableSelect.
  const subjectOptions = useMemo(
    () =>
      subjects.map((subject) => ({
        value: String(subject.id),
        label: subject.canonical_name,
        title: subject.canonical_name,
      })),
    [subjects],
  );

  const q = searchParams.get("q") ?? "";
  const instituteId = searchParams.get("institute_id") ?? "";
  const subjectId = searchParams.get("subject_id") ?? "";
  const withProfile = searchParams.get("has_profile") === "true";
  const rawSort = searchParams.get("sort");
  const explicitSort: TeacherSort | null =
    rawSort && VALID_TEACHER_SORTS.has(rawSort as TeacherSort)
      ? (rawSort as TeacherSort)
      : null;
  const defaultSort: TeacherSort = q.trim() ? "relevance" : "name";
  const effectiveSort: TeacherSort = explicitSort ?? defaultSort;
  const page = Math.max(1, Number(searchParams.get("page") ?? "1") || 1);

  const [queryInput, setQueryInput] = useState(q);

  useEffect(() => {
    setQueryInput(q);
  }, [q]);

  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal)
      .then(setInstitutes)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[teachers] справочник институтов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // Предметы — каскадом от выбранного института.
  useEffect(() => {
    const controller = new AbortController();
    getSubjects(
      { limit: 3000, institute_id: instituteId || undefined },
      controller.signal,
    )
      .then(setSubjects)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[teachers] список предметов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, [instituteId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    getTeacherList(
      {
        q: q || undefined,
        institute_id: instituteId || undefined,
        subject_id: subjectId || undefined,
        has_profile: withProfile ? true : undefined,
        sort: effectiveSort,
        page,
        page_size: PAGE_SIZE,
      },
      controller.signal,
    )
      .then((data) => {
        setItems(data.items);
        setTotal(data.total);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить каталог";
        setError(message);
        setItems([]);
        setTotal(0);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [q, instituteId, subjectId, withProfile, effectiveSort, page, reloadKey, toast]);

  const updateParams = useCallback(
    (patch: ParamPatch, resetPage = true) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [key, value] of Object.entries(patch)) {
            if (value === null || value === "") next.delete(key);
            else next.set(key, value);
          }
          if (resetPage) next.delete("page");
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const submitSearch = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    updateParams({ q: queryInput.trim() || null });
  };

  const resetFilters = () => {
    setQueryInput("");
    setSearchParams(new URLSearchParams(), { replace: true });
  };

  const hasCustomSort = explicitSort !== null && explicitSort !== defaultSort;
  const hasFilters = Boolean(q || instituteId || subjectId || withProfile || hasCustomSort);
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">02 / ПРЕПОДАВАТЕЛИ МАИ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Каталог преподавателей
          </h1>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-muted">
          {loading && items.length === 0
            ? "Загружаем каталог…"
            : `Найдено: ${hasFilters ? total : (statsTeachers ?? total)}`}
        </p>
      </div>

      <div className="mt-6 tech-panel p-4">
        <form onSubmit={submitSearch} className="flex flex-col gap-2 sm:flex-row">
          <div className="relative flex-1">
            <Search
              size={16}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
            />
            <input
              value={queryInput}
              onChange={(event) => setQueryInput(event.target.value)}
              className="tech-input pl-9"
              placeholder="Фамилия, ФИО или прозвище, например: светлый джедай…"
              aria-label="Поиск преподавателя"
            />
          </div>
          <button type="submit" className="tech-btn-primary shrink-0">
            <Search size={15} />
            Найти
          </button>
        </form>

        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <select
              value={instituteId}
              onChange={(event) =>
                updateParams({
                  institute_id: event.target.value || null,
                  subject_id: null,
                })
              }
              className="tech-input"
            >
              <option value="">Все институты</option>
              {institutes.map((institute) => (
                <option key={institute.id} value={institute.id} title={institute.name}>
                  {instituteLabel(institute)}
                </option>
              ))}
            </select>
          </label>

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Предмет
            </span>
            <SearchableSelect
              options={subjectOptions}
              value={subjectId}
              onChange={(next) => updateParams({ subject_id: next || null })}
              emptyLabel={`Все предметы${subjects.length > 0 ? ` (${subjects.length})` : ""}`}
              placeholder="Поиск по названию…"
              ariaLabel="Фильтр предметов"
              disabled={subjects.length === 0}
            />
          </div>

          <div className="flex items-end">
            <button
              type="button"
              aria-pressed={withProfile}
              onClick={() => updateParams({ has_profile: withProfile ? null : "true" })}
              className={`inline-flex w-full items-center justify-center gap-2 border px-3 py-2.5 text-sm font-medium transition-colors ${
                withProfile
                  ? "border-ai/60 bg-ai/10 text-ai"
                  : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
              }`}
            >
              <Sparkles size={14} />
              С ИИ-досье
            </button>
          </div>

          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Сортировка
            </span>
            <select
              value={effectiveSort}
              onChange={(event) => updateParams({ sort: event.target.value || null })}
              aria-label="Сортировка преподавателей"
              className="tech-input"
            >
              {TEACHER_SORT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {hasFilters && (
          <button
            type="button"
            onClick={resetFilters}
            className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-ink-muted transition-colors hover:text-ink"
          >
            <FilterX size={13} />
            Сбросить фильтры
          </button>
        )}
      </div>

      <div className="mt-6">
        {error && (
          <div className="tech-panel border-signal-red/40 p-4">
            <p className="flex items-start gap-2 text-sm text-signal-red">
              <AlertTriangle size={15} className="mt-0.5 shrink-0" />
              {error}
            </p>
            <button
              type="button"
              onClick={() => setReloadKey((value) => value + 1)}
              className="tech-btn-ghost mt-3 text-xs"
            >
              Повторить запрос
            </button>
          </div>
        )}

        {loading && items.length === 0 && <TeacherGridSkeleton count={6} />}

        {items.length > 0 && (
          <div
            aria-busy={loading}
            className={`grid gap-3 transition-opacity duration-150 sm:grid-cols-2 ${
              loading ? "pointer-events-none opacity-60" : "opacity-100"
            }`}
          >
            {items.map((teacher) => (
              <TeacherCard key={teacher.id} teacher={teacher} />
            ))}
          </div>
        )}

        {!loading && !error && items.length === 0 && (
          <div className="tech-panel border-dashed p-10 text-center">
            <p className="text-sm font-semibold text-ink">Никого не нашли</p>
            <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
              Попробуйте фамилию без инициалов или студенческое прозвище — например,
              «светлый джедай».
            </p>
            {/* Пакет G: быстрые переходы из пустого состояния. */}
            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              {hasFilters && (
                <button type="button" onClick={resetFilters} className="tech-btn-ghost text-xs">
                  <FilterX size={13} />
                  Сбросить фильтры
                </button>
              )}
              <Link
                to={q ? `/ai?q=${encodeURIComponent(`Что известно о преподавателе ${q.slice(0, 120)}?`)}` : "/ai"}
                className="tech-btn-ghost text-xs"
              >
                <Sparkles size={13} />
                Спросить ИИ-поиск
              </Link>
              <Link to="/tree" className="tech-btn-primary text-xs">
                <Network size={13} />
                Открыть дерево МАИ
              </Link>
            </div>
          </div>
        )}

        {totalPages > 1 && (
          <div className="mt-6 flex items-center justify-between gap-3 border-t border-line pt-4">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => updateParams({ page: page - 1 > 1 ? String(page - 1) : null }, false)}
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
              disabled={page >= totalPages || loading}
              onClick={() => updateParams({ page: String(page + 1) }, false)}
              className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
            >
              Вперёд
              <ChevronRight size={14} />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
