import { Target, Wand2 } from "lucide-react";
import type { TeacherCard } from "../../api";
import { formatDate, strictnessMeta, textParagraphs } from "../../lib/labels";

interface TeacherDossierSectionProps {
  card: TeacherCard;
}

export default function TeacherDossierSection({ card }: TeacherDossierSectionProps) {
  const strictness = strictnessMeta(card.strictness_score ?? null);
  const hasDossier = Boolean(
    card.profile_updated_at ||
      strictness ||
      card.teaching_style ||
      card.requirements_summary ||
      card.exam_tips,
  );
  if (!hasDossier) return null;

  return (
    <section className="tech-panel border-t-2 border-t-ai p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="tech-kicker">AI DOSSIER</p>
        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          {card.profile_updated_at
            ? `обновлено ${formatDate(card.profile_updated_at)}`
            : "досье в процессе"}
        </span>
      </div>

      {(strictness || card.teaching_style) && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          {card.teaching_style && (
            <span className="tech-badge border-ai/40 bg-ai/10 text-ai">
              <span className="normal-case">стиль: {card.teaching_style}</span>
            </span>
          )}
          {strictness && (
            <span className="flex items-center gap-2">
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Строгость
              </span>
              <span className="h-1.5 w-24 overflow-hidden rounded-full bg-surface-2">
                <span
                  className={`block h-full ${strictness.bar}`}
                  style={{ width: `${strictness.percent}%` }}
                />
              </span>
              <span className={`font-mono text-[11px] ${strictness.text}`}>
                {strictness.label}
              </span>
            </span>
          )}
        </div>
      )}

      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        {card.requirements_summary && (
          <div className="border border-line bg-surface-2 p-3.5">
            <p className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan">
              <Target size={12} className="shrink-0" />
              Требования и стиль
            </p>
            <div className="mt-2 space-y-2 text-xs leading-relaxed text-ink-muted">
              {textParagraphs(card.requirements_summary).map((paragraph, index) => (
                <p key={index}>{paragraph}</p>
              ))}
            </div>
          </div>
        )}

        {card.exam_tips && (
          <div className="border border-line bg-surface-2 p-3.5">
            <p className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan">
              <Wand2 size={12} className="shrink-0" />
              Советы к зачёту и экзамену
            </p>
            <div className="mt-2 space-y-2 text-xs leading-relaxed text-ink-muted">
              {textParagraphs(card.exam_tips).map((paragraph, index) => (
                <p key={index}>{paragraph}</p>
              ))}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
