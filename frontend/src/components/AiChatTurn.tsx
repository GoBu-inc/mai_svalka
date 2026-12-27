import { RotateCcw, Square } from "lucide-react";
import type { AiSearchResponse, AiStreamMetaEvent } from "../api";
import { AiAnswerSkeleton } from "./Skeleton";
import {
  ContextBadges,
  KnowledgeArticleChips,
  RichText,
  SourceChips,
  TeacherChips,
  type AiContextDisplayLabels,
} from "./AiAnswer";
import type { MissionContext } from "./AiMissionFilters";
import { formatDateTime } from "../lib/labels";

export const AI_HISTORY_KEY = "mai_ai_history_v2";
export const AI_HISTORY_LIMIT = 20;

export function readAiHistory(): ChatMessage[] {
  try {
    const raw = window.sessionStorage.getItem(AI_HISTORY_KEY);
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

export function newAiTurnId(): string {
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function buildPartialAiResponse(turn: StreamingTurn): AiSearchResponse {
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

export interface ChatMessage {
  id: string;
  question: string;
  context: MissionContext;
  teacherName: string | null;
  answer: AiSearchResponse;
  createdAt: string;
  stopped?: boolean;
  incompleteError?: string;
}

export interface StreamingTurn {
  id: string;
  question: string;
  context: MissionContext;
  teacherName: string | null;
  createdAt: string;
  meta: AiStreamMetaEvent | null;
  text: string;
}

function QuestionBubble({
  question,
  teacherName,
  createdAt,
}: {
  question: string;
  teacherName: string | null;
  createdAt: string;
}) {
  return (
    <div className="flex justify-end">
      <div className="max-w-[85%] border border-mai/40 bg-mai/10 px-4 py-2.5">
        <p className="whitespace-pre-wrap text-sm text-ink">{question}</p>
        <p className="mt-1 font-mono text-[9px] uppercase tracking-[0.1em] text-ink-dim">
          {teacherName ? `${teacherName} · ` : ""}
          {formatDateTime(createdAt)}
        </p>
      </div>
    </div>
  );
}

/** Завершённое (или остановленное/прерванное) сообщение диалога ИИ-ассистента. */
export function AiHistoryTurn({
  message,
  contextLabels,
  onRetry,
}: {
  message: ChatMessage;
  contextLabels: AiContextDisplayLabels;
  onRetry?: (message: ChatMessage) => void;
}) {
  const hasAnswerText = message.answer.answer.trim().length > 0;
  return (
    <article className="space-y-3">
      <QuestionBubble
        question={message.question}
        teacherName={message.teacherName}
        createdAt={message.createdAt}
      />

      <div className="tech-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-2 px-4 py-2.5">
          <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ai">
            AI RESPONSE
          </span>
          {message.stopped && (
            <span className="tech-badge border-line-strong bg-canvas text-ink-muted">
              Остановлено
            </span>
          )}
          {message.incompleteError && (
            <span
              className="tech-badge border-signal-amber/40 bg-signal-amber/10 text-signal-amber"
              title={message.incompleteError}
            >
              Прервано
            </span>
          )}
        </div>
        <div className="space-y-5 px-4 py-4">
          <ContextBadges
            applied={message.answer.applied_context}
            fallback={message.answer.context_fallback}
            contextLabels={contextLabels}
          />
          {hasAnswerText && (
            <RichText text={message.answer.answer} sourceItems={message.answer.source_items} />
          )}
          {message.incompleteError && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-3 border border-signal-amber/40 bg-signal-amber/5 px-3.5 py-2.5 text-xs"
            >
              <span className="text-ink-muted">{message.incompleteError}</span>
              {onRetry && (
                <button
                  type="button"
                  onClick={() => onRetry(message)}
                  className="tech-btn-ghost min-h-[36px] shrink-0 text-xs"
                >
                  <RotateCcw size={13} />
                  Повторить
                </button>
              )}
            </div>
          )}
          <SourceChips items={message.answer.source_items} titles={message.answer.sources} />
          <KnowledgeArticleChips articles={message.answer.knowledge_articles} />
          <TeacherChips teachers={message.answer.teachers} />
        </div>
      </div>
    </article>
  );
}

/** Активный потоковый ход ИИ-ассистента (скелет до `meta`, затем источники и потоковый текст). */
export function AiStreamingTurnCard({
  turn,
  contextLabels,
  onStop,
}: {
  turn: StreamingTurn;
  contextLabels: AiContextDisplayLabels;
  onStop: () => void;
}) {
  return (
    <article className="space-y-3">
      <QuestionBubble
        question={turn.question}
        teacherName={turn.teacherName}
        createdAt={turn.createdAt}
      />

      {!turn.meta ? (
        <AiAnswerSkeleton status="Поиск по материалам и досье…" />
      ) : (
        <div className="tech-panel overflow-hidden" aria-busy="true" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-2 px-4 py-2.5">
            <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ai">
              AI RESPONSE
            </span>
            <div className="flex items-center gap-3">
              <span className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ai motion-reduce:animate-none" />
                Генерирую ответ…
              </span>
              <button
                type="button"
                onClick={onStop}
                className="inline-flex items-center gap-1 rounded-[2px] border border-line-strong bg-canvas px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-signal-amber/60 hover:text-ink"
              >
                <Square size={10} />
                Остановить
              </button>
            </div>
          </div>
          <div className="space-y-5 px-4 py-4">
            <ContextBadges
              applied={turn.meta.applied_context}
              fallback={turn.meta.context_fallback}
              contextLabels={contextLabels}
            />
            <RichText text={turn.text} sourceItems={turn.meta.source_items} isStreaming />
            <SourceChips items={turn.meta.source_items} titles={turn.meta.sources} />
            <KnowledgeArticleChips articles={turn.meta.knowledge_articles} />
            <TeacherChips teachers={turn.meta.teachers} />
          </div>
        </div>
      )}
    </article>
  );
}
