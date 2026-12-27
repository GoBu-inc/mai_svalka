import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Search, Sparkles, Square } from "lucide-react";
import {
  askAiStream,
  getMaterials,
  isAbortError,
  type AiSearchResponse,
  type MaterialListItem,
} from "../api";
import { AiAnswerSkeleton, MaterialListSkeleton } from "./Skeleton";
import MaterialCard from "./MaterialCard";
import {
  ContextBadges,
  KnowledgeArticleChips,
  RichText,
  SourceChips,
  TeacherChips,
} from "./AiAnswer";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { useToast } from "./ToastProvider";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export type AiWidgetMode = "files" | "ai";

export interface AiSearchWidgetHandle {
  /** Прокрутить к виджету, переключить режим и сфокусировать ввод. */
  focus: (mode?: AiWidgetMode) => void;
}

const PREVIEW_LIMIT = 6;

const EXAMPLES = [
  "Кто такой светлый джедай?",
  "Лабораторные работы по физике, часть 1",
  "Паттерны проектирования сложных систем",
];

export interface AiSearchWidgetProps {
  /** id для anchor-ссылок. */
  id?: string;
}

const AiSearchWidget = forwardRef<AiSearchWidgetHandle, AiSearchWidgetProps>(
  function AiSearchWidget({ id = "ai-widget" }, ref) {
    const [mode, setMode] = useState<AiWidgetMode>("files");
    const [query, setQuery] = useState("");
    const [loading, setLoading] = useState(false);
    const [streaming, setStreaming] = useState(false);
    const [stopped, setStopped] = useState(false);
    const [searched, setSearched] = useState(false);
    const [items, setItems] = useState<MaterialListItem[]>([]);
    const [answer, setAnswer] = useState<AiSearchResponse | null>(null);
    const [requestError, setRequestError] = useState<string | null>(null);

    const rootRef = useRef<HTMLDivElement | null>(null);
    const inputRef = useRef<HTMLInputElement | null>(null);
    const controllerRef = useRef<AbortController | null>(null);
    const focusTimerRef = useRef<number | null>(null);
    const requestSeqRef = useRef(0);
    const answerRef = useRef<AiSearchResponse | null>(null);
    const toast = useToast();

    const syncAnswer = useCallback((next: AiSearchResponse | null) => {
      answerRef.current = next;
      setAnswer(next);
    }, []);

    const cancelActiveRequest = useCallback(() => {
      if (controllerRef.current) {
        controllerRef.current.abort();
        controllerRef.current = null;
      }
      requestSeqRef.current += 1;
    }, []);

    useImperativeHandle(
      ref,
      () => ({
        focus: (nextMode?: AiWidgetMode) => {
          if (nextMode) {
            cancelActiveRequest();
            setMode(nextMode);
            syncAnswer(null);
            setItems([]);
            setSearched(false);
            setLoading(false);
            setStreaming(false);
            setStopped(false);
            setRequestError(null);
          }
          rootRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
          if (focusTimerRef.current !== null) {
            window.clearTimeout(focusTimerRef.current);
          }
          focusTimerRef.current = window.setTimeout(() => {
            focusTimerRef.current = null;
            inputRef.current?.focus();
          }, 280);
        },
      }),
      [cancelActiveRequest, syncAnswer],
    );

    useEffect(() => {
      return () => {
        cancelActiveRequest();
        if (focusTimerRef.current !== null) {
          window.clearTimeout(focusTimerRef.current);
        }
      };
    }, [cancelActiveRequest]);

    const stopStreaming = useCallback(() => {
      if (!controllerRef.current) return;
      cancelActiveRequest();
      setLoading(false);
      setStreaming(false);
      setSearched(true);
      const current = answerRef.current;
      if (current && current.answer.trim().length > 0) {
        setStopped(true);
      } else {
        syncAnswer(null);
        setStopped(false);
      }
    }, [cancelActiveRequest, syncAnswer]);

    const run = useCallback(
      async (rawQuery: string, nextMode: AiWidgetMode) => {
        const q = rawQuery.trim();

        cancelActiveRequest();
        syncAnswer(null);
        setItems([]);
        setRequestError(null);
        setSearched(false);
        setStopped(false);
        setStreaming(false);

        if (!q) {
          setLoading(false);
          setSearched(true);
          toast.info("Введите запрос — например, «лабораторные по физике».");
          inputRef.current?.focus();
          return;
        }

        const controller = new AbortController();
        controllerRef.current = controller;
        const seq = requestSeqRef.current + 1;
        requestSeqRef.current = seq;
        const isCurrent = () => requestSeqRef.current === seq && controllerRef.current === controller;

        setLoading(true);

        try {
          if (nextMode === "ai") {
            let streamFailed = false;
            await askAiStream(
              { q },
              {
                onMeta: (meta) => {
                  if (!isCurrent()) return;
                  setStreaming(true);
                  syncAnswer({
                    answer: "",
                    llm_provider: null,
                    sources: meta.sources,
                    source_items: meta.source_items,
                    teachers: meta.teachers,
                    knowledge_articles: meta.knowledge_articles,
                    applied_context: meta.applied_context,
                    requested_context: meta.requested_context,
                    context_fallback: meta.context_fallback,
                  });
                },
                onDelta: ({ text }) => {
                  if (!isCurrent()) return;
                  const prev = answerRef.current;
                  if (!prev) return;
                  syncAnswer({ ...prev, answer: prev.answer + text });
                },
                onDone: (done) => {
                  if (!isCurrent()) return;
                  const prev = answerRef.current;
                  syncAnswer({
                    answer: done.answer,
                    llm_provider: done.llm_provider,
                    sources: prev?.sources ?? [],
                    source_items: prev?.source_items ?? [],
                    teachers: prev?.teachers ?? [],
                    knowledge_articles: prev?.knowledge_articles ?? [],
                    applied_context: prev?.applied_context ?? {},
                    requested_context: prev?.requested_context ?? {},
                    context_fallback: prev?.context_fallback ?? "none",
                    citations_valid: done.citations_valid,
                    citations_stripped: done.citations_stripped,
                  });
                  setStreaming(false);
                  setSearched(true);
                },
                onError: (err) => {
                  if (!isCurrent()) return;
                  streamFailed = true;
                  setStreaming(false);
                  const message = toRussianErrorMessage(err, "ai");
                  setRequestError(message);
                  toast.error(message);
                  const prev = answerRef.current;
                  if (!prev || !prev.answer.trim()) {
                    syncAnswer(null);
                  }
                  setSearched(true);
                },
              },
              controller.signal,
            );
            if (!streamFailed && isCurrent()) {
              setSearched(true);
            }
          } else {
            const page = await getMaterials(
              { q: q.slice(0, 200), sort: "relevance", page_size: PREVIEW_LIMIT },
              controller.signal,
            );
            if (!isCurrent()) return;
            setItems(page.items);
            setSearched(true);
          }
        } catch (error) {
          if (isAbortError(error)) return;
          if (!isCurrent()) return;
          const message = toRussianErrorMessage(error, nextMode === "ai" ? "ai" : "material");
          setRequestError(message);
          toast.error(message);
          setSearched(true);
        } finally {
          if (isCurrent()) {
            controllerRef.current = null;
            setLoading(false);
            setStreaming(false);
          }
        }
      },
      [cancelActiveRequest, syncAnswer, toast],
    );

    const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      if (mode === "ai" && loading) {
        stopStreaming();
        return;
      }
      void run(query, mode);
    };

    const switchMode = (nextMode: AiWidgetMode) => {
      if (nextMode === mode) return;
      cancelActiveRequest();
      setMode(nextMode);
      syncAnswer(null);
      setItems([]);
      setRequestError(null);
      setSearched(false);
      setLoading(false);
      setStreaming(false);
      setStopped(false);
    };

    const handleExample = (example: string) => {
      setQuery(example);
      setMode("ai");
      void run(example, "ai");
    };

    const showEmptyState =
      !loading && !requestError && searched && (mode === "ai" ? !answer : items.length === 0);

    const errorBlock = !loading && requestError ? (
      <div
        role="alert"
        className="mt-3 border border-signal-red/40 bg-signal-red/5 px-4 py-4 text-center"
      >
        <p className="text-sm font-semibold text-ink">Не удалось выполнить запрос</p>
        <p className="mt-1 text-xs text-ink-muted">{requestError}</p>
        <button
          type="button"
          onClick={() => void run(query, mode)}
          className="tech-btn-ghost mt-3 min-h-[40px] text-xs"
        >
          Повторить
        </button>
      </div>
    ) : null;

    return (
      <div id={id} ref={rootRef} className="scroll-mt-24">
        <div className="tech-panel p-4 sm:p-5">
          <Tabs value={mode} onValueChange={(next) => switchMode(next as AiWidgetMode)}>
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
              <TabsList aria-label="Режим поиска">
                <TabsTrigger value="files" className="min-h-[36px]">
                  <Search size={14} />
                  Поиск по файлам
                </TabsTrigger>
                <TabsTrigger
                  value="ai"
                  className="min-h-[36px] data-[state=active]:border-ai/60 data-[state=active]:bg-ai/15 data-[state=active]:text-ai"
                >
                  <Sparkles size={14} />
                  Спросить ИИ
                </TabsTrigger>
              </TabsList>
              <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                RAG · методички + досье МАИ
              </span>
            </div>

            <form onSubmit={handleSubmit} className="mt-4 flex flex-col gap-2 sm:flex-row">
              <div className="relative flex-1">
                <Search
                  size={16}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
                />
                <input
                  ref={inputRef}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  maxLength={200}
                  className="tech-input pl-9"
                  placeholder={
                    mode === "ai"
                      ? "Спросите про преподавателя, предмет или методичку…"
                      : "Например: лабораторная по матанализу…"
                  }
                  aria-label="Поисковый запрос"
                  autoComplete="off"
                />
              </div>
              {mode === "ai" && loading ? (
                <button
                  type="button"
                  onClick={stopStreaming}
                  aria-label="Остановить генерацию"
                  className="tech-btn-ghost shrink-0 border-line-strong"
                >
                  <Square size={14} />
                  Остановить
                </button>
              ) : (
                <button type="submit" disabled={loading} className="tech-btn-primary shrink-0">
                  {mode === "ai" ? <Sparkles size={15} /> : <Search size={15} />}
                  {loading ? "Ищем…" : mode === "ai" ? "Спросить ИИ" : "Найти"}
                </button>
              )}
            </form>

            <TabsContent value="files">
              {loading && <MaterialListSkeleton count={3} />}

              {!loading && items.length > 0 && (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="tech-kicker">Найдено в библиотеке</span>
                    <Link
                      to={`/library?q=${encodeURIComponent(query.trim())}`}
                      className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan transition-colors hover:text-ink"
                    >
                      Открыть все результаты в библиотеке
                      <ArrowRight size={13} />
                    </Link>
                  </div>
                  <div className="grid gap-2.5">
                    {items.map((item) => (
                      <MaterialCard key={item.id} item={item} />
                    ))}
                  </div>
                </div>
              )}

              {errorBlock}

              {showEmptyState && (
                <div className="border border-dashed border-line px-4 py-6 text-center text-sm text-ink-muted">
                  Ничего не найдено. Попробуйте изменить запрос.
                </div>
              )}
            </TabsContent>

            <TabsContent value="ai">
              {!answer && !loading && (
                <div className="mb-3 flex flex-wrap gap-2">
                  {EXAMPLES.map((example) => (
                    <button
                      key={example}
                      type="button"
                      onClick={() => handleExample(example)}
                      className="border border-line px-2.5 py-1.5 text-left font-mono text-[11px] text-ink-muted transition-colors hover:border-ai/50 hover:text-ink"
                    >
                      «{example}»
                    </button>
                  ))}
                </div>
              )}

              {loading && !answer && (
                <AiAnswerSkeleton status="Поиск по материалам и досье…" />
              )}

              {answer && (
                <div className="tech-panel overflow-hidden">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-2 px-4 py-2.5">
                    <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ai">
                      AI RESPONSE
                    </span>
                    {streaming && (
                      <span className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ai motion-reduce:animate-none" />
                        Генерирую ответ…
                      </span>
                    )}
                    {!streaming && stopped && (
                      <span className="tech-badge border-line-strong bg-canvas text-ink-muted">
                        Остановлено
                      </span>
                    )}
                  </div>

                  <div className="space-y-5 px-4 py-4">
                    <ContextBadges
                      applied={answer.applied_context}
                      fallback={answer.context_fallback}
                    />
                    <RichText
                      text={answer.answer}
                      sourceItems={answer.source_items}
                      isStreaming={streaming}
                    />

                    <SourceChips items={answer.source_items} titles={answer.sources} />
                    <KnowledgeArticleChips articles={answer.knowledge_articles} />
                    <TeacherChips teachers={answer.teachers} />

                    {!streaming && (
                      <Link
                        to="/ai"
                        className="inline-flex items-center gap-1.5 text-xs font-medium text-ai transition-colors hover:text-ink"
                      >
                        Открыть полный ИИ-ассистент
                        <ArrowRight size={13} />
                      </Link>
                    )}
                  </div>
                </div>
              )}

              {errorBlock}

              {showEmptyState && (
                <div className="border border-dashed border-line px-4 py-6 text-center text-sm text-ink-muted">
                  ИИ не нашёл информации по этому запросу. Попробуйте переформулировать.
                </div>
              )}
            </TabsContent>
          </Tabs>
        </div>
      </div>
    );
  },
);

export default AiSearchWidget;
