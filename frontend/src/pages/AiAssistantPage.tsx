import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Eraser, Send, Sparkles, Square } from "lucide-react";
import {
  askAiStream,
  getInstitutes,
  getSubjectsPage,
  getTeacherCard,
  isAbortError,
  type AiQuery,
  type AiSearchResponse,
  type Institute,
  type Subject,
} from "../api";
import AiMissionFilters, {
  EMPTY_CONTEXT,
  readContextFromParams,
  type MissionContext,
} from "../components/AiMissionFilters";
import {
  AiHistoryTurn,
  AiStreamingTurnCard,
  type ChatMessage,
  type StreamingTurn,
} from "../components/AiChatTurn";
import { instituteLabel } from "../lib/labels";
import { useToast } from "../components/ToastProvider";
import { useProfile } from "../context/ProfileContext";
import { usePageTitle } from "../lib/usePageTitle";

const HISTORY_KEY = "mai_ai_history_v2";
const HISTORY_LIMIT = 20;
const MAX_QUESTION_LENGTH = 500;
const SCROLL_STICK_THRESHOLD_PX = 140;

const START_EXAMPLES = [
  "Кто такой светлый джедай?",
  "Лабораторные работы по физике, часть 1",
  "Паттерны проектирования сложных систем",
  "Как лучше подготовиться к сдаче у Афонина?",
];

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

function buildPartialResponse(turn: StreamingTurn): AiSearchResponse {
  return {
    answer: turn.text,
    llm_provider: null,
    sources: turn.meta?.sources ?? [],
    source_items: turn.meta?.source_items ?? [],
    teachers: turn.meta?.teachers ?? [],
    knowledge_articles: turn.meta?.knowledge_articles ?? [],
    applied_context: turn.meta?.applied_context ?? {},
    requested_context: turn.meta?.requested_context ?? {},
    context_fallback: turn.meta?.context_fallback ?? "none",
  };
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
  const [context, setContext] = useState<MissionContext>(() => readContextFromParams(searchParams));
  const [teacherName, setTeacherName] = useState<string | null>(null);
  const [teacherQuery, setTeacherQuery] = useState("");
  const [teacherLoading, setTeacherLoading] = useState(false);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [history, setHistory] = useState<ChatMessage[]>(readHistory);
  const [activeTurn, setActiveTurn] = useState<StreamingTurn | null>(null);

  const controllerRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);
  const activeTurnRef = useRef<StreamingTurn | null>(null);
  const autoSentKeyRef = useRef<string | null>(null);
  const teacherNameRef = useRef<string | null>(null);
  teacherNameRef.current = teacherName;
  const inputRef = useRef<HTMLInputElement | null>(null);
  const bottomAnchorRef = useRef<HTMLDivElement | null>(null);
  const isNearBottomRef = useRef(true);

  const syncActiveTurn = useCallback((next: StreamingTurn | null) => {
    activeTurnRef.current = next;
    setActiveTurn(next);
  }, []);

  // Отслеживаем, находится ли пользователь у нижней границы ленты (чтобы не дёргать скролл).
  useEffect(() => {
    const updateStickiness = () => {
      const distance =
        document.documentElement.scrollHeight - (window.scrollY + window.innerHeight);
      isNearBottomRef.current = distance <= SCROLL_STICK_THRESHOLD_PX;
    };
    updateStickiness();
    window.addEventListener("scroll", updateStickiness, { passive: true });
    return () => window.removeEventListener("scroll", updateStickiness);
  }, []);

  useEffect(() => {
    if (!activeTurn || !isNearBottomRef.current) return;
    bottomAnchorRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
  }, [activeTurn]);

  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal)
      .then(setInstitutes)
      .catch(() => {
        // Не блокируем ИИ-поиск при недоступности справочника.
      });
    return () => controller.abort();
  }, []);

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
        // Ошибка справочника не ломает ИИ-поиск.
      })
      .finally(() => {
        if (!controller.signal.aborted) setSubjectsLoading(false);
      });
    return () => controller.abort();
  }, [context.institute_id, context.subject_id, subjectSearch]);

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

  useEffect(() => {
    try {
      window.sessionStorage.setItem(HISTORY_KEY, JSON.stringify(history));
    } catch {
      // Приватный режим/переполнение — история просто не сохранится.
    }
  }, [history]);

  const appendHistory = useCallback((entry: ChatMessage) => {
    setHistory((prev) => [...prev, entry].slice(-HISTORY_LIMIT));
  }, []);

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

  const stopStreaming = useCallback(() => {
    if (!controllerRef.current) return;
    const snapshot = activeTurnRef.current;
    controllerRef.current.abort();
    controllerRef.current = null;
    requestSeqRef.current += 1;
    setSending(false);
    syncActiveTurn(null);
    if (snapshot && snapshot.text.trim().length > 0) {
      appendHistory({
        id: snapshot.id,
        question: snapshot.question,
        context: snapshot.context,
        teacherName: snapshot.teacherName,
        answer: buildPartialResponse(snapshot),
        createdAt: snapshot.createdAt,
        stopped: true,
      });
    }
  }, [appendHistory, syncActiveTurn]);

  const send = useCallback(
    async (rawQuestion: string, ctx: MissionContext): Promise<boolean> => {
      const text = rawQuestion.trim();
      if (!text) {
        toast.info("Введите вопрос — например, «Кто такой светлый джедай?».");
        return false;
      }

      if (controllerRef.current) {
        controllerRef.current.abort();
      }
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = requestSeqRef.current + 1;
      requestSeqRef.current = seq;

      const turn: StreamingTurn = {
        id: newId(),
        question: text,
        context: ctx,
        teacherName: ctx.teacher_id ? teacherNameRef.current : null,
        createdAt: new Date().toISOString(),
        meta: null,
        text: "",
      };
      isNearBottomRef.current = true;
      setSending(true);
      syncActiveTurn(turn);
      setQuestion("");

      let completed = false;
      let streamError: Error | null = null;
      const isCurrent = () => requestSeqRef.current === seq && controllerRef.current === controller;

      try {
        await askAiStream(
          buildQuery(text, ctx),
          {
            onMeta: (meta) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current;
              if (!prev || prev.id !== turn.id) return;
              syncActiveTurn({ ...prev, meta });
            },
            onDelta: ({ text: chunk }) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current;
              if (!prev || prev.id !== turn.id) return;
              syncActiveTurn({ ...prev, text: prev.text + chunk });
            },
            onDone: (done) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current ?? turn;
              const finalAnswer: AiSearchResponse = {
                answer: done.answer,
                llm_provider: done.llm_provider,
                sources: prev.meta?.sources ?? [],
                source_items: prev.meta?.source_items ?? [],
                teachers: prev.meta?.teachers ?? [],
                knowledge_articles: prev.meta?.knowledge_articles ?? [],
                applied_context: prev.meta?.applied_context ?? {},
                requested_context: prev.meta?.requested_context ?? {},
                context_fallback: prev.meta?.context_fallback ?? "none",
                citations_valid: done.citations_valid,
                citations_stripped: done.citations_stripped,
              };
              completed = true;
              syncActiveTurn(null);
              appendHistory({
                id: prev.id,
                question: prev.question,
                context: prev.context,
                teacherName: prev.teacherName,
                answer: finalAnswer,
                createdAt: prev.createdAt,
              });
            },
            onError: (err) => {
              if (!isCurrent()) return;
              streamError = err;
              const prev = activeTurnRef.current;
              if (prev && prev.text.trim().length > 0) {
                appendHistory({
                  id: prev.id,
                  question: prev.question,
                  context: prev.context,
                  teacherName: prev.teacherName,
                  answer: buildPartialResponse(prev),
                  createdAt: prev.createdAt,
                  incompleteError: err.message,
                });
              }
              syncActiveTurn(null);
              toast.error(err.message);
            },
          },
          controller.signal,
        );
        return completed && !streamError;
      } catch (requestError) {
        if (isAbortError(requestError)) return false;
        if (isCurrent()) {
          syncActiveTurn(null);
          // Восстанавливаем текст вопроса при ошибке до старта стрима (429/422/5xx).
          setQuestion((prev) => (prev.trim() ? prev : text));
          toast.error(requestError instanceof Error ? requestError.message : "ИИ не ответил");
        }
        return false;
      } finally {
        if (isCurrent()) {
          controllerRef.current = null;
          setSending(false);
          if (activeTurnRef.current?.id === turn.id && !streamError && !completed) {
            syncActiveTurn(null);
          }
        }
      }
    },
    [appendHistory, buildQuery, syncActiveTurn, toast],
  );

  // Автозапуск, когда пришли с `?q=…` (устойчив к StrictMode double-mount).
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
    let cancelled = false;
    void send(initialQuestion, urlContext).then((completed) => {
      if (cancelled && !completed) {
        autoSentKeyRef.current = null;
      }
    });
    return () => {
      cancelled = true;
      if (controllerRef.current) {
        autoSentKeyRef.current = null;
      }
    };
  }, [searchParams, searchParamsKey, send]);

  useEffect(
    () => () => {
      if (controllerRef.current) {
        controllerRef.current.abort();
        controllerRef.current = null;
      }
    },
    [],
  );

  const clearHistory = () => {
    setHistory([]);
    try {
      window.sessionStorage.removeItem(HISTORY_KEY);
    } catch {
      // ignore
    }
  };

  const clearTeacherInput = useCallback(() => {
    setTeacherName(null);
    setTeacherQuery("");
  }, []);

  const resetContext = useCallback(
    (key: keyof MissionContext) => {
      setContext((prev) => ({ ...prev, [key]: "" }));
      if (key === "teacher_id") clearTeacherInput();
      const next = new URLSearchParams(searchParams);
      next.delete(key);
      next.delete("q");
      setSearchParams(next, { replace: true });
    },
    [clearTeacherInput, searchParams, setSearchParams],
  );

  const resolveContextLabels = (
    applied: AiSearchResponse["applied_context"],
    msgTeacher: string | null,
  ) => ({
    institute: (() => {
      const inst = institutes.find(
        (item) => String(item.id) === String(applied?.institute_id ?? ""),
      );
      return inst ? instituteLabel(inst) : undefined;
    })(),
    subject:
      subjects.find((item) => String(item.id) === String(applied?.subject_id ?? ""))
        ?.canonical_name ?? (subjectLabel || undefined),
    teacher: msgTeacher ?? undefined,
  });

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (sending) {
      stopStreaming();
      return;
    }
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

      <AiMissionFilters
        context={context}
        institutes={institutes}
        subjects={subjects}
        subjectsTotal={subjectsTotal}
        subjectsLoading={subjectsLoading}
        subjectLabel={subjectLabel}
        teacherName={teacherName}
        teacherQuery={teacherQuery}
        teacherLoading={teacherLoading}
        onChangeContext={setContext}
        onSubjectSearch={setSubjectSearch}
        onSubjectLabelChange={setSubjectLabel}
        onTeacherQueryChange={setTeacherQuery}
        onTeacherNameChange={setTeacherName}
        onResetContextKey={resetContext}
        onResetAll={() => {
          setContext(EMPTY_CONTEXT);
          clearTeacherInput();
          setSearchParams(new URLSearchParams(), { replace: true });
        }}
        onClearTeacherInput={clearTeacherInput}
      />

      {/* Лента диалога */}
      <div className="mt-6 flex-1 space-y-4 pb-28 sm:pb-24">
        {history.length === 0 && !activeTurn && (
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
          <AiHistoryTurn
            key={message.id}
            message={message}
            contextLabels={resolveContextLabels(
              message.answer.applied_context,
              message.teacherName,
            )}
          />
        ))}

        {activeTurn && (
          <AiStreamingTurnCard
            turn={activeTurn}
            contextLabels={resolveContextLabels(
              activeTurn.meta?.applied_context,
              activeTurn.teacherName,
            )}
            onStop={stopStreaming}
          />
        )}

        <div ref={bottomAnchorRef} />
      </div>

      {/* Закреплённая строка ввода */}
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
          {sending ? (
            <button
              type="button"
              onClick={stopStreaming}
              aria-label="Остановить генерацию"
              className="tech-btn-ghost min-h-[42px] shrink-0 border-line-strong px-3 sm:px-4"
            >
              <Square size={14} />
              <span className="hidden sm:inline">Остановить</span>
            </button>
          ) : (
            <button
              type="submit"
              aria-label="Спросить ИИ"
              className="tech-btn-primary min-h-[42px] shrink-0 px-3 sm:px-4"
            >
              <Send size={15} />
              <span className="hidden sm:inline">Спросить</span>
            </button>
          )}
        </div>
        <div className="mt-1 hidden items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim sm:flex">
          <span>{sending ? "Ответ формируется в реальном времени" : "Enter — отправить"}</span>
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
