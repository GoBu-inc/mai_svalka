import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, ChevronLeft, ChevronRight, FilterX, GraduationCap, Plus, Search, SlidersHorizontal, Sparkles, X } from "lucide-react";
import {
  getMaterials,
  getSubjectsPage,
  getTreeInstitutes,
  isAbortError,
  type MaterialListItem,
  type MaterialSort,
  type Subject,
  type TreeInstitute,
} from "../api";
import { MATERIAL_TYPE_OPTIONS, instituteLabel } from "../lib/labels";
import { toRussianErrorMessage } from "../lib/errorMessages";
import MaterialCard from "../components/MaterialCard";
import SearchableSelect from "../components/SearchableSelect";
import { MaterialListSkeleton } from "../components/Skeleton";
import { DarkSelect } from "@/components/ui/select";
import { useToast } from "../components/ToastProvider";
import { useProfile } from "../context/ProfileContext";
import { usePageTitle } from "../lib/usePageTitle";

const PAGE_SIZE = 12;
const FILTERS_OPEN_KEY = "mai_library_filters_open";

const COURSE_OPTIONS = [1, 2, 3, 4, 5, 6].map((value) => ({
  value: String(value),
  label: `${value} курс`,
}));

const SORT_OPTIONS: Array<{ value: MaterialSort; label: string }> = [
  { value: "relevance", label: "По релевантности" },
  { value: "created_at", label: "Сначала новые" },
  { value: "score", label: "По рейтингу" },
  { value: "downloads", label: "По скачиваниям" },
];

const VALID_SORTS = new Set<MaterialSort>(SORT_OPTIONS.map((option) => option.value));

type ParamPatch = Record<string, string | number | null>;

function readFiltersOpen(): boolean {
  try {
    return window.sessionStorage.getItem(FILTERS_OPEN_KEY) === "1";
  } catch {
    return false;
  }
}

export default function LibraryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { profile } = useProfile();

  usePageTitle("Библиотека");

  const [items, setItems] = useState<MaterialListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [institutes, setInstitutes] = useState<TreeInstitute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [subjectsTotal, setSubjectsTotal] = useState<number | null>(null);
  const [subjectsLoading, setSubjectsLoading] = useState(false);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [subjectLabel, setSubjectLabel] = useState("");
  // Мобильные фильтры: свёрнуты в кнопку «Фильтры (N)», на md+ всегда открыты.
  const [filtersOpen, setFiltersOpen] = useState(readFiltersOpen);

  const q = searchParams.get("q") ?? "";
  const instituteId = searchParams.get("institute_id") ?? "";
  const subjectId = searchParams.get("subject_id") ?? "";
  const rawCourse = searchParams.get("course") ?? "";
  const course = /^[1-6]$/.test(rawCourse) ? rawCourse : "";
  const type = searchParams.get("type") ?? "";
  // P1-3: карточка «Без предмета (N)» в дереве ведёт сюда с `no_subject=true`.
  const noSubject = searchParams.get("no_subject") === "true";
  const rawSort = searchParams.get("sort");
  const explicitSort: MaterialSort | null =
    rawSort && VALID_SORTS.has(rawSort as MaterialSort) ? (rawSort as MaterialSort) : null;
  const defaultSort: MaterialSort = q.trim() ? "relevance" : "created_at";
  const effectiveSort: MaterialSort = explicitSort ?? defaultSort;
  const page = Math.max(1, Number(searchParams.get("page") ?? "1") || 1);

  const [queryInput, setQueryInput] = useState(q);
  const [reloadKey, setReloadKey] = useState(0);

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

  const instituteOptions = useMemo(
    () =>
      institutes.map((institute) => ({
        value: String(institute.id),
        label: `${instituteLabel(institute)}${
          institute.materials_count > 0 ? ` · ${institute.materials_count}` : ""
        }`,
        title: institute.name,
      })),
    [institutes],
  );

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

  // Синхронизация поля ввода при «назад/вперёд» в браузере и переходе из ИИ-виджета.
  useEffect(() => {
    setQueryInput(q);
  }, [q]);

  // Институты — один раз на монтирование (с счётчиками материалов из /tree).
  useEffect(() => {
    const controller = new AbortController();
    getTreeInstitutes(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setInstitutes(data);
      })
      .catch(() => {
        // Не блокируем каталог при сбое справочника институтов.
      });
    return () => controller.abort();
  }, []);

  // Предметы — каскадом от выбранного института (иначе список глобальный).
  const subjectIdRef = useRef(subjectId);
  subjectIdRef.current = subjectId;

  useEffect(() => {
    const controller = new AbortController();
    setSubjectsLoading(true);
    getSubjectsPage(
      // W4-01 (P2-21): компактная выборка + серверный поиск по q (вместо limit: 3000).
      {
        q: subjectSearch || undefined,
        limit: subjectSearch ? 50 : 100,
        institute_id: instituteId || undefined,
        include_id: subjectIdRef.current ? Number(subjectIdRef.current) || undefined : undefined,
        with_materials: true,
      },
      controller.signal,
    )
      .then(({ items: subjectItems, total: subjTotal }) => {
        if (controller.signal.aborted) return;
        setSubjects(subjectItems);
        setSubjectsTotal(subjTotal);
        const selected = subjectIdRef.current;
        if (selected) {
          const matched = subjectItems.find((subject) => String(subject.id) === selected);
          if (matched) setSubjectLabel(matched.canonical_name);
        }
      })
      .catch(() => {
        // Не блокируем каталог — сбой селекта предметов не мешает поиску.
      })
      .finally(() => {
        if (!controller.signal.aborted) setSubjectsLoading(false);
      });
    return () => controller.abort();
  }, [instituteId, subjectSearch]);

  // Каталог: фильтры и страница берутся из URL, старый список не сбрасывается.
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    getMaterials(
      {
        q,
        institute_id: instituteId || undefined,
        subject_id: subjectId || undefined,
        no_subject: noSubject || undefined,
        course: course || undefined,
        type: type || undefined,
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
        const message = toRussianErrorMessage(requestError, "material");
        setError(message);
        setItems([]);
        setTotal(0);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [q, instituteId, subjectId, noSubject, course, type, effectiveSort, page, reloadKey, toast]);

  const updateParams = useCallback(
    (patch: ParamPatch, resetPage = true) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [key, value] of Object.entries(patch)) {
            if (value === null || value === "") {
              next.delete(key);
            } else {
              next.set(key, String(value));
            }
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
    (nextInstituteId: string | number | null) => {
      setSubjectSearch("");
      setSubjectLabel("");
      updateParams({
        institute_id: nextInstituteId || null,
        subject_id: null,
        no_subject: null,
      });
    },
    [updateParams],
  );

  const submitSearch = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    // Бэкенд `GET /materials` ограничивает `q` 200 символами (иначе 422).
    updateParams({ q: queryInput.trim().slice(0, 200) || null });
  };

  const resetFilters = () => {
    setQueryInput("");
    setSubjectSearch("");
    setSubjectLabel("");
    setSearchParams(new URLSearchParams(), { replace: false });
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasCustomSort = explicitSort !== null && explicitSort !== defaultSort;
  const hasFilters = Boolean(
    q || instituteId || subjectId || noSubject || course || type || hasCustomSort,
  );
  // Сколько фильтров реально включено (для кнопки «Фильтры (N)» на мобилке).
  const activeFilterCount =
    [q, instituteId, subjectId, course, type].filter(Boolean).length +
    (noSubject ? 1 : 0) +
    (hasCustomSort ? 1 : 0);

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">03 / БИБЛИОТЕКА МАИ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Учебные материалы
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
              placeholder="Название, предмет или автор…"
              aria-label="Поиск по каталогу"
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
          <button type="submit" className="tech-btn-primary shrink-0">
            <Search size={15} />
            Найти
          </button>
        </form>

        <div className="mt-3 md:hidden">
          <button
            type="button"
            onClick={toggleFiltersOpen}
            aria-expanded={filtersOpen}
            className="tech-btn-ghost min-h-[44px] w-full justify-center text-xs"
          >
            <SlidersHorizontal size={14} />
            Фильтры ({activeFilterCount})
          </button>
        </div>

        <div className={`${filtersOpen ? "block" : "hidden"} md:block`}>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <DarkSelect
              value={instituteId}
              onValueChange={(next) => handleInstituteChange(next || null)}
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
                updateParams({ subject_id: next || null, no_subject: null });
              }}
              onSearch={setSubjectSearch}
              loading={subjectsLoading}
              totalCount={subjectsTotal}
              selectedLabel={subjectLabel}
              emptyLabel={`Все предметы${subjectsTotal !== null ? ` (${subjectsTotal})` : ""}`}
              placeholder="Поиск по названию…"
              ariaLabel="Фильтр предметов"
            />
          </div>

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Курс
            </span>
            <DarkSelect
              value={course}
              onValueChange={(next) => updateParams({ course: next || null })}
              options={COURSE_OPTIONS}
              emptyLabel="Любой курс"
              ariaLabel="Фильтр по курсу"
            />
          </div>

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Тип материала
            </span>
            <DarkSelect
              value={type}
              onValueChange={(next) => updateParams({ type: next || null })}
              options={MATERIAL_TYPE_OPTIONS}
              emptyLabel="Любой тип"
              ariaLabel="Фильтр по типу материала"
            />
          </div>

          <div className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Сортировка
            </span>
            <DarkSelect
              value={effectiveSort}
              onValueChange={(next) => updateParams({ sort: next || null })}
              options={SORT_OPTIONS}
              ariaLabel="Сортировка материалов"
            />
          </div>
        </div>

        {noSubject && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <span className="tech-badge border-cyan/40 bg-cyan/10 text-cyan">
              <span className="normal-case">Без предмета</span>
              <button
                type="button"
                onClick={() => updateParams({ no_subject: null })}
                aria-label="Сбросить фильтр «Без предмета»"
                className="text-cyan/70 transition-colors hover:text-ink"
              >
                <X size={11} />
              </button>
            </span>
          </div>
        )}

        {(profile?.institute || profile?.course) && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            {profile?.institute && (
              <button
                type="button"
                onClick={() => handleInstituteChange(profile.institute?.id ?? null)}
                className={`tech-badge min-h-[32px] transition-colors ${
                  instituteId === String(profile.institute.id)
                    ? "border-cyan/50 bg-cyan/10 text-cyan"
                    : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
                }`}
                title={profile.institute.name}
              >
                <GraduationCap size={11} />
                <span className="normal-case">
                  Мой институт ({profile.institute.short_name || `И${profile.institute.number}`})
                </span>
              </button>
            )}
            {profile?.course && (
              <button
                type="button"
                onClick={() => updateParams({ course: profile.course ?? null })}
                className={`tech-badge min-h-[32px] transition-colors ${
                  course === String(profile.course)
                    ? "border-cyan/50 bg-cyan/10 text-cyan"
                    : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
                }`}
              >
                <GraduationCap size={11} />
                <span className="normal-case">Мой курс ({profile.course} курс)</span>
              </button>
            )}
          </div>
        )}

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

        {loading && items.length === 0 && (
          <div className="mt-1">
            <MaterialListSkeleton count={6} />
          </div>
        )}

        {items.length > 0 && (
          <div
            aria-busy={loading}
            className={`grid grid-cols-1 gap-3 transition-opacity duration-150 ${
              loading ? "pointer-events-none opacity-60" : "opacity-100"
            }`}
          >
            {items.map((item) => (
              <MaterialCard key={item.id} item={item} />
            ))}
          </div>
        )}

        {!loading && !error && items.length === 0 && (
          <div className="tech-panel border-dashed p-10 text-center">
            <p className="text-sm font-semibold text-ink">Ничего не найдено</p>
            <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
              Попробуйте изменить запрос или сбросить фильтры — в базе есть реальные PDF
              и пособия кафедр МАИ.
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
                to={q ? `/ai?q=${encodeURIComponent(q.slice(0, 200))}` : "/ai"}
                className="tech-btn-ghost text-xs"
              >
                <Sparkles size={13} />
                Спросить ИИ-поиск
              </Link>
              <Link to="/upload" className="tech-btn-primary text-xs">
                <Plus size={13} />
                Загрузить конспект
              </Link>
            </div>
          </div>
        )}

        {totalPages > 1 && (
          <div className="mt-6 flex items-center justify-between gap-3 border-t border-line pt-4">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => updateParams({ page: page - 1 > 1 ? page - 1 : null }, false)}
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
              onClick={() => updateParams({ page: page + 1 }, false)}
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
