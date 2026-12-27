import { Eraser, Sparkles } from "lucide-react";

interface AiChatHeaderProps {
  hasProfile: boolean;
  profileLabel: string;
  hasHistory: boolean;
  onOpenOnboarding: () => void;
  onClearHistory: () => void;
}

/** Шапка страницы ИИ-ассистента с контекстом профиля и очисткой истории. */
export default function AiChatHeader({
  hasProfile,
  profileLabel,
  hasHistory,
  onOpenOnboarding,
  onClearHistory,
}: AiChatHeaderProps) {
  return (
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
            onClick={onOpenOnboarding}
            title="Изменить группу или институт"
            className="tech-badge mt-3 min-h-[32px] border-ai/40 bg-ai/10 text-ai transition-colors hover:border-ai/70"
          >
            <Sparkles size={11} />
            <span className="normal-case">Контекст: {profileLabel}</span>
          </button>
        )}
      </div>
      {hasHistory && (
        <button type="button" onClick={onClearHistory} className="tech-btn-ghost min-h-[36px] text-xs">
          <Eraser size={13} />
          Очистить историю
        </button>
      )}
    </div>
  );
}
