import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Eraser, Send, Sparkles, X } from "lucide-react";
import {
  askAi,
  getDirectoryTeachers,
  getInstitutes,
  getSubjects,
  getTeacherCard,
  isAbortError,
  type AiQuery,
  type AiSearchResponse,
  type DirectoryTeacher,
  type Institute,
  type Subject,
} from "../api";
import { AiAnswerSkeleton } from "../components/Skeleton";
import {
  ContextBadges,
  KnowledgeArticleChips,
  ProviderBadge,
  RichText,
  SourceChips,
  TeacherChips,
} from "../components/AiAnswer";
import { MATERIAL_TYPE_OPTIONS, formatDateTime, instituteLabel } from "../lib/labels";
import { useToast } from "../components/ToastProvider";
import { useProfile } from "../context/ProfileContext";

const HISTORY_KEY = "mai_ai_history_v2";
const HISTORY_LIMIT = 20;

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
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { hasProfile, profileLabel, openOnboarding } = useProfile();

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  // M-5: полный список предметов (без обрезки на 500) + локальный фильтр.
  const [subjectFilter, setSubjectFilter] = useState("");
  const visibleSubjects = subjects.filter((subject) =>
    subject.canonical_name.toLowerCase().includes(subjectFilter.trim().toLowerCase()),
  );
  const [context, setContext] = useState<MissionContext>(EMPTY_CONTEXT);
  const [teacherName, setTeacherName] = useState<string | null>(null);
  // P2-8: вместо `<select>` с 1626 `<option>` — лёгкий автокомплит по фамилии.
  const [teacherQuery, setTeacherQuery] = useState("");
  const [teacherOptions, setTeacherOptions] = useState<DirectoryTeacher[]>([]);
  const [teacherSearching, setTeacherSearching] = useState(false);
  const [teacherOpen, setTeacherOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [history, setHistory] = useState<ChatMessage[]>(readHistory);

  const controllerRef = useRef<AbortController | null>(null);
  const autoSentRef = useRef(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  // Институты — один раз на монтирование.
  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal)
      .then(setInstitutes)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[ai] справочник институтов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // Предметы — каскадом от выбранного института.
  useEffect(() => {
    const controller = new AbortController();
    getSubjects(
      { limit: 3000, institute_id: context.institute_id || undefined },
      controller.signal,
    )
      .then(setSubjects)
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[ai] справочник предметов недоступен", requestError);
        }
      });
    return () => controller.abort();
  }, [context.institute_id]);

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
        .then((data) => setTeacherOptions(data.items.slice(0, 15)))
        .catch((requestError) => {
          if (!isAbortError(requestError)) {
            console.warn("[ai] поиск преподавателя недоступен", requestError);
          }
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
    const teacherId = searchParams.get("teacher_id");
    if (!teacherId) return;
    setContext((prev) => ({ ...prev, teacher_id: teacherId }));

    const controller = new AbortController();
    getTeacherCard(teacherId, {}, controller.signal)
      .then((card) => {
        setTeacherName(card.full_name);
        // Подпись автокомплита = выбранный преподаватель (из URL).
        setTeacherQuery(card.full_name);
      })
      .catch(() => {
        // Имя — только подпись чипса; запрос всё равно пойдёт с teacher_id.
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
              teacherName: ctx.teacher_id ? teacherName : null,
              answer,
              createdAt: new Date().toISOString(),
            },
          ].slice(-HISTORY_LIMIT),
        );
        setQuestion("");
      } catch (requestError) {
        if (isAbortError(requestError)) return;
        toast.error(requestError instanceof Error ? requestError.message : "ИИ не ответил");
      } finally {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
          setSending(false);
        }
      }
    },
    [buildQuery, teacherName, toast],
  );

  // Автозапуск, когда пришли с `?q=…` (кнопки «Быстрые вопросы» в карточке).
  useEffect(() => {
    const initialQuestion = searchParams.get("q");
    if (!initialQuestion || autoSentRef.current) return;
    autoSentRef.current = true;
    setQuestion(initialQuestion);
    void send(initialQuestion, context);
  }, [searchParams, context, send]);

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
            `Предмет #${context.subject_id}`,
        }
      : null,
    context.teacher_id
      ? {
          key: "teacher_id" as const,
          label: `Преподаватель: ${
            teacherName || teacherQuery.trim() || `#${context.teacher_id}`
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
              value={context.subject_id}
              onChange={(event) => {
                // Каскад: предмет сужает список преподавателей.
                setContext((prev) => ({
                  ...prev,
                  subject_id: event.target.value,
                  teacher_id: "",
                }));
                clearTeacherInput();
              }}
              className="tech-input"
            >
              <option value="">
                Любой{subjects.length > 0 ? ` (${visibleSubjects.length} из ${subjects.length})` : ""}
              </option>
              {visibleSubjects.map((subject) => (
                <option key={subject.id} value={subject.id}>
                  {subject.canonical_name}
                </option>
              ))}
            </select>
          </label>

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
              onChange={(event) => {
                setTeacherQuery(event.target.value);
                setTeacherName(null);
                setTeacherOpen(true);
                if (context.teacher_id) {
                  setContext((prev) => ({ ...prev, teacher_id: "" }));
                }
              }}
              onFocus={() => setTeacherOpen(true)}
              onBlur={() => window.setTimeout(() => setTeacherOpen(false), 150)}
              className="tech-input"
              placeholder="Фамилия или ФИО…"
              aria-label="Поиск преподавателя по фамилии"
              autoComplete="off"
            />
            {teacherOpen && teacherQuery.trim().length >= 2 && (
              <ul className="absolute z-30 mt-1 max-h-64 w-full overflow-auto border border-line bg-canvas shadow-lg">
                {teacherSearching && teacherOptions.length === 0 && (
                  <li className="px-3 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                    Ищу…
                  </li>
                )}
                {!teacherSearching && teacherOptions.length === 0 && (
                  <li className="px-3 py-2 text-xs text-ink-dim">Никого не нашли</li>
                )}
                {teacherOptions.map((teacher) => (
                  <li key={teacher.id}>
                    <button
                      type="button"
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => pickTeacher(teacher)}
                      className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs text-ink-muted transition-colors hover:bg-surface-2 hover:text-ink"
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
      <div className="mt-6 flex-1 space-y-4">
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
                <ProviderBadge provider={message.answer.llm_provider} />
              </div>
              <div className="space-y-5 px-4 py-4">
                <ContextBadges
                  applied={message.answer.applied_context}
                  fallback={message.answer.context_fallback}
                />
                <RichText text={message.answer.answer} />
                <SourceChips items={message.answer.source_items} titles={message.answer.sources} />
                <KnowledgeArticleChips articles={message.answer.knowledge_articles} />
                <TeacherChips teachers={message.answer.teachers} />
              </div>
            </div>
          </article>
        ))}

        {sending && <AiAnswerSkeleton status="Ищу по методичкам и досье МАИ…" />}
      </div>

      {/* Закреплённая строка ввода */}
      <form
        onSubmit={handleSubmit}
        className="sticky bottom-0 z-20 -mx-5 mt-6 border-t border-line bg-canvas/95 px-5 py-3 backdrop-blur sm:-mx-8 sm:px-8"
      >
        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            ref={inputRef}
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            className="tech-input flex-1"
            placeholder="Кто такой светлый джедай?"
            aria-label="Вопрос к ИИ"
            autoComplete="off"
          />
          <button type="submit" disabled={sending} className="tech-btn-primary shrink-0">
            <Send size={15} />
            {sending ? "Думаю…" : "Спросить"}
          </button>
        </div>
        <p className="mt-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          Enter — отправить
        </p>
      </form>
    </div>
  );
}
