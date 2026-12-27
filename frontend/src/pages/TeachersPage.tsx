import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, ChevronLeft, ChevronRight, FilterX, Network, Search, SlidersHorizontal, Sparkles, X } from "lucide-react";
import {
  getSubjectsPage,
  getTeacherList,
  getTreeInstitutes,
  isAbortError,
  type Subject,
  type TeacherListItem,
  type TeacherSort,
  type TreeInstitute,
} from "../api";
import { instituteLabel } from "../lib/labels";
import { toRussianErrorMessage } from "../lib/errorMessages";
import SearchableSelect from "../components/SearchableSelect";
import TeacherCard from "../components/TeacherCard";
import { SkeletonLine } from "../components/Skeleton";
import { DarkSelect } from "@/components/ui/select";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

const PAGE_SIZE = 12;
const FILTERS_OPEN_KEY = "mai_teachers_filters_open";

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

function readFiltersOpen(): boolean {
  try {
    return window.sessionStorage.getItem(FILTERS_OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

function normalizeNameTokens(value: string): string[] {
  return value
    .toLowerCase()
    .replace(/ё/g, "е")
    .split(/[\s.,()«»"'-]+/)
    .filter(Boolean);
}

/**
 * Скрывает явного бесфамильного дубля в текущей выдаче только при наличии полного
 * тёзки с фамилией и строго большим числом отзывов (UX-010).
 */
function filterSurnamelessDuplicates(list: TeacherListItem[]): TeacherListItem[] {
  if (list.length < 2) return list;
  const tokenized = list.map((item) => ({
    item,
    tokens: normalizeNameTokens(item.full_name),
    surnameNorm: normalizeNameTokens(item.surname)[0] ?? "",
  }));

  return tokenized
    .filter(({ item, tokens, surnameNorm }) => {
      if (tokens.length === 0 || tokens.length >= 3) return true;
      const isLikelySurnameless =
        tokens.length === 1 || !surnameNorm || tokens[0] !== surnameNorm;
      if (!isLikelySurnameless) return true;

      const hasFullMatch = tokenized.some((other) => {
        if (other.item.id === item.id) return false;
        if (other.item.reviews_count <= item.reviews_count) return false;
        if (other.tokens.length <= tokens.length) return false;
        const otherSet = new Set([
          ...other.tokens,
          ...other.item.aliases.flatMap((alias) => normalizeNameTokens(alias)),
        ]);
        return tokens.every((tok) => otherSet.has(tok));
      });
      return !hasFullMatch;
    })
    .map((entry) => entry.item);
}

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

  const [institutes, setInstitutes] = useState<TreeInstitute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [subjectsTotal, setSubjectsTotal] = useState<number | null>(null);
  const [subjectsLoading, setSubjectsLoading] = useState(false);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [subjectLabel, setSubjectLabel] = useState("");
  const [items, setItems] = useState<TeacherListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [filtersOpen, setFiltersOpen] = useState(readFiltersOpen);

  const toggleFiltersOpen = () => {
    setFiltersOpen((prev) => {
      const next = !prev;
      try {
        window.sessionStorage.setItem(FILTERS_OPEN_KEY, next ? "1" : "0");
      } catch {
        // ignore
      }
      return next;
    });
  };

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

  const instituteOptions = useMemo(
    () =>
      institutes.map((institute) => ({
        value: String(institute.id),
        label: `${instituteLabel(institute)}${
          institute.teachers_count > 0 ? ` · ${institute.teachers_count}` : ""
        }`,
        title: institute.name,
      })),
    [institutes],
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
    getTreeInstitutes(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setInstitutes(data);
      })
      .catch(() => {
        // Не блокируем каталог преподавателей при сбое списка институтов.
      });
    return () => controller.abort();
  }, []);

  // Предметы — каскадом от выбранного института + серверный поиск (без limit: 3000).
  useEffect(() => {
    const controller = new AbortController();
    setSubjectsLoading(true);
    getSubjectsPage(
      {
        q: subjectSearch || undefined,
        limit: subjectSearch ? 50 : 100,
        institute_id: instituteId || undefined,
        include_id: subjectId ? Number(subjectId) || undefined : undefined,
      },
      controller.signal,
    )
      .then(({ items: subjectItems, total: subjTotal }) => {
        if (controller.signal.aborted) return;
        setSubjects(subjectItems);
        setSubjectsTotal(subjTotal);
        if (subjectId) {
          const matched = subjectItems.find((item) => String(item.id) === subjectId);
          if (matched) setSubjectLabel(matched.canonical_name);
        }
      })
      .catch(() => {
        // Не блокируем каталог преподавателей при сбое списка предметов.
      })
      .finally(() => {
        if (!controller.signal.aborted) setSubjectsLoading(false);
      });
    return () => controller.abort();
  }, [instituteId, subjectId, subjectSearch]);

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
        if (controller.signal.aborted) return;
        setItems(data.items);
        setTotal(data.total);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message = toRussianErrorMessage(requestError, "teacher");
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
        { replace: false },
      );
    },
    [setSearchParams],
  );

  const handleInstituteChange = useCallback(
    (next: string) => {
      setSubjectSearch("");
      setSubjectLabel("");
      updateParams({
        institute_id: next || null,
        subject_id: null,
      });
    },
    [updateParams],
  );

  const submitSearch = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    updateParams({ q: queryInput.trim() || null });
  };

  const resetFilters = () => {
    setQueryInput("");
    setSubjectSearch("");
    setSubjectLabel("");
    setSearchParams(new URLSearchParams(), { replace: false });
  };

  const visibleItems = useMemo(() => filterSurnamelessDuplicates(items), [items]);

  const hasCustomSort = explicitSort !== null && explicitSort !== defaultSort;
  const hasFilters = Boolean(q || instituteId || subjectId || withProfile || hasCustomSort);
  const activeFilterCount =
    [q, instituteId, subjectId].filter(Boolean).length +
    (withProfile ? 1 : 0) +
    (hasCustomSort ? 1 : 0);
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
          {loading && items.length === 0 ? "Загружаем каталог…" : `Найдено: ${total}`}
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
              maxLength={200}
              className="tech-input pl-9 pr-10"
              placeholder="ФИО или прозвище…"
              aria-label="Поиск преподавателя"
            />
            {queryInput && (
              <button
                type="button"
                onClick={() => {
                  setQueryInput("");
                  updateParams({ q: null });
                }}
                aria-label="Очистить поиск"
                className="absolute right-1 top-1/2 grid h-9 w-9 -translate-y-1/2 place-items-center text-ink-dim transition-colors hover:text-ink"
              >
                <X size={14} />
              </button>
            )}
          </div>
          <button type="submit" className="tech-btn-primary min-h-[40px] shrink-0">
            <Search size={15} />
            Найти
          </button>
        </form>

        <div className="mt-3 md:hidden">
          <button
            type="button"
            onClick={toggleFiltersOpen}
            aria-expanded={filtersOpen}
            className="tech-btn-ghost min-h-[40px] w-full justify-center text-xs"
          >
            <SlidersHorizontal size={14} />
            Фильтры ({activeFilterCount})
          </button>
        </div>

        <div className={`${filtersOpen ? "block" : "hidden"} md:block`}>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <DarkSelect
              value={instituteId}
              onValueChange={handleInstituteChange}
              options={instituteOptions}
              emptyLabel="Все институты"
              ariaLabel="Фильтр по институту"
            />
          </div>

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Предмет
            </span>
            <SearchableSelect
              options={subjectOptions}
              value={subjectId}
              onChange={(next) => {
                const matched = subjects.find((item) => String(item.id) === next);
                setSubjectLabel(matched?.canonical_name ?? "");
                updateParams({ subject_id: next || null });
              }}
              onSearch={setSubjectSearch}
              loading={subjectsLoading}
              totalCount={subjectsTotal}
              selectedLabel={subjectLabel}
              emptyLabel={`Все предметы${subjectsTotal !== null ? ` (${subjectsTotal})` : ""}`}
              placeholder="Поиск по названию…"
              ariaLabel="Фильтр предметов"
              disabled={!subjectSearch && subjectsTotal === 0}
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

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Сортировка
            </span>
            <DarkSelect
              value={effectiveSort}
              onValueChange={(next) => updateParams({ sort: next || null })}
              options={TEACHER_SORT_OPTIONS}
              ariaLabel="Сортировка преподавателей"
            />
          </div>
        </div>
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

        {visibleItems.length > 0 && (
          <div
            aria-busy={loading}
            className={`grid gap-3 transition-opacity duration-150 sm:grid-cols-2 ${
              loading ? "pointer-events-none opacity-60" : "opacity-100"
            }`}
          >
            {visibleItems.map((teacher) => (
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
