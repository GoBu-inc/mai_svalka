import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  FileText,
  GraduationCap,
  PencilLine,
  RotateCcw,
  Star,
  Users,
} from "lucide-react";
import {
  getFavorites,
  getGroupSubjects,
  isAbortError,
  type FavoritesPayload,
  type GroupSubjectsResponse,
} from "../api";
import { useProfile } from "../context/ProfileContext";
import { SkeletonLine } from "../components/Skeleton";
import FavoriteStar from "../components/FavoriteStar";
import LessonTypeBadges, { groupMetaLine } from "../components/tree/LessonTypeBadges";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { cleanMaterialTitle, formatDate, materialTypeMeta } from "../lib/labels";
import { usePageTitle } from "../lib/usePageTitle";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

type FavTab = "teachers" | "subjects" | "groups" | "materials";

const VALID_FAV_TABS = new Set<FavTab>(["teachers", "subjects", "groups", "materials"]);

const EMPTY_FAVORITES: FavoritesPayload = {
  groups: [],
  subjects: [],
  teachers: [],
  materials: [],
};

function surname(fullName: string): string {
  return (fullName ?? "").trim().split(/\s+/)[0] || fullName;
}

/** Кабинет: «Моя учёба» + «Избранное» (Фаза 7B). */
export default function ProfilePage() {
  usePageTitle("Кабинет");
  const [searchParams, setSearchParams] = useSearchParams();
  const { profile, loading, hasProfile, openOnboarding, resetProfile, favorites } = useProfile();

  const [subjects, setSubjects] = useState<GroupSubjectsResponse | null>(null);
  const [loadingSubjects, setLoadingSubjects] = useState(false);
  const [subjectsError, setSubjectsError] = useState<string | null>(null);
  const [subjectsReload, setSubjectsReload] = useState(0);
  const [favoritesData, setFavoritesData] = useState<FavoritesPayload>(EMPTY_FAVORITES);
  const [loadingFavorites, setLoadingFavorites] = useState(true);
  const [favoritesError, setFavoritesError] = useState<string | null>(null);
  const [favoritesReload, setFavoritesReload] = useState(0);

  const rawTab = searchParams.get("tab") ?? "";
  const tab: FavTab = VALID_FAV_TABS.has(rawTab as FavTab) ? (rawTab as FavTab) : "teachers";

  const handleTabChange = (next: string) => {
    if (!VALID_FAV_TABS.has(next as FavTab)) return;
    setSearchParams(
      (prev) => {
        const params = new URLSearchParams(prev);
        if (next === "teachers") params.delete("tab");
        else params.set("tab", next);
        return params;
      },
      { replace: false },
    );
  };

  const groupId = profile?.group?.id ?? null;

  // Предметы этого семестра — сразу, как только выбрана группа.
  useEffect(() => {
    if (!groupId) {
      setSubjects(null);
      return;
    }
    const controller = new AbortController();
    setLoadingSubjects(true);
    setSubjectsError(null);
    getGroupSubjects(groupId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setSubjects(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setSubjects(null);
        setSubjectsError(toRussianErrorMessage(requestError, "generic"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSubjects(false);
      });
    return () => controller.abort();
  }, [groupId, subjectsReload]);

  // Любое изменение избранного (в т.ч. звезда с другой страницы) → перечитываем карточки.
  const favoritesKey = useMemo(
    () => favorites.map((item) => `${item.entity_type}:${item.entity_id}`).join(","),
    [favorites],
  );

  useEffect(() => {
    const controller = new AbortController();
    setLoadingFavorites(true);
    setFavoritesError(null);
    getFavorites(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setFavoritesData(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setFavoritesData(EMPTY_FAVORITES);
        setFavoritesError(toRussianErrorMessage(requestError, "generic"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingFavorites(false);
      });
    return () => controller.abort();
  }, [favoritesKey, favoritesReload]);

  const tabs = [
    { id: "teachers" as FavTab, label: "Преподаватели", count: favoritesData.teachers.length },
    { id: "subjects" as FavTab, label: "Предметы", count: favoritesData.subjects.length },
    { id: "groups" as FavTab, label: "Группы", count: favoritesData.groups.length },
    { id: "materials" as FavTab, label: "Материалы", count: favoritesData.materials.length },
  ];
  const favoritesTotal = tabs.reduce((sum, item) => sum + item.count, 0);

  const treeHref = profile?.group
    ? `/tree?institute_id=${profile.group.institute_id ?? ""}&course=${profile.group.course}&group_id=${profile.group.id}`
    : profile?.institute
      ? `/tree?institute_id=${profile.institute.id}${profile.course ? `&course=${profile.course}` : ""}`
      : "/tree";

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">07 / ЛИЧНЫЙ КАБИНЕТ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Моя учёба и избранное
          </h1>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-muted">
          анонимно · в избранном {favoritesTotal}
        </p>
      </div>

      {/* Блок 1 — Моя учёба */}
      <section className="tech-panel mt-6 p-5" aria-label="Моя учёба">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="tech-kicker">Моя учёба</p>
            <h2 className="mt-2 text-lg font-bold text-ink">
              {profile?.group
                ? profile.group.code
                : profile?.institute
                  ? `${profile.institute.short_name || `И${profile.institute.number}`} · ${profile.course ?? "—"} курс`
                  : "Профиль не задан"}
            </h2>
            {profile?.group && (
              <p className="mt-1 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                {groupMetaLine(profile.group)} · предметов в семестре:{" "}
                {subjects?.subjects.length ?? "…"}
              </p>
            )}
            {!profile?.group && profile?.institute && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                {profile.institute.name}. Выберите группу — покажем предметы и преподавателей.
              </p>
            )}
            {!hasProfile && !loading && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Полностью анонимно: без логина и пароля. Нужно для дерева, избранного и
                подсказок ИИ.
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Пока профиль не задан, дублировать «Выбрать группу» кнопкой «Изменить» не нужно. */}
            {hasProfile && (
              <button type="button" onClick={openOnboarding} className="tech-btn-ghost text-xs">
                <PencilLine size={13} />
                Изменить
              </button>
            )}
            {hasProfile && (
              <button
                type="button"
                onClick={() => void resetProfile()}
                className="tech-btn-ghost text-xs"
              >
                <RotateCcw size={13} />
                Сбросить
              </button>
            )}
            <Link to={treeHref} className="tech-btn-primary text-xs">
              <GraduationCap size={13} />
              В дерево МАИ
            </Link>
          </div>
        </div>

        {profile?.group && (
          <div className="mt-5">
            <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
              Предметы этого семестра
            </p>

            {loadingSubjects && !subjects && (
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                {Array.from({ length: 4 }, (_, index) => (
                  <div key={index} className="tech-panel space-y-2 p-3">
                    <SkeletonLine className="w-3/4" />
                    <SkeletonLine className="w-1/2" />
                  </div>
                ))}
              </div>
            )}

            {!loadingSubjects && subjectsError && (
              <div role="alert" className="mt-3 border border-signal-red/40 bg-signal-red/5 p-4">
                <p className="text-xs text-signal-red">{subjectsError}</p>
                <button
                  type="button"
                  onClick={() => setSubjectsReload((v) => v + 1)}
                  className="tech-btn-ghost mt-2 min-h-[40px] text-xs"
                >
                  Повторить
                </button>
              </div>
            )}

            {!loadingSubjects && !subjectsError && subjects && subjects.subjects.length === 0 && (
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                В расписании этой группы пока нет предметов.
              </p>
            )}

            {subjects && subjects.subjects.length > 0 && (
              <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                {subjects.subjects.map((subject) => {
                  const names = subject.teachers.map((teacher) => surname(teacher.full_name));
                  const href = `/tree?institute_id=${profile.group?.institute_id ?? ""}&course=${
                    profile.group?.course ?? ""
                  }&group_id=${profile.group?.id ?? ""}&subject_id=${subject.subject_id}`;
                  return (
                    <div
                      key={subject.subject_id}
                      className="tech-card relative flex flex-col gap-2 p-3.5"
                    >
                      <Link
                        to={href}
                        aria-label={`Открыть предмет «${subject.canonical_name}»`}
                        className="absolute inset-0 rounded-[3px]"
                      />
                      <p className="pr-9 text-sm font-semibold leading-snug text-ink">
                        {subject.canonical_name}
                      </p>
                      <span className="absolute right-2 top-2 z-10">
                        <FavoriteStar
                          entityType="subject"
                          entityId={subject.subject_id}
                          label={subject.canonical_name}
                          size={13}
                        />
                      </span>
                      <LessonTypeBadges types={subject.lesson_types} />
                      {names.length > 0 && (
                        <p className="text-[11px] leading-relaxed text-ink-muted">
                          {names.slice(0, 2).join(", ")}
                          {names.length > 2 ? ` +${names.length - 2}` : ""}
                        </p>
                      )}
                      <div className="mt-auto flex items-center justify-between border-t border-line pt-2">
                        <span className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                          <FileText size={11} />
                          {subject.materials_count}
                        </span>
                        <span className="inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.06em] text-cyan">
                          Открыть
                          <ArrowRight size={11} />
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {!profile?.group && hasProfile && (
          <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-line pt-4">
            <Link to={treeHref} className="tech-btn-ghost text-xs">
              <GraduationCap size={13} />
              Открыть мой институт в дереве
            </Link>
            <button type="button" onClick={openOnboarding} className="tech-btn-primary text-xs">
              Выбрать группу
            </button>
          </div>
        )}

        {!hasProfile && !loading && (
          <div className="mt-5 border-t border-line pt-4">
            <button type="button" onClick={openOnboarding} className="tech-btn-primary text-xs">
              <GraduationCap size={13} />
              Выбрать группу
            </button>
          </div>
        )}

      </section>

      {/* Блок 2 — Избранное */}
      <section className="mt-8" aria-label="Избранное">
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-3">
          <div>
            <p className="tech-kicker">Избранное</p>
            <h2 className="mt-2 text-lg font-bold text-ink">Сохранённое</h2>
          </div>
          <p className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            <Star size={11} className="text-signal-amber" />
            всего: {favoritesTotal}
          </p>
        </div>

        <Tabs
          value={tab}
          onValueChange={handleTabChange}
          className="mt-3"
        >
          <TabsList aria-label="Разделы избранного">
            {tabs.map((item) => (
              <TabsTrigger key={item.id} value={item.id} className="min-h-[36px]">
                {item.label}
                <span className="text-ink-dim">{item.count}</span>
              </TabsTrigger>
            ))}
          </TabsList>

          {loadingFavorites && favoritesTotal === 0 && (
            <div className="mt-3 grid gap-2 sm:grid-cols-2">
              {Array.from({ length: 2 }, (_, index) => (
                <div key={index} className="tech-panel space-y-2 p-4">
                  <SkeletonLine className="w-2/3" />
                  <SkeletonLine className="w-1/3" />
                </div>
              ))}
            </div>
          )}

          {!loadingFavorites && favoritesError && (
            <div role="alert" className="mt-3 tech-panel border-signal-red/40 bg-signal-red/5 p-6 text-center">
              <p className="text-sm font-semibold text-ink">Не удалось загрузить избранное</p>
              <p className="mt-1 text-xs text-ink-muted">{favoritesError}</p>
              <button
                type="button"
                onClick={() => setFavoritesReload((v) => v + 1)}
                className="tech-btn-ghost mt-3 min-h-[40px] text-xs"
              >
                Повторить
              </button>
            </div>
          )}

          {!loadingFavorites && !favoritesError && favoritesTotal === 0 && (
            <div className="mt-3 tech-panel border-dashed p-8 text-center">
              <Star size={20} className="mx-auto text-ink-dim" />
              <p className="mt-3 text-sm font-semibold text-ink">Пока ничего не сохранено</p>
              <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
                Нажмите ★ у преподавателя, предмета, группы или материала — они появятся здесь.
              </p>
              <Link to="/tree" className="tech-btn-primary mt-4 text-xs">
                Открыть дерево МАИ
                <ArrowRight size={13} />
              </Link>
            </div>
          )}

          <TabsContent value="teachers">
            {favoritesData.teachers.length > 0 ? (
              <div className="grid gap-2 sm:grid-cols-2">
                {favoritesData.teachers.map((teacher) => (
                  <div key={teacher.id} className="tech-card relative flex flex-col gap-2 p-3.5">
                    <Link
                      to={`/teachers/${teacher.id}`}
                      aria-label={`Открыть карточку «${teacher.full_name}»`}
                      className="absolute inset-0 rounded-[3px]"
                    />
                    <p className="pr-9 text-sm font-semibold leading-snug text-ink">
                      {teacher.full_name}
                    </p>
                    <span className="absolute right-2 top-2 z-10">
                      <FavoriteStar
                        entityType="teacher"
                        entityId={teacher.id}
                        label={teacher.full_name}
                        size={13}
                      />
                    </span>
                    <div className="mt-auto flex items-center justify-between border-t border-line pt-2">
                      {teacher.department_code ? (
                        <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                          каф. {teacher.department_code}
                        </span>
                      ) : (
                        <span />
                      )}
                      <span className="inline-flex items-center gap-1.5 text-[10px] text-ink-muted">
                        <Users size={11} />
                        {teacher.reviews_count}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              favoritesTotal > 0 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  В этом разделе пока пусто — выберите другой раздел.
                </p>
              )
            )}
          </TabsContent>

          <TabsContent value="subjects">
            {favoritesData.subjects.length > 0 ? (
              <div className="grid gap-2 sm:grid-cols-2">
                {favoritesData.subjects.map((subject) => (
                  <div key={subject.id} className="tech-card relative flex flex-col gap-2 p-3.5">
                    <Link
                      to={`/library?subject_id=${subject.id}`}
                      aria-label={`Материалы предмета «${subject.canonical_name}»`}
                      className="absolute inset-0 rounded-[3px]"
                    />
                    <p className="pr-9 text-sm font-semibold leading-snug text-ink">
                      {subject.canonical_name}
                    </p>
                    <span className="absolute right-2 top-2 z-10">
                      <FavoriteStar
                        entityType="subject"
                        entityId={subject.id}
                        label={subject.canonical_name}
                        size={13}
                      />
                    </span>
                    <span className="mt-auto inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.06em] text-cyan">
                      <FileText size={11} />
                      материалы предмета
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              favoritesTotal > 0 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  В этом разделе пока пусто — выберите другой раздел.
                </p>
              )
            )}
          </TabsContent>

          <TabsContent value="groups">
            {favoritesData.groups.length > 0 ? (
              <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                {favoritesData.groups.map((group) => (
                  <div key={group.id} className="tech-card relative flex flex-col gap-2 p-3.5">
                    <Link
                      to={`/tree?institute_id=${group.institute_id ?? ""}&course=${group.course}&group_id=${group.id}`}
                      aria-label={`Открыть предметы группы ${group.code}`}
                      className="absolute inset-0 rounded-[3px]"
                    />
                    <p className="pr-9 font-mono text-sm font-semibold text-ink">{group.code}</p>
                    <span className="absolute right-2 top-2 z-10">
                      <FavoriteStar
                        entityType="group"
                        entityId={group.id}
                        label={group.code}
                        size={13}
                      />
                    </span>
                    <span className="font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                      {groupMetaLine(group)}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              favoritesTotal > 0 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  В этом разделе пока пусто — выберите другой раздел.
                </p>
              )
            )}
          </TabsContent>

          <TabsContent value="materials">
            {favoritesData.materials.length > 0 ? (
              <div className="grid gap-2">
                {favoritesData.materials.map((material) => {
                  const type = materialTypeMeta(material.type);
                  const title = cleanMaterialTitle(material.title);
                  return (
                    <div
                      key={material.id}
                      className="tech-card relative flex items-start gap-3 p-3.5"
                    >
                      <Link
                        to={`/m/${material.id}`}
                        aria-label={`Открыть материал «${title}»`}
                        className="absolute inset-0 rounded-[3px]"
                      />
                      <span className="grid h-9 w-9 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan">
                        <FileText size={15} />
                      </span>
                      <div className="min-w-0 flex-1 pr-9">
                        <p className="line-clamp-2 text-sm font-semibold leading-snug text-ink">
                          {title}
                        </p>
                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          <span className={`tech-badge ${type.badge}`}>{type.label}</span>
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
                          label={title}
                          size={13}
                        />
                      </span>
                    </div>
                  );
                })}
              </div>
            ) : (
              favoritesTotal > 0 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  В этом разделе пока пусто — выберите другой раздел.
                </p>
              )
            )}
          </TabsContent>
        </Tabs>
      </section>

    </div>
  );
}
