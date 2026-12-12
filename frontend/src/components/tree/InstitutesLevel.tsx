import { ArrowRight, Clock, GraduationCap, Network } from "lucide-react";
import type { StructureInstitute, StudyGroup } from "../../api";
import { SkeletonLine } from "../Skeleton";
import GroupQuickSearch from "./GroupQuickSearch";

function Counter({ label, value }: { label: string; value: number }) {
  return (
    <span className="flex flex-col gap-1">
      <span className={`font-mono text-sm ${value > 0 ? "text-ink" : "text-ink-dim"}`}>
        {value}
      </span>
      <span className="font-mono text-[9px] uppercase tracking-[0.08em] text-ink-dim">{label}</span>
    </span>
  );
}

interface InstitutesLevelProps {
  institutes: StructureInstitute[];
  loading: boolean;
  profileGroup: StudyGroup | null;
  onOpenInstitute: (institute: StructureInstitute) => void;
  onOpenGroup: (group: StudyGroup) => void;
}

/** Уровень 1: быстрый поиск группы + сетка институтов (И12 скрыт). */
export default function InstitutesLevel({
  institutes,
  loading,
  profileGroup,
  onOpenInstitute,
  onOpenGroup,
}: InstitutesLevelProps) {
  return (
    <section className="mt-6" aria-label="Институты МАИ">
      <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <GroupQuickSearch onPick={onOpenGroup} />

        {profileGroup ? (
          <button
            type="button"
            onClick={() => onOpenGroup(profileGroup)}
            className="tech-card group flex flex-col justify-between gap-2 border-l-2 border-l-cyan p-4 text-left"
          >
            <span className="flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-cyan">
                Моя группа
              </span>
              <GraduationCap size={16} className="text-cyan" />
            </span>
            <span className="font-mono text-lg font-semibold text-ink">{profileGroup.code}</span>
            <span className="flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              И{profileGroup.institute_number ?? "—"} · {profileGroup.course} курс ·{" "}
              {profileGroup.level}
              <ArrowRight
                size={14}
                className="text-ink-dim transition-transform group-hover:translate-x-0.5 group-hover:text-cyan"
              />
            </span>
          </button>
        ) : (
          <div className="tech-panel flex flex-col justify-center gap-2 border-dashed p-4">
            <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
              Моя группа не выбрана
            </span>
            <p className="text-xs leading-relaxed text-ink-muted">
              Выберите группу через поиск или в шапке — дерево запомнит её и подскажет предметы
              этого семестра.
            </p>
          </div>
        )}
      </div>

      {loading ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }, (_, index) => (
            <div key={index} className="tech-panel space-y-3 p-5">
              <SkeletonLine className="w-12" />
              <SkeletonLine className="w-3/4" />
              <SkeletonLine className="w-1/2" />
            </div>
          ))}
        </div>
      ) : (
        <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {institutes.map((institute) => {
            if (!institute.is_active_schedule) {
              // И12 нет в расписании МАИ — неактивная плашка вместо пустого экрана.
              return (
                <div
                  key={institute.id}
                  className="tech-card flex flex-col border-t-2 border-t-mai/30 p-5 opacity-70"
                >
                  <span className="flex items-start justify-between gap-3">
                    <span className="font-mono text-2xl font-semibold leading-none text-ink-dim">
                      {String(institute.number).padStart(2, "0")}
                    </span>
                    <Clock size={16} className="text-ink-dim" />
                  </span>
                  <span className="mt-3 block text-sm font-semibold leading-snug text-ink-muted">
                    {institute.name}
                  </span>
                  <span className="mt-4 flex items-end justify-between gap-3 border-t border-line pt-3">
                    <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                      Нет в расписании
                    </span>
                    <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                      скоро
                    </span>
                  </span>
                </div>
              );
            }
            return (
              <button
                key={institute.id}
                type="button"
                onClick={() => onOpenInstitute(institute)}
                className={`tech-card group flex flex-col border-t-2 p-5 text-left ${
                  institute.groups_count > 0 ? "border-t-cyan" : "border-t-mai/60"
                }`}
              >
                <span className="flex items-start justify-between gap-3">
                  <span className="font-mono text-2xl font-semibold leading-none text-ink">
                    {String(institute.number).padStart(2, "0")}
                  </span>
                  <span className="flex items-center gap-1.5">
                    {institute.kind !== "institute" && (
                      <span className="tech-badge border-ai/40 bg-ai/10 text-ai">школа</span>
                    )}
                    <Network
                      size={16}
                      className={institute.groups_count > 0 ? "text-cyan" : "text-ink-dim"}
                    />
                  </span>
                </span>
                <span className="mt-3 block text-sm font-semibold leading-snug text-ink">
                  {institute.name}
                </span>
                <span className="mt-4 flex items-end justify-between gap-2 border-t border-line pt-3">
                  <span className="flex flex-wrap gap-x-4 gap-y-2">
                    <Counter label="Групп" value={institute.groups_count} />
                    <Counter label="Предметов" value={institute.subjects_count} />
                    <Counter label="Преподавателей" value={institute.teachers_count} />
                    <Counter label="Материалов" value={institute.materials_count} />
                  </span>
                  <ArrowRight
                    size={15}
                    className="shrink-0 text-ink-dim transition-transform group-hover:translate-x-0.5 group-hover:text-cyan"
                  />
                </span>
              </button>
            );
          })}
        </div>
      )}

    </section>
  );
}
