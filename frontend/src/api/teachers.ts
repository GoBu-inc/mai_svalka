/**
 * Методы API для преподавателей, карточек, материалов преподавателя и отзывов.
 */
import { request, toQuery } from "./client";
import { requestWithPow } from "../lib/pow";
import type {
  TeacherCard,
  TeacherListPage,
  TeacherMaterialsPage,
  TeacherMaterialsQuery,
  TeacherQuery,
  TeacherReview,
  TeacherReviewInput,
} from "./types";

export function getTeacherCard(
  id: number | string,
  params: { subject_id?: number | string | null } = {},
  signal?: AbortSignal,
): Promise<TeacherCard> {
  return request<TeacherCard>(`/tree/teachers/${id}/card${toQuery({ ...params })}`, { signal });
}

export function getTeacherMaterials(
  id: number | string,
  params: TeacherMaterialsQuery = {},
  signal?: AbortSignal,
): Promise<TeacherMaterialsPage> {
  return request<TeacherMaterialsPage>(
    `/tree/teachers/${id}/materials${toQuery({ ...params })}`,
    { signal },
  );
}

export function getTeacherList(
  params: TeacherQuery = {},
  signal?: AbortSignal,
): Promise<TeacherListPage> {
  return request<TeacherListPage>(`/teachers${toQuery({ ...params })}`, { signal });
}

export function createTeacherReview(
  teacherId: number | string,
  data: TeacherReviewInput,
  signal?: AbortSignal,
): Promise<TeacherReview> {
  return requestWithPow<TeacherReview>(`/teachers/${teacherId}/reviews`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rating: data.rating, text: data.text }),
    signal,
  });
}
