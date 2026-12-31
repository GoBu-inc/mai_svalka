import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, BookOpen, GraduationCap, Users } from "lucide-react";
import type { StructureInstitute, StudyGroup } from "../../api";
import { SkeletonLine } from "../Skeleton";
import FavoriteStar from "../FavoriteStar";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatCount } from "../../lib/labels";

import { groupMetaLine } from "./LessonTypeBadges";

interface GroupsLevelProps {
  institute: StructureInstitute;
  groups: StudyGroup[];
  loading: boolean;
  activeCourse: number | null;
  profileGroupId: number | null;
  onSelectCourse: (course: number) => void;
  onOpenGroup: (group: StudyGroup) => void;
}

/** Уровень 2: вкладки курсов, чипы ступени, локальный фильтр и сетка групп. */
export default function GroupsLevel({
  institute,
  groups,
  loading,
  activeCourse,
  profileGroupId,
  onSelectCourse,
  onOpenGroup,
}: GroupsLevelProps) {
  const [level, setLevel] = useState("");
  const [number, setNumber] = useState("");

  // Сброс локальных фильтров при смене института или курса (W4-03 P3-08).
  useEffect(() => {
    setLevel("");
    setNumber("");
  }, [institute.id, activeCourse]);

  const levels = useMemo(() => {
    const set = new Set(groups.map((group) => group.level).filter(Boolean));
    return Array.from(set).sort();
  }, [groups]);

  const visible = useMemo(() => {
    const term = number.trim().toLowerCase();
    return groups.filter((group) => {
      if (level && group.level !== level) return false;
      if (!term) return true;
      return (
        group.code.toLowerCase().includes(term) || group.group_no.toLowerCase().includes(term)
      );
    });
  }, [groups, level, number]);

  const courses = institute.courses.length > 0 ? institute.courses : [1];
  const activeCourseValue = activeCourse !== null ? String(activeCourse) : String(courses[0]);

  return (
    <section className="mt-6" aria-label="Курсы и группы института">
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-3">
        <div>
          <p className="tech-kicker">Институт {institute.number}</p>
          <h2 className="mt-2 text-xl font-bold text-ink sm:text-2xl">{institute.name}</h2>
        </div>
        <Link
          to={`/library?institute_id=${institute.id}`}
          className="inline-flex items-center gap-1.5 text-xs font-medium text-cyan transition-colors hover:text-ink"
        >
          Материалы института
          <ArrowRight size={13} />
        </Link>
      </div>

      {institute.groups_count === 0 ? (
        <div className="tech-panel mt-4 border-t-2 border-t-mai/60 p-6 sm:p-8">
          <div className="flex flex-wrap items-center gap-2">
            {!institute.is_active_schedule && (
              <span className="tech-badge border-mai/40 bg-mai/10 text-ink-muted">
                Без расписания
              </span>
            )}
            <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              {formatCount(institute.subjects_count, "предмет", "предмета", "предметов")} ·{" "}
              {formatCount(
                institute.teachers_count,
                "преподаватель",
                "преподавателя",
                "преподавателей",
              )}{" "}
              · {formatCount(institute.materials_count, "материал", "материала", "материалов")}
            </span>
          </div>
          <h3 className="mt-3 text-base font-semibold text-ink">
            У института №{institute.number} нет групп в общем расписании МАИ
          </h3>
          <p className="mt-2 max-w-2xl text-xs leading-relaxed text-ink-muted">
            Для этого института расписание учебных групп не публикуется в общем справочнике, но вы
            можете сразу перейти к преподавателям и учебным материалам института.
          </p>
          <div className="mt-5 flex flex-wrap gap-3">
            <Link
              to={`/teachers?institute_id=${institute.id}&institute_number=${institute.number}`}
              className="tech-btn-primary text-xs"
            >
              <GraduationCap size={14} />
              Преподаватели института
            </Link>
            <Link to={`/library?institute_id=${institute.id}`} className="tech-btn-ghost text-xs">
              <BookOpen size={14} />
              Материалы института
            </Link>
          </div>
        </div>
      ) : (
        <Tabs
          value={activeCourseValue}
          onValueChange={(next) => {
            const parsed = Number(next);
            if (Number.isFinite(parsed)) onSelectCourse(parsed);
          }}
          className="mt-4"
        >
          <TabsList aria-label="Курсы института">
            {courses.map((course) => (
              <TabsTrigger key={course} value={String(course)} className="min-h-[36px]">
                {course} курс
              </TabsTrigger>
            ))}
          </TabsList>

          <TabsContent value={activeCourseValue}>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex flex-wrap gap-1.5">
                {["", ...levels].map((value) => (
                  <button
                    key={value || "all"}
                    type="button"
                    onClick={() => setLevel(value)}
                    className={`min-h-[32px] border px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.08em] transition-colors ${
                      level === value
                        ? "border-cyan/50 bg-cyan/10 text-cyan"
                        : "border-line text-ink-dim hover:border-line-strong hover:text-ink"
                    }`}
                  >
                    {value || "Все"}
                  </button>
                ))}
              </div>

              <div className="relative w-full sm:w-56">
                <input
                  value={number}
                  onChange={(event) => setNumber(event.target.value)}
                  className="tech-input px-3 py-1.5 text-xs"
                  placeholder="Фильтр по номеру: 202, 11"
                  aria-label="Фильтр групп по номеру"
                  autoComplete="off"
                />
              </div>
            </div>

            {loading ? (
              <div className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {Array.from({ length: 8 }, (_, index) => (
                  <div key={index} className="tech-panel space-y-2 p-3">
                    <SkeletonLine className="w-24" />
                    <SkeletonLine className="w-16" />
                  </div>
                ))}
              </div>
            ) : visible.length === 0 ? (
              <div className="tech-panel mt-4 border-dashed p-8 text-center">
                <Users size={20} className="mx-auto text-ink-dim" />
                <p className="mt-3 text-sm font-semibold text-ink">Группы не найдены</p>
                <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
                  Для этого курса и фильтров групп нет. Смените курс или сбросьте фильтр по номеру.
                </p>
              </div>
            ) : (
              <div className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {visible.map((group) => (
                  <div
                    key={group.id}
                    className={`tech-card relative flex flex-col gap-2 p-3 pr-11 ${
                      profileGroupId === group.id ? "border-cyan/50" : ""
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onOpenGroup(group)}
                      aria-label={`Открыть предметы группы ${group.code}`}
                      className="absolute inset-0 rounded-[3px]"
                    />
                    <span className="font-mono text-sm font-semibold text-ink">{group.code}</span>
                    <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                      {groupMetaLine(group)}
                    </span>
                    <span className="absolute right-2 top-2 z-10">
                      <FavoriteStar entityType="group" entityId={group.id} label={group.code} />
                    </span>
                  </div>
                ))}
              </div>
            )}

            {!loading && visible.length > 0 && (
              <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Показано групп: {visible.length} из {groups.length}
              </p>
            )}
          </TabsContent>
        </Tabs>
      )}
    </section>
  );
}
