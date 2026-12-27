import { Link } from "react-router-dom";
import { BookOpen, ExternalLink, Sparkles } from "lucide-react";
import type { TeacherCard } from "../../api";
import FavoriteStar from "../FavoriteStar";
import ShareButton from "../ShareButton";
import { initials } from "../../lib/labels";
import { isSafeHttpUrl } from "../../lib/urlSafety";

interface TeacherHeroProps {
  card: TeacherCard;
  subjects: string[];
}

export default function TeacherHero({ card, subjects }: TeacherHeroProps) {
  return (
    <section className="tech-panel mt-4 p-5 sm:p-6">
      <div className="flex flex-wrap items-start gap-4">
        <span className="grid h-16 w-16 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] font-mono text-lg font-semibold text-cyan">
          {initials(card.full_name)}
        </span>

        <div className="min-w-[220px] flex-1">
          <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl">
            {card.full_name}
          </h1>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {card.academic_degree && (
              <span className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted">
                <span className="min-w-0 truncate">{card.academic_degree}</span>
              </span>
            )}
            {card.department_code && (
              <span className="tech-badge border-line text-ink-dim">
                Каф. {card.department_code}
              </span>
            )}
            {card.institute_number && (
              <span className="tech-badge border-line text-ink-dim">
                Институт №{card.institute_number}
              </span>
            )}
          </div>

          {card.aliases.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {card.aliases.map((alias) => (
                <span
                  key={alias}
                  title={alias}
                  className="tech-badge min-w-0 max-w-full border-ai/40 bg-ai/10 text-ai"
                >
                  <Sparkles size={10} className="shrink-0" />
                  <span className="min-w-0 truncate normal-case">{alias}</span>
                </span>
              ))}
            </div>
          )}

          {(card.department_name || card.subjects.length > 0) && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {card.department_name && (
                <span
                  className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted"
                  title={card.department_name}
                >
                  <BookOpen size={10} className="shrink-0" />
                  <span className="min-w-0 truncate normal-case">{card.department_name}</span>
                </span>
              )}
              {subjects.map((subject) => (
                <span
                  key={subject}
                  className="tech-badge min-w-0 max-w-full border-cyan/30 bg-cyan/5 text-cyan"
                  title={`Предмет: ${subject}`}
                >
                  <span className="min-w-0 truncate normal-case">{subject}</span>
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="flex w-full flex-wrap items-center gap-2 lg:w-auto lg:shrink-0">
          <FavoriteStar
            entityType="teacher"
            entityId={card.id}
            label={card.full_name}
            variant="chip"
          />
          <ShareButton />
          <Link to={`/ai?teacher_id=${card.id}`} className="tech-btn-primary text-xs sm:text-sm">
            <Sparkles size={15} />
            Спросить ИИ о преподавателе
          </Link>

          {card.official_url && isSafeHttpUrl(card.official_url) && (
            <a
              href={card.official_url}
              target="_blank"
              rel="noopener noreferrer"
              className="tech-btn-ghost text-xs sm:text-sm"
            >
              Профиль на mai.ru
              <ExternalLink size={13} />
            </a>
          )}
        </div>
      </div>
    </section>
  );
}
