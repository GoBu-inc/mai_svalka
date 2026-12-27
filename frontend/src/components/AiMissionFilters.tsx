import { useEffect, useMemo, useRef, useState } from "react";
import { X } from "lucide-react";
import {
  getDirectoryTeachers,
  type DirectoryTeacher,
  type Institute,
  type Subject,
} from "../api";
import SearchableSelect from "./SearchableSelect";
import { MATERIAL_TYPE_OPTIONS, instituteLabel } from "../lib/labels";
import { DarkSelect } from "@/components/ui/select";

export interface MissionContext {
  institute_id: string;
  subject_id: string;
  teacher_id: string;
  material_type: string;
}

export const EMPTY_CONTEXT: MissionContext = {
  institute_id: "",
  subject_id: "",
  teacher_id: "",
  material_type: "",
};

export function readContextFromParams(params: URLSearchParams): MissionContext {
  return {
    institute_id: params.get("institute_id") ?? "",
    subject_id: params.get("subject_id") ?? "",
    teacher_id: params.get("teacher_id") ?? "",
    material_type: params.get("material_type") ?? "",
  };
}

interface AiMissionFiltersProps {
  context: MissionContext;
  institutes: Institute[];
  subjects: Subject[];
  subjectsTotal: number | null;
  subjectsLoading: boolean;
  subjectLabel: string;
  teacherName: string | null;
  teacherQuery: string;
  teacherLoading: boolean;
  onChangeContext: (updater: (prev: MissionContext) => MissionContext) => void;
  onSubjectSearch: (term: string) => void;
  onSubjectLabelChange: (label: string) => void;
  onTeacherQueryChange: (value: string) => void;
  onTeacherNameChange: (name: string | null) => void;
  onResetContextKey: (key: keyof MissionContext) => void;
  onResetAll: () => void;
  onClearTeacherInput: () => void;
}

/** Секция «Параметры миссии» страницы ИИ-ассистента (вынесена из AiAssistantPage.tsx). */
export default function AiMissionFilters({
  context,
  institutes,
  subjects,
  subjectsTotal,
  subjectsLoading,
  subjectLabel,
  teacherName,
  teacherQuery,
  teacherLoading,
  onChangeContext,
  onSubjectSearch,
  onSubjectLabelChange,
  onTeacherQueryChange,
  onTeacherNameChange,
  onResetContextKey,
  onResetAll,
  onClearTeacherInput,
}: AiMissionFiltersProps) {
  const [teacherOptions, setTeacherOptions] = useState<DirectoryTeacher[]>([]);
  const [teacherSearching, setTeacherSearching] = useState(false);
  const [teacherOpen, setTeacherOpen] = useState(false);
  const [teacherHighlight, setTeacherHighlight] = useState(0);
  const blurTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (blurTimerRef.current !== null) {
        window.clearTimeout(blurTimerRef.current);
      }
    };
  }, []);

  const instituteOptions = useMemo(
    () =>
      institutes.map((institute) => ({
        value: String(institute.id),
        label: instituteLabel(institute),
        title: institute.name,
      })),
    [institutes],
  );

  const subjectOptions = useMemo(
    () =>
      subjects.map((subject) => ({
        value: String(subject.id),
        label: subject.canonical_name,
        title: subject.canonical_name,
      })),
    [subjects],
  );

  // Автокомплит преподавателей: debounce 280 мс, топ-15 совпадений.
  useEffect(() => {
    const term = teacherQuery.trim();
    if (term.length < 2) {
      setTeacherOptions([]);
      setTeacherSearching(false);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setTeacherSearching(true);
      getDirectoryTeachers(
        {
          q: term,
          limit: 15,
          institute_id: context.institute_id || undefined,
          subject_id: context.subject_id || undefined,
        },
        controller.signal,
      )
        .then((data) => {
          setTeacherOptions(data.items.slice(0, 15));
          setTeacherHighlight(0);
        })
        .catch(() => {
          setTeacherOptions([]);
        })
        .finally(() => {
          if (!controller.signal.aborted) setTeacherSearching(false);
        });
    }, 280);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [teacherQuery, context.institute_id, context.subject_id]);

  const pickTeacher = (teacher: DirectoryTeacher) => {
    onChangeContext((prev) => ({ ...prev, teacher_id: String(teacher.id) }));
    onTeacherNameChange(teacher.full_name);
    onTeacherQueryChange(teacher.full_name);
    setTeacherOptions([]);
    setTeacherOpen(false);
  };

  const resetTeacher = () => {
    onResetContextKey("teacher_id");
    setTeacherOptions([]);
    setTeacherOpen(false);
  };

  const hasContext = Object.values(context).some((value) => value !== "");

  const contextChips = [
    context.institute_id
      ? {
          key: "institute_id" as const,
          label: `Институт №${
            institutes.find((item) => String(item.id) === context.institute_id)?.number ??
            context.institute_id
          }`,
        }
      : null,
    context.subject_id
      ? {
          key: "subject_id" as const,
          label:
            subjects.find((item) => String(item.id) === context.subject_id)?.canonical_name ??
            (subjectLabel || `Предмет #${context.subject_id}`),
        }
      : null,
    context.teacher_id
      ? {
          key: "teacher_id" as const,
          label: `Преподаватель: ${
            teacherName || teacherQuery.trim() || (teacherLoading ? "Загрузка…" : "Выбран")
          }`,
        }
      : null,
    context.material_type
      ? {
          key: "material_type" as const,
          label:
            MATERIAL_TYPE_OPTIONS.find((option) => option.value === context.material_type)?.label ??
            context.material_type,
        }
      : null,
  ].filter((chip): chip is { key: keyof MissionContext; label: string } => chip !== null);

  return (
    <section className="tech-panel mt-6 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="tech-kicker">Параметры миссии</p>
        {hasContext && (
          <button
            type="button"
            onClick={() => {
              onResetAll();
              setTeacherOptions([]);
              setTeacherOpen(false);
            }}
            className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
          >
            сбросить всё
          </button>
        )}
      </div>

      <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <div className="block">
          <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Институт
          </span>
          <DarkSelect
            value={context.institute_id}
            onValueChange={(next) => {
              onChangeContext((prev) => ({
                ...prev,
                institute_id: next,
                subject_id: "",
                teacher_id: "",
              }));
              onClearTeacherInput();
              setTeacherOptions([]);
              setTeacherOpen(false);
            }}
            options={instituteOptions}
            emptyLabel="Любой"
            ariaLabel="Фильтр по институту"
          />
        </div>

        <div className="block">
          <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Предмет
          </span>
          <SearchableSelect
            options={subjectOptions}
            value={context.subject_id}
            onChange={(next) => {
              const matched = subjects.find((item) => String(item.id) === next);
              onSubjectLabelChange(matched?.canonical_name ?? "");
              onChangeContext((prev) => ({
                ...prev,
                subject_id: next,
                teacher_id: "",
              }));
              onClearTeacherInput();
              setTeacherOptions([]);
              setTeacherOpen(false);
            }}
            onSearch={onSubjectSearch}
            loading={subjectsLoading}
            totalCount={subjectsTotal}
            selectedLabel={subjectLabel}
            emptyLabel={`Любой${subjectsTotal !== null ? ` (${subjectsTotal})` : ""}`}
            placeholder="Поиск по названию…"
            ariaLabel="Фильтр предметов"
          />
        </div>

        <div className="relative">
          <div className="mb-1 flex items-center justify-between gap-2">
            <span className="block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Преподаватель
            </span>
            {context.teacher_id && (
              <button
                type="button"
                onClick={resetTeacher}
                className="font-mono text-[10px] uppercase tracking-[0.08em] text-cyan transition-colors hover:text-ink"
              >
                сбросить
              </button>
            )}
          </div>
          <input
            value={teacherQuery}
            role="combobox"
            aria-expanded={teacherOpen && teacherQuery.trim().length >= 2}
            aria-controls="ai-teacher-listbox"
            aria-autocomplete="list"
            aria-activedescendant={
              teacherOpen && teacherQuery.trim().length >= 2 && teacherOptions[teacherHighlight]
                ? `ai-teacher-opt-${teacherOptions[teacherHighlight].id}`
                : undefined
            }
            onChange={(event) => {
              onTeacherQueryChange(event.target.value);
              onTeacherNameChange(null);
              setTeacherOpen(true);
              setTeacherHighlight(0);
              if (context.teacher_id) {
                onChangeContext((prev) => ({ ...prev, teacher_id: "" }));
              }
            }}
            onFocus={() => {
              if (blurTimerRef.current !== null) {
                window.clearTimeout(blurTimerRef.current);
                blurTimerRef.current = null;
              }
              setTeacherOpen(true);
            }}
            onBlur={() => {
              if (blurTimerRef.current !== null) {
                window.clearTimeout(blurTimerRef.current);
              }
              blurTimerRef.current = window.setTimeout(() => {
                blurTimerRef.current = null;
                setTeacherOpen(false);
              }, 150);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setTeacherOpen(true);
                setTeacherHighlight((prev) =>
                  Math.min(prev + 1, Math.max(teacherOptions.length - 1, 0)),
                );
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                setTeacherHighlight((prev) => Math.max(prev - 1, 0));
              } else if (
                event.key === "Enter" &&
                teacherOpen &&
                teacherOptions[teacherHighlight]
              ) {
                event.preventDefault();
                pickTeacher(teacherOptions[teacherHighlight]);
              } else if (event.key === "Escape") {
                setTeacherOpen(false);
              }
            }}
            className="tech-input"
            placeholder="Фамилия или ФИО…"
            aria-label="Поиск преподавателя по фамилии"
            autoComplete="off"
          />
          {teacherOpen && teacherQuery.trim().length >= 2 && (
            <ul
              id="ai-teacher-listbox"
              role="listbox"
              className="absolute z-30 mt-1 max-h-64 w-full overflow-auto border border-line bg-canvas shadow-lg"
            >
              {teacherSearching && teacherOptions.length === 0 && (
                <li className="px-3 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                  Ищу…
                </li>
              )}
              {!teacherSearching && teacherOptions.length === 0 && (
                <li className="px-3 py-2 text-xs text-ink-dim">Никого не нашли</li>
              )}
              {teacherOptions.map((teacher, idx) => (
                <li
                  key={teacher.id}
                  id={`ai-teacher-opt-${teacher.id}`}
                  role="option"
                  aria-selected={
                    idx === teacherHighlight || String(teacher.id) === context.teacher_id
                  }
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => setTeacherHighlight(idx)}
                  onClick={() => pickTeacher(teacher)}
                  className={`flex min-h-[40px] w-full cursor-pointer items-center justify-between gap-2 px-3 py-2 text-left text-xs transition-colors ${
                    idx === teacherHighlight
                      ? "bg-surface-2 text-ink"
                      : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                  }`}
                >
                  <span className="truncate normal-case">{teacher.full_name}</span>
                  {teacher.department_code && (
                    <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                      каф. {teacher.department_code}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="block">
          <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Тип материала
          </span>
          <DarkSelect
            value={context.material_type}
            onValueChange={(next) =>
              onChangeContext((prev) => ({ ...prev, material_type: next }))
            }
            options={MATERIAL_TYPE_OPTIONS}
            emptyLabel="Любой"
            ariaLabel="Фильтр по типу материала"
          />
        </div>
      </div>

      {contextChips.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          {contextChips.map((chip) => (
            <span
              key={chip.key}
              className="tech-badge max-w-full border-ai/40 bg-ai/10 text-ai"
              title={chip.label}
            >
              <span className="max-w-[20rem] truncate normal-case">{chip.label}</span>
              <button
                type="button"
                onClick={() =>
                  chip.key === "teacher_id" ? resetTeacher() : onResetContextKey(chip.key)
                }
                aria-label={`Сбросить: ${chip.label}`}
                className="text-ai/70 transition-colors hover:text-ink"
              >
                <X size={11} />
              </button>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}
