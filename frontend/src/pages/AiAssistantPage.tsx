import { useEffect, useRef } from "react";
import { Send, Sparkles, Square } from "lucide-react";
import AiMissionFilters from "../components/AiMissionFilters";
import { AiHistoryTurn, AiStreamingTurnCard } from "../components/AiChatTurn";
import AiChatHeader from "../components/ai/AiChatHeader";
import { useProfile } from "../context/ProfileContext";
import { useAiChat } from "../hooks/useAiChat";
import { usePageTitle } from "../lib/usePageTitle";

const MAX_QUESTION_LENGTH = 500;
const SCROLL_STICK_THRESHOLD_PX = 140;

const START_EXAMPLES = [
  "Кто такой светлый джедай?",
  "Лабораторные работы по физике, часть 1",
  "Паттерны проектирования сложных систем",
  "Как лучше подготовиться к сдаче у Афонина?",
];

export default function AiAssistantPage() {
  usePageTitle("ИИ-поиск");
  const { hasProfile, profileLabel, openOnboarding } = useProfile();
  const chat = useAiChat();

  const inputRef = useRef<HTMLInputElement | null>(null);
  const bottomAnchorRef = useRef<HTMLDivElement | null>(null);
  const isNearBottomRef = useRef(true);

  useEffect(() => {
    const rootStyle = document.documentElement.style;
    rootStyle.setProperty("--toast-bottom-offset", "6.25rem");
    return () => {
      rootStyle.removeProperty("--toast-bottom-offset");
    };
  }, []);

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
    if (!chat.activeTurn || !isNearBottomRef.current) return;
    bottomAnchorRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
  }, [chat.activeTurn]);

  const handleSend = (text: string, ctx = chat.context) => {
    isNearBottomRef.current = true;
    void chat.send(text, ctx);
  };

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (chat.sending) {
      chat.stopStreaming();
      return;
    }
    handleSend(chat.question);
  };

  return (
    <div className="mx-auto flex min-h-[var(--tg-viewport-stable-height,100dvh)] max-w-[1100px] flex-col px-5 pb-0 pt-12 sm:px-8">
      <AiChatHeader
        hasProfile={hasProfile}
        profileLabel={profileLabel}
        hasHistory={chat.history.length > 0}
        onOpenOnboarding={openOnboarding}
        onClearHistory={chat.clearHistory}
      />

      <AiMissionFilters
        context={chat.context}
        institutes={chat.institutes}
        subjects={chat.subjects}
        subjectsTotal={chat.subjectsTotal}
        subjectsLoading={chat.subjectsLoading}
        subjectLabel={chat.subjectLabel}
        teacherName={chat.teacherName}
        teacherQuery={chat.teacherQuery}
        teacherLoading={chat.teacherLoading}
        onChangeContext={chat.setContext}
        onSubjectSearch={chat.setSubjectSearch}
        onSubjectLabelChange={chat.setSubjectLabel}
        onTeacherQueryChange={chat.setTeacherQuery}
        onTeacherNameChange={chat.setTeacherName}
        onResetContextKey={chat.resetContext}
        onResetAll={chat.resetAllContext}
        onClearTeacherInput={chat.clearTeacherInput}
      />

      {/* Лента диалога */}
      <div className="mt-6 flex-1 space-y-4 pb-32">
        {chat.history.length === 0 && !chat.activeTurn && (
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
                  onClick={() => handleSend(example)}
                  className="flex items-start gap-2 border border-line bg-surface-2 px-3 py-2.5 text-left text-xs leading-relaxed text-ink-muted transition-colors hover:border-ai/50 hover:text-ink"
                >
                  <Sparkles size={13} className="mt-0.5 shrink-0 text-ai" />
                  {example}
                </button>
              ))}
            </div>
          </div>
        )}

        {chat.history.map((message) => (
          <AiHistoryTurn
            key={message.id}
            message={message}
            contextLabels={chat.resolveContextLabels(
              message.answer.applied_context,
              message.teacherName,
            )}
            onRetry={(msg) => handleSend(msg.question, msg.context)}
          />
        ))}

        {chat.activeTurn && (
          <AiStreamingTurnCard
            turn={chat.activeTurn}
            contextLabels={chat.resolveContextLabels(
              chat.activeTurn.meta?.applied_context,
              chat.activeTurn.teacherName,
            )}
            onStop={chat.stopStreaming}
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
            value={chat.question}
            onChange={(event) => chat.setQuestion(event.target.value)}
            maxLength={MAX_QUESTION_LENGTH}
            className="tech-input min-h-[42px] flex-1"
            placeholder="Задайте вопрос…"
            aria-label="Вопрос к ИИ"
            autoComplete="off"
          />
          {chat.sending ? (
            <button
              type="button"
              onClick={chat.stopStreaming}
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
          <span>{chat.sending ? "Ответ формируется в реальном времени" : "Enter — отправить"}</span>
          {chat.question.length > 400 && (
            <span className="text-signal-amber">
              {chat.question.length}/{MAX_QUESTION_LENGTH}
            </span>
          )}
        </div>
        {chat.question.length > 400 && (
          <p className="mt-0.5 text-right font-mono text-[10px] text-signal-amber sm:hidden">
            {chat.question.length}/{MAX_QUESTION_LENGTH}
          </p>
        )}
      </form>
    </div>
  );
}
