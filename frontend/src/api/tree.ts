/**
 * Методы API для справочников, статистики, дерева знаний и структуры МАИ.
 */
import { request, requestWithTotal, toQuery } from "./client";
import type {
  DirectoryTeachersPage,
  DirectoryTeachersQuery,
  GroupSubjectDetail,
  GroupSubjectsResponse,
  Institute,
  Stats,
  StructureGroupsQuery,
  StructureInstitute,
  StudyGroupPage,
  Subject,
  SubjectQuery,
  TreeInstitute,
  TreeSubject,
  TreeSubjectSort,
  TreeSubjectTeachersQuery,
  TreeTeacher,
} from "./types";

export function getStats(signal?: AbortSignal): Promise<Stats> {
  return request<Stats>("/stats", { signal });
}

export function getInstitutes(signal?: AbortSignal): Promise<Institute[]> {
  return request<Institute[]>("/directory/institutes", { signal });
}

export function getSubjects(params: SubjectQuery = {}, signal?: AbortSignal): Promise<Subject[]> {
  return request<Subject[]>(`/directory/subjects${toQuery({ ...params })}`, { signal });
}

export function getSubjectsPage(
  params: SubjectQuery = {},
  signal?: AbortSignal,
): Promise<{ items: Subject[]; total: number | null }> {
  return requestWithTotal<Subject[]>(`/directory/subjects${toQuery({ ...params })}`, {
    signal,
  }).then(({ data, total }) => ({ items: data, total }));
}

export function getDirectoryTeachers(
  params: DirectoryTeachersQuery = {},
  signal?: AbortSignal,
): Promise<DirectoryTeachersPage> {
  return request<DirectoryTeachersPage>(`/directory/teachers${toQuery({ ...params })}`, { signal });
}

export function getTreeInstitutes(signal?: AbortSignal): Promise<TreeInstitute[]> {
  return request<TreeInstitute[]>("/tree/institutes", { signal });
}

export function getTreeSubjects(
  instituteId: number | string,
  signal?: AbortSignal,
  params: { q?: string; sort?: TreeSubjectSort } = {},
): Promise<TreeSubject[]> {
  return request<TreeSubject[]>(
    `/tree/institutes/${instituteId}/subjects${toQuery({ ...params })}`,
    { signal },
  );
}

export function getTreeSubjectTeachers(
  subjectId: number | string,
  params: TreeSubjectTeachersQuery = {},
  signal?: AbortSignal,
): Promise<{ items: TreeTeacher[]; total: number | null }> {
  return requestWithTotal<TreeTeacher[]>(
    `/tree/subjects/${subjectId}/teachers${toQuery({ ...params })}`,
    { signal },
  ).then(({ data, total }) => ({ items: data, total }));
}

export function getStructureInstitutes(signal?: AbortSignal): Promise<StructureInstitute[]> {
  return request<StructureInstitute[]>("/structure/institutes", { signal });
}

export function getStructureGroups(
  params: StructureGroupsQuery = {},
  signal?: AbortSignal,
): Promise<StudyGroupPage> {
  return request<StudyGroupPage>(`/structure/groups${toQuery({ ...params })}`, { signal });
}

export function getGroupSubjects(
  groupId: number | string,
  signal?: AbortSignal,
): Promise<GroupSubjectsResponse> {
  return request<GroupSubjectsResponse>(`/structure/groups/${groupId}/subjects`, { signal });
}

export function getGroupSubject(
  groupId: number | string,
  subjectId: number | string,
  signal?: AbortSignal,
): Promise<GroupSubjectDetail> {
  return request<GroupSubjectDetail>(
    `/structure/groups/${groupId}/subjects/${subjectId}`,
    { signal },
  );
}
