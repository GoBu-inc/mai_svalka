import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AlertTriangle, ChevronLeft, ChevronRight, FilterX, GraduationCap, Search, X } from "lucide-react";
import {
  getInstitutes,
  getMaterials,
  getSubjects,
  isAbortError,
  type Institute,
  type MaterialListItem,
  type Subject,
} from "../api";
import { MATERIAL_TYPE_OPTIONS, instituteLabel } from "../lib/labels";
import MaterialCard from "../components/MaterialCard";
import { MaterialListSkeleton } from "../components/Skeleton";
import { useToast } from "../components/ToastProvider";
import { useProfile } from "../context/ProfileContext";

const PAGE_SIZE = 12;

type ParamPatch = Record<string, string | number | null>;

export default function LibraryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { profile } = useProfile();

  const [items, setItems] = useState<MaterialListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);

  const q = searchParams.get("q") ?? "";
  const instituteId = searchParams.get("institute_id") ?? "";
  const subjectId = searchParams.get("subject_id") ?? "";
  const type = searchParams.get("type") ?? "";
  // P1-3: карточка «Без предмета (N)» в дереве ведёт сюда с `no_subject=true`.
  const noSubject = searchParams.get("no_subject") === "true";
  const page = Math.max(1, Number(searchParams.get("page") ?? "1") || 1);

  const [queryInput, setQueryInput] = useState(q);
  const [subjectFilter, setSubjectFilter] = useState("");
  const [reloadKey, setReloadKey] = useState(0);

  // M-5: полный список предметов (без обрезки на 500) + локальный фильтр.
  const visibleSubjects = subjects.filter((subject) =>
    subject.canonical_name.toLowerCase().includes(subjectFilter.trim().toLowerCase()),
  );

  // Синхронизация поля ввода при «назад/вперёд» в браузере и переходе из ИИ-виджета.
  useEffect(() => {
    setQueryInput(q);
  }, [q]);

  // Институты — один раз на монтирование.
  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal)
      .then(setInstitutes)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[library] справочник институтов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // Предметы — каскадом от выбранного института (иначе список глобальный).
  const subjectIdRef = useRef(subjectId);
  subjectIdRef.current = subjectId;

  useEffect(() => {
    const controller = new AbortController();
    getSubjects(
      { limit: 3000, institute_id: instituteId || undefined },
      controller.signal,
    )
      .then((subjectList) => {
        setSubjects(subjectList);
        // Если выбранный предмет не входит в новый институт — сбрасываем фильтр.
        const selected = subjectIdRef.current;
        if (selected && !subjectList.some((subject) => String(subject.id) === selected)) {
          setSearchParams(
            (prev) => {
              const next = new URLSearchParams(prev);
              next.delete("subject_id");
              next.delete("page");
              return next;
            },
            { replace: true },
          );
        }
      })
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[library] справочник предметов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, [instituteId, setSearchParams]);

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
        type: type || undefined,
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
  }, [q, instituteId, subjectId, noSubject, type, page, reloadKey, toast]);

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

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const hasFilters = Boolean(q || instituteId || subjectId || noSubject || type);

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
              className="tech-input pl-9"
              placeholder="Название, автор или дисциплина…"
              aria-label="Поиск по каталогу"
            />
          </div>
          <button type="submit" className="tech-btn-primary shrink-0">
            <Search size={15} />
            Найти
          </button>
        </form>

        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <select
              value={instituteId}
              onChange={(event) => updateParams({ institute_id: event.target.value || null })}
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

          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Предмет
            </span>
            <input
              value={subjectFilter}
              onChange={(event) => setSubjectFilter(event.target.value)}
              className="tech-input mb-1 py-1 text-xs"
              placeholder="Фильтр предметов…"
              aria-label="Фильтр предметов"
            />
            <select
              value={subjectId}
              onChange={(event) =>
                updateParams({ subject_id: event.target.value || null, no_subject: null })
              }
              className="tech-input"
            >
              <option value="">
                Все предметы{subjects.length > 0 ? ` (${visibleSubjects.length} из ${subjects.length})` : ""}
              </option>
              {visibleSubjects.map((subject) => (
                <option key={subject.id} value={subject.id}>
                  {subject.canonical_name}
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Тип материала
            </span>
            <select
              value={type}
              onChange={(event) => updateParams({ type: event.target.value || null })}
              className="tech-input"
            >
              <option value="">Любой тип</option>
              {MATERIAL_TYPE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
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

        {profile?.institute && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() =>
                updateParams({
                  institute_id: profile.institute?.id ?? null,
                  subject_id: null,
                  no_subject: null,
                })
              }
              className={`tech-badge transition-colors ${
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
            className={`grid gap-3 transition-opacity duration-150 ${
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
            {hasFilters && (
              <button type="button" onClick={resetFilters} className="tech-btn-ghost mt-4 text-xs">
                <FilterX size={13} />
                Сбросить фильтры
              </button>
            )}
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
