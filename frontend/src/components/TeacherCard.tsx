import { Link } from "react-router-dom";
import { ArrowUpRight, MessageSquare, Sparkles } from "lucide-react";
import type { TeacherCardData } from "../api";
import { initials } from "../lib/labels";
import FavoriteStar from "./FavoriteStar";

/**
 * Карточка преподавателя: каталог `/teachers`, дерево (уровень 3) и любые
 * подборки. Поля опциональны — эндпоинты отдают разные наборы (`has_profile`
 * есть в `/teachers` и `/tree/subjects/{id}/teachers`, степени — в `/teachers`).
 * Внутри карточки — звезда «в избранное» (Фаза 7B).
 */
export default function TeacherCard({ teacher }: { teacher: TeacherCardData }) {
  const aliases = (teacher.aliases ?? []).slice(0, 2);
  const hasProfile = Boolean(teacher.has_profile);
  const materials = teacher.materials_count ?? 0;

  return (
    <div className="tech-card group relative flex flex-col gap-3 p-4">
      <Link
        to={`/teachers/${teacher.id}`}
        aria-label={`Открыть карточку преподавателя «${teacher.full_name}»`}
        className="absolute inset-0 rounded-[3px]"
      />
      <span className="flex items-start gap-3">
        <span className="grid h-12 w-12 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] font-mono text-[13px] font-semibold text-cyan transition-colors group-hover:border-cyan/60">
          {initials(teacher.full_name)}
        </span>

        <span className="min-w-0 flex-1">
          <span className="flex items-start justify-between gap-2">
            <span className="line-clamp-2 text-sm font-semibold leading-snug text-ink">
              {teacher.full_name}
            </span>
            <span className="flex shrink-0 items-center gap-1.5">
              <span className="relative z-10">
                <FavoriteStar
                  entityType="teacher"
                  entityId={teacher.id}
                  label={teacher.full_name}
                  size={13}
                />
              </span>
              <ArrowUpRight
                size={16}
                className="mt-0.5 text-ink-dim transition-transform duration-150 group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-cyan"
              />
            </span>
          </span>


          {teacher.academic_degree && (
            <span className="mt-1 block text-[11px] leading-relaxed text-ink-muted">
              {teacher.academic_degree}
            </span>
          )}

          <span className="mt-2 flex flex-wrap items-center gap-1.5">
            {teacher.department_code && (
              <span className="tech-badge border-line bg-surface-2 text-ink-muted">
                Каф. {teacher.department_code}
              </span>
            )}
            {typeof teacher.institute_number === "number" && (
              <span className="tech-badge border-line text-ink-dim">
                Институт №{teacher.institute_number}
              </span>
            )}
            {materials > 0 && (
              <span className="tech-badge border-line text-ink-dim">Материалов: {materials}</span>
            )}
          </span>

          {aliases.length > 0 && (
            <span className="mt-2 flex flex-wrap items-center gap-1.5">
              {aliases.map((alias) => (
                <span key={alias} className="tech-badge border-ai/40 bg-ai/10 text-ai" title={alias}>
                  <Sparkles size={10} className="shrink-0" />
                  <span className="max-w-[12rem] truncate normal-case">{alias}</span>
                </span>
              ))}
            </span>
          )}
        </span>
      </span>

      <span className="flex items-center justify-between gap-3 border-t border-line pt-2.5 text-[11px]">
        <span className="inline-flex items-center gap-1.5 font-mono uppercase tracking-[0.08em]">
          {hasProfile ? (
            <>
              <span className="h-1.5 w-1.5 rounded-full bg-signal-emerald shadow-[0_0_8px_#34D399]" />
              <span className="text-signal-emerald">ИИ-досье готово</span>
            </>
          ) : (
            <>
              <span className="h-1.5 w-1.5 rounded-full bg-ink-dim" />
              <span className="text-ink-dim">Без досье</span>
            </>
          )}
        </span>
        <span className="inline-flex items-center gap-1.5 text-ink-muted">
          <MessageSquare size={12} />
          {teacher.reviews_count ?? 0}
        </span>
      </span>
    </div>
  );
}

