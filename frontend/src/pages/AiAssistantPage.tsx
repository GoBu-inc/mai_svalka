import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Eraser, Send, Sparkles, X } from "lucide-react";
import {
  askAi,
  getDirectoryTeachers,
  getInstitutes,
  getSubjectsPage,
  getTeacherCard,
  isAbortError,
  type AiQuery,
  type AiSearchResponse,
  type DirectoryTeacher,
  type Institute,
  type Subject,
} from "../api";
import SearchableSelect from "../components/SearchableSelect";
import { AiAnswerSkeleton } from "../components/Skeleton";
import {
  ContextBadges,
  KnowledgeArticleChips,
  RichText,
  SourceChips,
  TeacherChips,
} from "../components/AiAnswer";
import { MATERIAL_TYPE_OPTIONS, formatDateTime, instituteLabel } from "../lib/labels";
import { useToast } from "../components/ToastProvider";
import { useProfile } from "../context/ProfileContext";
import { usePageTitle } from "../lib/usePageTitle";

const HISTORY_KEY = "mai_ai_history_v2";
const HISTORY_LIMIT = 20;
const MAX_QUESTION_LENGTH = 500;

const START_EXAMPLES = [
  "Кто такой светлый джедай?",
  "Лабораторные работы по физике, часть 1",
  "Паттерны проектирования сложных систем",
  "Как лучше подготовиться к сдаче у Афонина?",
];

interface MissionContext {
  institute_id: string;
  subject_id: string;
  teacher_id: string;
  material_type: string;
}

const EMPTY_CONTEXT: MissionContext = {
  institute_id: "",
  subject_id: "",
  teacher_id: "",
  material_type: "",
};

function readContextFromParams(params: URLSearchParams): MissionContext {
  return {
    institute_id: params.get("institute_id") ?? "",
    subject_id: params.get("subject_id") ?? "",
    teacher_id: params.get("teacher_id") ?? "",
    material_type: params.get("material_type") ?? "",
  };
}

interface ChatMessage {
  id: string;
  question: string;
  context: MissionContext;
  teacherName: string | null;
  answer: AiSearchResponse;
  createdAt: string;
}

function readHistory(): ChatMessage[] {
  try {
    const raw = window.sessionStorage.getItem(HISTORY_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is ChatMessage =>
        Boolean(item) && typeof item === "object" && "answer" in (item as object),
    );
  } catch {
    return [];
  }
}

function newId(): string {
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export default function AiAssistantPage() {
  usePageTitle("ИИ-поиск");
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { hasProfile, profileLabel, openOnboarding } = useProfile();

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [subjectsTotal, setSubjectsTotal] = useState<number | null>(null);
  const [subjectsLoading, setSubjectsLoading] = useState(false);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [subjectLabel, setSubjectLabel] = useState<string>("");
  const subjectOptions = useMemo(
    () =>
      subjects.map((subject) => ({
        value: String(subject.id),
        label: subject.canonical_name,
        title: subject.canonical_name,
      })),
    [subjects],
  );
  // W4-01 (P1-30): синхронная инициализация контекста из URL (без гонки с teacher_id).
  const [context, setContext] = useState<MissionContext>(() => readContextFromParams(searchParams));
  const [teacherName, setTeacherName] = useState<string | null>(null);
  const [teacherLoading, setTeacherLoading] = useState(false);
  // P2-8: вместо `<select>` с 1626 `<option>` — лёгкий автокомплит по фамилии.
  const [teacherQuery, setTeacherQuery] = useState("");
  const [teacherOptions, setTeacherOptions] = useState<DirectoryTeacher[]>([]);
  const [teacherSearching, setTeacherSearching] = useState(false);
  const [teacherOpen, setTeacherOpen] = useState(false);
  const [teacherHighlight, setTeacherHighlight] = useState(0);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [history, setHistory] = useState<ChatMessage[]>(readHistory);

  const controllerRef = useRef<AbortController | null>(null);
  const autoSentKeyRef = useRef<string | null>(null);
  const teacherNameRef = useRef<string | null>(null);
  teacherNameRef.current = teacherName;
  const inputRef = useRef<HTMLInputElement | null>(null);

  // Институты — один раз на монтирование.
  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal)
      .then(setInstitutes)
      .catch(() => {
        // Не блокируем ИИ-поиск при недоступности справочника.
      });
    return () => controller.abort();
  }, []);

  // Предметы — компактная выборка + серверный поиск по вводу (без limit: 3000).
  useEffect(() => {
    const controller = new AbortController();
    setSubjectsLoading(true);
    getSubjectsPage(
      {
        q: subjectSearch || undefined,
        limit: subjectSearch ? 50 : 100,
        institute_id: context.institute_id || undefined,
        include_id: context.subject_id ? Number(context.subject_id) || undefined : undefined,
      },
      controller.signal,
    )
      .then(({ items, total }) => {
        setSubjects(items);
        setSubjectsTotal(total);
        if (context.subject_id) {
          const matched = items.find((item) => String(item.id) === context.subject_id);
          if (matched) setSubjectLabel(matched.canonical_name);
        }
      })
      .catch(() => {
        // Не блокируем страницу — ошибка справочника не ломает ИИ-поиск.
      })
      .finally(() => {
        if (!controller.signal.aborted) setSubjectsLoading(false);
      });
    return () => controller.abort();
  }, [context.institute_id, context.subject_id, subjectSearch]);

  // P2-8: автокомплит преподавателей. Debounce 280 мс, топ-15 совпадений,
  // запрос в лёгкий `/directory/teachers?q=…` (никаких платных вызовов LLM).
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

  // Контекст из URL: `/ai?teacher_id=26&q=…` (переход из карточки преподавателя).
  useEffect(() => {
    const urlCtx = readContextFromParams(searchParams);
    setContext((prev) => {
      const next: MissionContext = {
        institute_id: urlCtx.institute_id || prev.institute_id,
        subject_id: urlCtx.subject_id || prev.subject_id,
        teacher_id: urlCtx.teacher_id || prev.teacher_id,
        material_type: urlCtx.material_type || prev.material_type,
      };
      if (
        next.institute_id === prev.institute_id &&
        next.subject_id === prev.subject_id &&
        next.teacher_id === prev.teacher_id &&
        next.material_type === prev.material_type
      ) {
        return prev;
      }
      return next;
    });

    const teacherId = urlCtx.teacher_id;
    if (!teacherId) return;

    const controller = new AbortController();
    setTeacherLoading(true);
    getTeacherCard(teacherId, {}, controller.signal)
      .then((card) => {
        setTeacherName(card.full_name);
        setTeacherQuery(card.full_name);
      })
      .catch(() => {
        // Имя — только подпись чипса; запрос всё равно пойдёт с teacher_id.
      })
      .finally(() => {
        if (!controller.signal.aborted) setTeacherLoading(false);
      });
    return () => controller.abort();
  }, [searchParams]);

  // Старый список «200 самых алфавитных» больше не нужен: преподаватель ищется
  // автокомплитом через `/directory/teachers?q=…` — см. эффект выше.

  useEffect(() => {
    try {
      window.sessionStorage.setItem(HISTORY_KEY, JSON.stringify(history));
    } catch {
      // Приватный режим/переполнение — история просто не сохранится.
    }
  }, [history]);

  const buildQuery = useCallback(
    (text: string, ctx: MissionContext): AiQuery => ({
      q: text,
      institute_id: ctx.institute_id || undefined,
      subject_id: ctx.subject_id || undefined,
      teacher_id: ctx.teacher_id || undefined,
      material_type: ctx.material_type || undefined,
    }),
    [],
  );

  const send = useCallback(
    async (rawQuestion: string, ctx: MissionContext) => {
      const text = rawQuestion.trim();
      if (!text) {
        toast.info("Введите вопрос — например, «Кто такой светлый джедай?».");
        return;
      }

      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      setSending(true);

      try {
        const answer = await askAi(buildQuery(text, ctx), controller.signal);
        setHistory((prev) =>
          [
            ...prev,
            {
              id: newId(),
              question: text,
              context: ctx,
              teacherName: ctx.teacher_id ? teacherNameRef.current : null,
              answer,
              createdAt: new Date().toISOString(),
            },
          ].slice(-HISTORY_LIMIT),
        );
        setQuestion("");
        return true;
      } catch (requestError) {
        if (isAbortError(requestError)) return false;
        toast.error(requestError instanceof Error ? requestError.message : "ИИ не ответил");
        return false;
      } finally {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
          setSending(false);
        }
      }
    },
    [buildQuery, toast],
  );

  // Автозапуск, когда пришли с `?q=…`: передаём контекст прямо из URL и переживаем StrictMode double-mount.
  const searchParamsKey = searchParams.toString();
  useEffect(() => {
    const initialQuestion = searchParams.get("q");
    if (!initialQuestion) {
      autoSentKeyRef.current = null;
      return;
    }
    if (autoSentKeyRef.current === searchParamsKey) return;
    autoSentKeyRef.current = searchParamsKey;
    const urlContext = readContextFromParams(searchParams);
    setContext(urlContext);
    setQuestion(initialQuestion);
    let cancelled = false;
    void send(initialQuestion, urlContext).then((completed) => {
      if (cancelled && !completed) {
        autoSentKeyRef.current = null;
      }
    });
    return () => {
      cancelled = true;
      // При размонтировании (в т.ч. StrictMode) разрешаем повторный запуск.
      if (controllerRef.current) {
        autoSentKeyRef.current = null;
      }
    };
  }, [searchParams, searchParamsKey, send]);

  useEffect(() => () => controllerRef.current?.abort(), []);

  const clearHistory = () => {
    setHistory([]);
    try {
      window.sessionStorage.removeItem(HISTORY_KEY);
    } catch {
      // ignore
    }
  };

  const resetContext = (key: keyof MissionContext) => {
    setContext((prev) => ({ ...prev, [key]: "" }));
    if (key === "teacher_id") clearTeacherInput();
    const next = new URLSearchParams(searchParams);
    next.delete(key);
    next.delete("q");
    setSearchParams(next, { replace: true });
  };

  /** Полный сброс автокомплита преподавателя (кнопка «×» и «сбросить всё»). */
  function clearTeacherInput() {
    setTeacherName(null);
    setTeacherQuery("");
    setTeacherOptions([]);
    setTeacherOpen(false);
  }

  const pickTeacher = (teacher: DirectoryTeacher) => {
    setContext((prev) => ({ ...prev, teacher_id: String(teacher.id) }));
    setTeacherName(teacher.full_name);
    setTeacherQuery(teacher.full_name);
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

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void send(question, context);
  };

  return (
    <div className="mx-auto flex min-h-[calc(100vh-72px)] max-w-[1100px] flex-col px-5 pb-0 pt-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">04 / ИИ-АССИСТЕНТ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Спросить ИИ о МАИ
          </h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-ink-muted">
            Ответ строится по методичкам МАИ и досье преподавателей. Источники и найденные
            преподаватели — кликабельные.
          </p>
          {hasProfile && (
            <button
              type="button"
              onClick={openOnboarding}
              title="Изменить группу или институт"
              className="tech-badge mt-3 border-ai/40 bg-ai/10 text-ai transition-colors hover:border-ai/70"
            >
              <Sparkles size={11} />
              <span className="normal-case">Контекст: {profileLabel}</span>
            </button>
          )}

        </div>
        {history.length > 0 && (
          <button type="button" onClick={clearHistory} className="tech-btn-ghost text-xs">
            <Eraser size={13} />
            Очистить историю
          </button>
        )}
      </div>

      {/* Параметры миссии */}
      <section className="tech-panel mt-6 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="tech-kicker">Параметры миссии</p>
          {hasContext && (
            <button
              type="button"
              onClick={() => {
                setContext(EMPTY_CONTEXT);
                clearTeacherInput();
                setSearchParams(new URLSearchParams(), { replace: true });
              }}
              className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
            >
              сбросить всё
            </button>
          )}
        </div>

        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <select
              value={context.institute_id}
              onChange={(event) => {
                // Каскад: смена института сбрасывает зависимые фильтры.
                setContext((prev) => ({
                  ...prev,
                  institute_id: event.target.value,
                  subject_id: "",
                  teacher_id: "",
                }));
                clearTeacherInput();
              }}
              className="tech-input"
            >
              <option value="">Любой</option>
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
              value={context.subject_id}
              onChange={(next) => {
                // Каскад: предмет сужает список преподавателей.
                const matched = subjects.find((item) => String(item.id) === next);
                setSubjectLabel(matched?.canonical_name ?? "");
                setContext((prev) => ({
                  ...prev,
                  subject_id: next,
                  teacher_id: "",
                }));
                clearTeacherInput();
              }}
              onSearch={setSubjectSearch}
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
                  onClick={() => resetContext("teacher_id")}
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
              onChange={(event) => {
                setTeacherQuery(event.target.value);
                setTeacherName(null);
                setTeacherOpen(true);
                setTeacherHighlight(0);
                if (context.teacher_id) {
                  setContext((prev) => ({ ...prev, teacher_id: "" }));
                }
              }}
              onFocus={() => setTeacherOpen(true)}
              onBlur={() => window.setTimeout(() => setTeacherOpen(false), 150)}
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
                } else if (event.key === "Enter" && teacherOpen && teacherOptions[teacherHighlight]) {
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
                    role="option"
                    aria-selected={idx === teacherHighlight || String(teacher.id) === context.teacher_id}
                  >
                    <button
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onMouseEnter={() => setTeacherHighlight(idx)}
                      onClick={() => pickTeacher(teacher)}
                      className={`flex min-h-[40px] w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition-colors ${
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
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <label className="block">
            <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Тип материала
            </span>
            <select
              value={context.material_type}
              onChange={(event) =>
                setContext((prev) => ({ ...prev, material_type: event.target.value }))
              }
              className="tech-input"
            >
              <option value="">Любой</option>
              {MATERIAL_TYPE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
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
                  onClick={() => resetContext(chip.key)}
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

      {/* Лента диалога */}
      <div className="mt-6 flex-1 space-y-4 pb-28 sm:pb-24">
        {history.length === 0 && !sending && (
          <div className="tech-panel border-dashed p-6">
            <p className="tech-kicker">С чего начать</p>
            <p className="mt-2 text-sm leading-relaxed text-ink-muted">
              Выберите пример или задайте свой вопрос — история диалога живёт в этой сессии.
            </p>
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
              {START_EXAMPLES.map((example) => (
                <button
                  key={example}
                  type="button"
                  onClick={() => void send(example, context)}
                  className="flex items-start gap-2 border border-line bg-surface-2 px-3 py-2.5 text-left text-xs leading-relaxed text-ink-muted transition-colors hover:border-ai/50 hover:text-ink"
                >
                  <Sparkles size={13} className="mt-0.5 shrink-0 text-ai" />
                  {example}
                </button>
              ))}
            </div>
          </div>
        )}

        {history.map((message) => (
          <article key={message.id} className="space-y-3">
            <div className="flex justify-end">
              <div className="max-w-[85%] border border-mai/40 bg-mai/10 px-4 py-2.5">
                <p className="whitespace-pre-wrap text-sm text-ink">{message.question}</p>
                <p className="mt-1 font-mono text-[9px] uppercase tracking-[0.1em] text-ink-dim">
                  {message.teacherName ? `${message.teacherName} · ` : ""}
                  {formatDateTime(message.createdAt)}
                </p>
              </div>
            </div>

            <div className="tech-panel overflow-hidden">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-2 px-4 py-2.5">
                <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ai">
                  AI RESPONSE
                </span>
              </div>
              <div className="space-y-5 px-4 py-4">
                <ContextBadges
                  applied={message.answer.applied_context}
                  fallback={message.answer.context_fallback}
                  contextLabels={{
                    institute: (() => {
                      const inst = institutes.find(
                        (item) => String(item.id) === String(message.answer.applied_context?.institute_id ?? ""),
                      );
                      return inst ? instituteLabel(inst) : undefined;
                    })(),
                    subject:
                      subjects.find(
                        (item) => String(item.id) === String(message.answer.applied_context?.subject_id ?? ""),
                      )?.canonical_name ?? (subjectLabel || undefined),
                    teacher: message.teacherName ?? undefined,
                  }}
                />
                <RichText text={message.answer.answer} sourceItems={message.answer.source_items} />
                <SourceChips items={message.answer.source_items} titles={message.answer.sources} />
                <KnowledgeArticleChips articles={message.answer.knowledge_articles} />
                <TeacherChips teachers={message.answer.teachers} />
              </div>
            </div>
          </article>
        ))}

        {sending && <AiAnswerSkeleton status="Ищу по методичкам и досье МАИ…" />}
      </div>

      {/* Закреплённая строка ввода (компактная на мобильном <= 80px) */}
      <form
        onSubmit={handleSubmit}
        className="sticky bottom-0 z-20 -mx-5 mt-6 border-t border-line bg-canvas/95 px-4 py-2 backdrop-blur sm:-mx-8 sm:px-8 sm:py-3"
      >
        <div className="flex flex-row items-center gap-2">
          <input
            ref={inputRef}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            maxLength={MAX_QUESTION_LENGTH}
            className="tech-input min-h-[42px] flex-1"
            placeholder="Задайте вопрос…"
            aria-label="Вопрос к ИИ"
            autoComplete="off"
          />
          <button
            type="submit"
            disabled={sending}
            aria-label={sending ? "Отправка вопроса" : "Спросить ИИ"}
            className="tech-btn-primary min-h-[42px] shrink-0 px-3 sm:px-4"
          >
            <Send size={15} />
            <span className="hidden sm:inline">{sending ? "Думаю…" : "Спросить"}</span>
          </button>
        </div>
        <div className="mt-1 hidden items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim sm:flex">
          <span>Enter — отправить</span>
          {question.length > 400 && (
            <span className="text-signal-amber">
              {question.length}/{MAX_QUESTION_LENGTH}
            </span>
          )}
        </div>
        {question.length > 400 && (
          <p className="mt-0.5 text-right font-mono text-[10px] text-signal-amber sm:hidden">
            {question.length}/{MAX_QUESTION_LENGTH}
          </p>
        )}
      </form>
    </div>
  );
}
