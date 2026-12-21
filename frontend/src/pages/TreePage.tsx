import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import {
  getGroupSubject,
  getGroupSubjects,
  getStructureGroups,
  getStructureInstitutes,
  isAbortError,
  type GroupSubjectDetail,
  type GroupSubjectsResponse,
  type StructureInstitute,
  type StudyGroup,
} from "../api";
import { useProfile } from "../context/ProfileContext";
import { useToast } from "../components/ToastProvider";
import { SkeletonLine } from "../components/Skeleton";
import InstitutesLevel from "../components/tree/InstitutesLevel";
import GroupsLevel from "../components/tree/GroupsLevel";
import SubjectsLevel from "../components/tree/SubjectsLevel";
import SubjectDetailLevel from "../components/tree/SubjectDetailLevel";
import TreeBreadcrumbs from "../components/tree/TreeBreadcrumbs";
import { usePageTitle } from "../lib/usePageTitle";

type ParamPatch = Record<string, string | null>;

function toNumber(value: string | null): number | null {
  const parsed = Number(value ?? "");
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

/**
 * Дерево МАИ (Фаза 7B): институт → курс → группа → предмет в контексте группы.
 * Состояние шага хранится в URL (`?institute_id=&course=&group_id=&subject_id=`),
 * поэтому работают кнопка «Назад», перезагрузка и шаринг ссылок.
 */
export default function TreePage() {
  usePageTitle("Дерево МАИ");
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();
  const { profile, saveGroupProfile } = useProfile();

  const instituteId = toNumber(searchParams.get("institute_id"));
  const courseParam = toNumber(searchParams.get("course"));
  const groupId = toNumber(searchParams.get("group_id"));
  const subjectId = toNumber(searchParams.get("subject_id"));

  const [institutes, setInstitutes] = useState<StructureInstitute[]>([]);
  const [loadingInstitutes, setLoadingInstitutes] = useState(true);

  const [groups, setGroups] = useState<StudyGroup[]>([]);
  const [loadingGroups, setLoadingGroups] = useState(false);

  const [groupSubjects, setGroupSubjects] = useState<GroupSubjectsResponse | null>(null);
  const [loadingGroupSubjects, setLoadingGroupSubjects] = useState(false);

  const [detail, setDetail] = useState<GroupSubjectDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const [error, setError] = useState<string | null>(null);

  // Уровень 1 и вкладки курсов уровня 2 живут на одном запросе институтов.
  useEffect(() => {
    const controller = new AbortController();
    setLoadingInstitutes(true);
    getStructureInstitutes(controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setInstitutes(items);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить институты";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingInstitutes(false);
      });
    return () => controller.abort();
  }, [toast]);

  const currentInstitute = useMemo(
    () => institutes.find((item) => item.id === instituteId) ?? null,
    [institutes, instituteId],
  );

  // Курс по умолчанию: из URL, иначе курс пользователя, иначе первый у института.
  const activeCourse = useMemo(() => {
    if (courseParam) return courseParam;
    if (!currentInstitute) return null;
    if (
      profile?.institute?.id === currentInstitute.id &&
      profile.course &&
      currentInstitute.courses.includes(profile.course)
    ) {
      return profile.course;
    }
    return currentInstitute.courses[0] ?? null;
  }, [courseParam, currentInstitute, profile]);

  // Уровень 2: группы выбранного курса.
  useEffect(() => {
    if (!instituteId || groupId || activeCourse === null) {
      setGroups([]);
      return;
    }
    const controller = new AbortController();
    setLoadingGroups(true);
    setError(null);
    getStructureGroups(
      { institute_id: instituteId, course: activeCourse, limit: 300 },
      controller.signal,
    )
      .then((data) => {
        if (!controller.signal.aborted) setGroups(data.items);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить группы";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingGroups(false);
      });
    return () => controller.abort();
  }, [instituteId, groupId, activeCourse, toast]);

  // Уровень 3 и 4: шапка группы (шифр/курс/ступень) + её предметы.
  useEffect(() => {
    if (!groupId) {
      setGroupSubjects(null);
      return;
    }
    const controller = new AbortController();
    setLoadingGroupSubjects(true);
    setError(null);
    getGroupSubjects(groupId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setGroupSubjects(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setGroupSubjects(null);
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить предметы";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingGroupSubjects(false);
      });
    return () => controller.abort();
  }, [groupId, toast]);

  // Уровень 4: предмет в контексте группы.
  useEffect(() => {
    if (!groupId || !subjectId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    setLoadingDetail(true);
    setError(null);
    getGroupSubject(groupId, subjectId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setDetail(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setDetail(null);
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить предмет";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingDetail(false);
      });
    return () => controller.abort();
  }, [groupId, subjectId, toast]);

  const updateParams = useCallback(
    (patch: ParamPatch) => {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        for (const [key, value] of Object.entries(patch)) {
          if (value === null || value === "") next.delete(key);
          else next.set(key, value);
        }
        return next;
      });
    },
    [setSearchParams],
  );

  const openRoot = useCallback(
    () => updateParams({ institute_id: null, course: null, group_id: null, subject_id: null }),
    [updateParams],
  );

  const openInstitute = useCallback(
    (institute: StructureInstitute) =>
      updateParams({
        institute_id: String(institute.id),
        course: null,
        group_id: null,
        subject_id: null,
      }),
    [updateParams],
  );

  const selectCourse = useCallback(
    (course: number) =>
      updateParams({
        institute_id: instituteId ? String(instituteId) : null,
        course: String(course),
        group_id: null,
        subject_id: null,
      }),
    [updateParams, instituteId],
  );

  const openGroup = useCallback(
    (group: StudyGroup) =>
      updateParams({
        institute_id: group.institute_id ? String(group.institute_id) : null,
        course: String(group.course),
        group_id: String(group.id),
        subject_id: null,
      }),
    [updateParams],
  );

  const openSubject = useCallback(
    (id: number) => updateParams({ subject_id: String(id) }),
    [updateParams],
  );

  const group = detail?.group ?? groupSubjects?.group ?? null;
  const subjectName = detail?.subject.canonical_name ?? null;
  const visibleInstitutes = institutes.filter((item) => item.is_active_schedule);
  const groupsSum = visibleInstitutes.reduce((sum, item) => sum + item.groups_count, 0);
  const isMyGroup = Boolean(group && profile?.group?.id === group.id);
  const level: 1 | 2 | 3 | 4 = subjectId && groupId ? 4 : groupId ? 3 : instituteId ? 2 : 1;

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker">01 / ДЕРЕВО МАИ</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Институт → курс → группа → предмет
          </h1>
        </div>
        <p className="font-mono text-[11px] uppercase tracking-[0.12em] text-ink-muted">
          {visibleInstitutes.length > 0 ? visibleInstitutes.length : "…"} институтов ·{" "}
          {groupsSum > 0 ? groupsSum : "…"} групп
        </p>
      </div>

      <TreeBreadcrumbs
        institute={currentInstitute}
        groupCode={group?.code ?? null}
        subjectName={subjectName}
        onRoot={openRoot}
        onInstitute={() =>
          updateParams({
            group_id: null,
            subject_id: null,
            course: courseParam ? String(courseParam) : null,
          })
        }
        onGroup={() => updateParams({ subject_id: null })}
      />

      {error && (
        <div className="tech-panel mt-6 border-signal-red/40 p-4">
          <p className="flex items-start gap-2 text-sm text-signal-red">
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            {error}
          </p>
        </div>
      )}

      {level === 1 && (
        <InstitutesLevel
          institutes={institutes}
          loading={loadingInstitutes}
          profileGroup={profile?.group ?? null}
          onOpenInstitute={openInstitute}
          onOpenGroup={openGroup}
        />
      )}

      {level === 2 && currentInstitute && (
        <GroupsLevel
          institute={currentInstitute}
          groups={groups}
          loading={loadingGroups}
          activeCourse={activeCourse}
          profileGroupId={profile?.group?.id ?? null}
          onSelectCourse={selectCourse}
          onOpenGroup={openGroup}
        />
      )}

      {level === 2 && !currentInstitute && (
        <div className="tech-panel mt-6 p-6">
          {loadingInstitutes ? (
            <div className="space-y-3">
              <SkeletonLine className="w-40" />
              <SkeletonLine className="w-2/3" />
            </div>
          ) : (
            <p className="text-sm text-ink-muted">
              Институт не найден. Вернитесь к списку институтов.
            </p>
          )}
        </div>
      )}

      {level === 3 && (
        <SubjectsLevel
          data={groupSubjects}
          loading={loadingGroupSubjects}
          isMyGroup={isMyGroup}
          onOpenSubject={openSubject}
          onMakeMyGroup={() => {
            if (groupId) void saveGroupProfile(groupId);
          }}
        />
      )}

      {level === 4 && <SubjectDetailLevel data={detail} loading={loadingDetail} />}

    </div>
  );
}

