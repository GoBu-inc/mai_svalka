import { ArrowRight, Check, FileText, GraduationCap, Users } from "lucide-react";
import type { GroupSubjectsResponse } from "../../api";
import { SkeletonLine } from "../Skeleton";
import FavoriteStar from "../FavoriteStar";
import LessonTypeBadges, { groupMetaLine } from "./LessonTypeBadges";
import { formatCount } from "../../lib/labels";

function surname(fullName: string): string {
  return (fullName ?? "").trim().split(/\s+/)[0] || fullName;
}

interface SubjectsLevelProps {
  data: GroupSubjectsResponse | null;
  loading: boolean;
  isMyGroup: boolean;
  onOpenSubject: (subjectId: number) => void;
  onMakeMyGroup: () => void;
}

/** Уровень 3: предметы выбранной группы с бейджами занятий и преподавателями. */
export default function SubjectsLevel({
  data,
  loading,
  isMyGroup,
  onOpenSubject,
  onMakeMyGroup,
}: SubjectsLevelProps) {
  const group = data?.group ?? null;
  const subjects = data?.subjects ?? [];

  return (
    <section className="mt-6" aria-label="Предметы группы">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-3">
        <div className="min-w-0">
          <p className="tech-kicker">Группа</p>
          <h2 className="mt-2 font-mono text-xl font-bold tracking-tight text-ink sm:text-2xl">
            {group?.code ?? "…"}
          </h2>
          {group && (
            <p className="mt-1 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              {groupMetaLine(group)} · {formatCount(subjects.length, "предмет", "предмета", "предметов")} ·{" "}
              {formatCount(data?.teachers_total ?? 0, "преподаватель", "преподавателя", "преподавателей")}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {group && (
            <FavoriteStar
              entityType="group"
              entityId={group.id}
              label={group.code}
              variant="chip"
            />
          )}
          <button
            type="button"
            onClick={onMakeMyGroup}
            disabled={isMyGroup || !group}
            className="tech-btn-ghost px-3 py-1.5 text-xs disabled:cursor-default disabled:opacity-60"
          >
            {isMyGroup ? <Check size={13} className="text-signal-emerald" /> : <GraduationCap size={13} />}
            {isMyGroup ? "Это моя группа" : "Сделать моей группой"}
          </button>
        </div>
      </div>

      {loading && subjects.length === 0 && (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }, (_, index) => (
            <div key={index} className="tech-panel space-y-2 p-4">
              <SkeletonLine className="w-3/4" />
              <SkeletonLine className="w-1/2" />
            </div>
          ))}
        </div>
      )}

      {!loading && subjects.length === 0 && (
        <div className="tech-panel mt-4 border-dashed p-8 text-center">
          <p className="text-sm font-semibold text-ink">Предметы не найдены</p>
          <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
            В расписании этой группы пока нет привязанных предметов.
          </p>
        </div>
      )}

      {subjects.length > 0 && (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {subjects.map((subject) => {
            const names = subject.teachers.map((teacher) => surname(teacher.full_name));
            const shown = names.slice(0, 3);
            const rest = names.length - shown.length;
            return (
              <div key={subject.subject_id} className="tech-card relative flex flex-col gap-3 p-4">
                <button
                  type="button"
                  onClick={() => onOpenSubject(subject.subject_id)}
                  aria-label={`Открыть предмет «${subject.canonical_name}»`}
                  className="absolute inset-0 rounded-[3px]"
                />
                <div className="flex items-start justify-between gap-2 pr-9">
                  <span className="text-sm font-semibold leading-snug text-ink">
                    {subject.canonical_name}
                  </span>
                  <span className="absolute right-2 top-2 z-10">
                    <FavoriteStar
                      entityType="subject"
                      entityId={subject.subject_id}
                      label={subject.canonical_name}
                    />
                  </span>
                </div>

                <LessonTypeBadges types={subject.lesson_types} />

                {shown.length > 0 && (
                  <p className="text-[11px] leading-relaxed text-ink-muted">
                    {shown.join(", ")}
                    {rest > 0 ? ` +${rest}` : ""}
                  </p>
                )}

                <div className="mt-auto flex flex-wrap items-center gap-1.5 border-t border-line pt-2.5">
                  {subject.teachers_count > 0 && (
                    <span className="tech-badge border-line text-ink-dim">
                      <Users size={11} />
                      {subject.teachers_count}
                    </span>
                  )}
                  <span className="tech-badge border-line text-ink-dim" title="Материалы предмета">
                    <FileText size={11} />
                    {subject.materials_count}
                  </span>
                  <span className="ml-auto inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan">
                    Открыть
                    <ArrowRight size={12} />
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
