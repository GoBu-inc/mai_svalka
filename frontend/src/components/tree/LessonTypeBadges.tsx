/** Бейджи типов занятий из расписания МАИ: ЛК (лекция), ПЗ (практика), ЛР (лабораторная). */

const LESSON_META: Record<string, { label: string; badge: string }> = {
  ЛК: { label: "ЛК", badge: "border-sky-400/40 bg-sky-400/10 text-sky-300" },
  ПЗ: { label: "ПЗ", badge: "border-cyan/40 bg-cyan/10 text-cyan" },
  ЛР: { label: "ЛР", badge: "border-emerald-400/40 bg-emerald-400/10 text-emerald-300" },
};

function lessonMeta(type: string): { label: string; badge: string } {
  const key = (type ?? "").trim().toUpperCase();
  return (
    LESSON_META[key] ?? {
      label: key || "—",
      badge: "border-line bg-surface-2 text-ink-muted",
    }
  );
}

export default function LessonTypeBadges({
  types,
  className = "",
}: {
  types?: string[] | null;
  className?: string;
}) {
  const values = (types ?? []).filter((value) => String(value).trim().length > 0);
  if (values.length === 0) return null;
  return (
    <span className={`flex flex-wrap items-center gap-1 ${className}`}>
      {values.map((value) => {
        const meta = lessonMeta(value);
        return (
          <span
            key={value}
            className={`tech-badge ${meta.badge}`}
            title={`Тип занятия: ${meta.label}`}
          >
            {meta.label}
          </span>
        );
      })}
    </span>
  );
}

/** Короткая подпись «И8 · 2 курс · БВ» для карточек групп. */
export function groupMetaLine(group: {
  institute_number?: number | null;
  course: number;
  level: string;
}): string {
  const parts: string[] = [];
  if (group.institute_number) parts.push(`И${group.institute_number}`);
  parts.push(`${group.course} курс`);
  if (group.level) parts.push(group.level);
  return parts.join(" · ");
}
