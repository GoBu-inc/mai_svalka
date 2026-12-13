import { Link } from "react-router-dom";
import { ArrowRight, BookOpen, ChevronRight, FileText, Plus, Star, Users } from "lucide-react";
import type { GroupSubjectDetail, SubjectTeacher } from "../../api";
import { SkeletonLine } from "../Skeleton";
import FavoriteStar from "../FavoriteStar";
import { formatDate, formatMaterialDescription, initials, materialTypeMeta, strictnessMeta } from "../../lib/labels";
import LessonTypeBadges, { groupMetaLine } from "./LessonTypeBadges";

/** Одна карточка преподавателя предмета (уровень 4). */
function TeacherTile({ teacher }: { teacher: SubjectTeacher }) {
  const strictness = strictnessMeta(teacher.strictness_score);
  return (
    <div className="tech-card relative flex flex-col gap-2.5 p-4">
      <Link
        to={`/teachers/${teacher.id}`}
        aria-label={`Открыть карточку преподавателя «${teacher.full_name}»`}
        className="absolute inset-0 rounded-[3px]"
      />
      <div className="flex items-start gap-3 pr-9">
        <span className="grid h-10 w-10 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] font-mono text-[12px] font-semibold text-cyan">
          {initials(teacher.full_name)}
        </span>
        <div className="min-w-0">
          <p className="text-sm font-semibold leading-snug text-ink">{teacher.full_name}</p>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
            <LessonTypeBadges types={teacher.lesson_types} />
            {teacher.department_code && (
              <span className="tech-badge border-line bg-surface-2 text-ink-muted">
                Каф. {teacher.department_code}
              </span>
            )}
            {teacher.has_profile && (
              <span className="tech-badge border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald">
                досье
              </span>
            )}
            {strictness && (
              <span className={`tech-badge border-line ${strictness.text}`}>
                строгость {strictness.label}
              </span>
            )}
          </div>
        </div>
        <span className="absolute right-2 top-2 z-10">
          <FavoriteStar entityType="teacher" entityId={teacher.id} label={teacher.full_name} />
        </span>
      </div>

      {teacher.department_name && (
        <p className="flex items-center gap-1.5 text-[11px] leading-relaxed text-ink-dim">
          <BookOpen size={11} className="shrink-0" />
          <span className="truncate normal-case">{teacher.department_name}</span>
        </p>
      )}

      <div className="mt-auto flex items-center justify-between gap-2 border-t border-line pt-2">
        <span className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
          <Star size={11} />
          {teacher.reviews_count} отзывов
        </span>
        <span className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan">
          Карточка
          <ArrowRight size={12} />
        </span>
      </div>
    </div>
  );
}

interface SubjectDetailLevelProps {
  data: GroupSubjectDetail | null;
  loading: boolean;
}

/** Уровень 4: предмет в контексте группы — преподаватели, материалы, спойлеры. */
export default function SubjectDetailLevel({ data, loading }: SubjectDetailLevelProps) {
  if (loading && !data) {
    return (
      <div className="mt-6 grid gap-3 sm:grid-cols-2">
        {Array.from({ length: 4 }, (_, index) => (
          <div key={index} className="tech-panel space-y-2 p-4">
            <SkeletonLine className="w-2/3" />
            <SkeletonLine className="w-1/2" />
          </div>
        ))}
      </div>
    );
  }

  if (!data) {
    return (
      <div className="tech-panel mt-6 border-dashed p-8 text-center">
        <p className="text-sm font-semibold text-ink">Предмет не найден</p>
        <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
          Возможно, предмет больше не читается этой группе. Вернитесь к списку предметов.
        </p>
      </div>
    );
  }

  const { group, subject, group_teachers: groupTeachers, institute_teachers: instituteTeachers } =
    data;
  const hiddenCount = instituteTeachers.length;

  return (
    <section className="mt-6" aria-label="Предмет в контексте группы">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-3">
        <div className="min-w-0">
          <p className="tech-kicker">Предмет · {group.code}</p>
          <h2 className="mt-2 text-xl font-bold tracking-tight text-ink sm:text-2xl">
            {subject.canonical_name}
          </h2>
          <p className="mt-1 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            {groupMetaLine(group)}
            {subject.aliases.length > 0 ? ` · ${subject.aliases.slice(0, 2).join(", ")}` : ""}
          </p>
        </div>
        <FavoriteStar
          entityType="subject"
          entityId={subject.id}
          label={subject.canonical_name}
          variant="chip"
        />
      </div>

      <h3 className="mt-5 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
        Преподаватели вашей группы
      </h3>

      {groupTeachers.length === 0 ? (
        <div className="tech-panel mt-2 border-dashed p-5 text-center">
          <Users size={18} className="mx-auto text-ink-dim" />
          <p className="mt-2 text-sm font-semibold text-ink">Преподаватели не указаны</p>
          <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-ink-muted">
            В расписании у этих занятий нет фамилий (физкультура, военная подготовка, языки).
          </p>
        </div>
      ) : (
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          {groupTeachers.map((teacher) => (
            <TeacherTile key={teacher.id} teacher={teacher} />
          ))}
        </div>
      )}

      {hiddenCount > 0 && (
        <details className="tech-panel mt-3 p-4">
          <summary className="cursor-pointer list-none font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:text-cyan">
            <span className="inline-flex items-center gap-1.5">
              <ChevronRight size={12} />
              Ещё {hiddenCount} преподавателей этого предмета в институте
            </span>
          </summary>
          <ul className="mt-3 divide-y divide-line">
            {instituteTeachers.map((teacher) => (
              <li
                key={teacher.id}
                className="flex flex-wrap items-center justify-between gap-2 py-2"
              >
                <Link
                  to={`/teachers/${teacher.id}`}
                  className="flex min-w-0 items-center gap-2 text-xs text-ink-muted transition-colors hover:text-cyan"
                >
                  <span className="min-w-0 truncate normal-case">{teacher.full_name}</span>
                  {teacher.department_code && (
                    <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                      каф. {teacher.department_code}
                    </span>
                  )}
                </Link>
                <span className="flex shrink-0 items-center gap-2">
                  <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                    {teacher.reviews_count} отзывов
                  </span>
                  <FavoriteStar
                    entityType="teacher"
                    entityId={teacher.id}
                    label={teacher.full_name}
                    size={13}
                  />
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}

      <h3 className="mt-6 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
        Материалы
      </h3>

      {data.relevant_materials.length === 0 ? (
        <div className="tech-panel mt-2 border-dashed p-6 text-center">
          <FileText size={18} className="mx-auto text-ink-dim" />
          <p className="mt-2 text-sm font-semibold text-ink">Материалов пока нет</p>
          <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-ink-muted">
            Загрузите первый конспект или методичку — материал появится здесь и в ИИ-поиске.
          </p>
          <Link to="/upload" className="tech-btn-primary mt-3 text-xs">
            <Plus size={13} />
            Загрузить первый материал
          </Link>
        </div>
      ) : (
        <div className="mt-2 grid gap-2">
          {data.relevant_materials.map((material) => {
            const type = materialTypeMeta(material.type);
            const description = formatMaterialDescription(material.description);
            return (
              <div key={material.id} className="tech-card relative flex items-start gap-3 p-3.5">
                <Link
                  to={`/m/${material.id}`}
                  aria-label={`Открыть материал «${material.title}»`}
                  className="absolute inset-0 rounded-[3px]"
                />
                <span className="grid h-9 w-9 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan">
                  <FileText size={15} />
                </span>
                <div className="min-w-0 flex-1 pr-9">
                  <p className="line-clamp-2 text-sm font-semibold leading-snug text-ink">
                    {material.title || "Без названия"}
                  </p>
                  {description && (
                    <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-ink-muted">
                      {description}
                    </p>
                  )}
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    <span className={`tech-badge ${type.badge}`}>{type.label}</span>
                    {material.course ? (
                      <span className="tech-badge border-line text-ink-dim">
                        Курс {material.course}
                      </span>
                    ) : null}
                    {material.created_at && (
                      <span className="tech-badge border-line text-ink-dim">
                        {formatDate(material.created_at)}
                      </span>
                    )}
                  </div>
                </div>
                <span className="absolute right-2 top-2 z-10">
                  <FavoriteStar
                    entityType="material"
                    entityId={material.id}
                    label={material.title}
                  />
                </span>
              </div>
            );
          })}
        </div>
      )}

      {data.other_materials_count > 0 && (
        <details className="tech-panel mt-3 p-4">
          <summary className="cursor-pointer list-none font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:text-cyan">
            <span className="inline-flex items-center gap-1.5">
              <ChevronRight size={12} />
              Материалы других институтов МАИ ({data.other_materials_count}) — программа может
              отличаться
            </span>
          </summary>
          <ul className="mt-3 space-y-1.5">
            {data.other_materials.map((material) => {
              const type = materialTypeMeta(material.type);
              return (
                <li
                  key={material.id}
                  className="flex flex-wrap items-center justify-between gap-2 border border-line bg-surface-2 px-3 py-2"
                >
                  <Link
                    to={`/m/${material.id}`}
                    className="min-w-0 flex-1 truncate text-xs text-ink-muted transition-colors hover:text-cyan"
                  >
                    {material.title || "Без названия"}
                  </Link>
                  <span className="flex shrink-0 items-center gap-2">
                    <span className={`tech-badge ${type.badge}`}>{type.label}</span>
                    <FavoriteStar
                      entityType="material"
                      entityId={material.id}
                      label={material.title}
                      size={13}
                    />
                  </span>
                </li>
              );
            })}
          </ul>
        </details>
      )}

    </section>
  );
}
