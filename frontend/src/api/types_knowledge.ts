/**
 * Типы дерева знаний, преподавателей, структуры МАИ и профиля/избранного.
 */
import type { TeacherMaterialSort, TeacherSort } from "./types";

export interface Institute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
}

export interface Subject {
  id: number;
  canonical_name: string;
  aliases: string[];
  department_id: number | null;
}

export interface TreeInstitute extends Institute {
  departments_count: number;
  subjects_count: number;
  teachers_count: number;
  materials_count: number;
}

export interface TreeSubject {
  id: number;
  canonical_name: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  teachers_count: number;
  department_teachers_count: number;
  materials_count: number;
}

export interface TreeTeacher {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  institute_number: number | null;
  teaching_style: string | null;
  strictness_score: number | null;
  reviews_count: number;
  materials_count: number;
  has_profile: boolean;
}

export interface TeacherListItem {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  institute_number: number | null;
  academic_degree: string | null;
  teaching_style: string | null;
  strictness_score: number | null;
  reviews_count: number;
  has_profile: boolean;
}

export interface TeacherListPage {
  items: TeacherListItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface TeacherCardData {
  id: number;
  full_name: string;
  aliases?: string[];
  department_code?: string | null;
  institute_number?: number | null;
  academic_degree?: string | null;
  reviews_count?: number;
  has_profile?: boolean;
  materials_count?: number;
}

export interface DirectoryTeacher {
  id: number;
  full_name: string;
  department_code: string | null;
  institute_id: number | null;
  institute_number: number | null;
}

export interface DirectoryTeachersPage {
  items: DirectoryTeacher[];
  total: number;
}

export interface MaterialTab {
  type: string;
  label: string;
  count: number;
}

export interface TeacherReview {
  id: number;
  source_url: string;
  raw_text: string;
  rating: string | number | null;
  review_date: string | null;
  created_at: string | null;
}

export interface TeacherCard {
  id: number;
  full_name: string;
  surname: string;
  aliases: string[];
  department_id: number | null;
  department_code: string | null;
  department_name: string | null;
  institute_id: number | null;
  institute_number: number | null;
  academic_degree: string | null;
  official_url: string | null;
  teaching_style: string | null;
  strictness_score: number | null;
  requirements_summary: string | null;
  exam_tips: string | null;
  reviews_count: number;
  reviews: TeacherReview[];
  tabs: MaterialTab[];
  materials_total: number;
  subject_id: number | null;
  profile_updated_at: string | null;
  subjects: string[];
}

export interface TeacherMaterialItem {
  id: number;
  title: string;
  type: string;
  type_label: string;
  discipline: string;
  course: number | null;
  semester: number | null;
  score: number;
  downloads?: number;
  created_at: string | null;
}

export interface TeacherMaterialsPage {
  items: TeacherMaterialItem[];
  total: number;
  page: number;
  page_size: number;
  tabs: MaterialTab[];
}

export interface StructureInstitute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
  kind: string;
  is_active_schedule: boolean;
  groups_count: number;
  courses: number[];
  subjects_count: number;
  teachers_count: number;
  materials_count: number;
}

export interface StudyGroup {
  id: number;
  code: string;
  institute_id: number | null;
  institute_number: number | null;
  course: number;
  group_no: string;
  level: string;
  form: string | null;
  enrollment_year: number | null;
  track_key: string;
}

export interface StudyGroupPage {
  items: StudyGroup[];
  total: number;
}

export interface GroupTeacherBrief {
  id: number;
  full_name: string;
  department_code: string | null;
  lesson_types: string[];
  reviews_count: number;
  has_profile: boolean;
}

export interface GroupSubjectItem {
  subject_id: number;
  canonical_name: string;
  lesson_types: string[];
  teachers_count: number;
  materials_count: number;
  teachers: GroupTeacherBrief[];
}

export interface GroupSubjectsResponse {
  group: StudyGroup;
  subjects: GroupSubjectItem[];
  teachers_total: number;
}

export interface SubjectTeacher extends GroupTeacherBrief {
  strictness_score: number | null;
  teaching_style: string | null;
  official_url: string | null;
  department_name: string | null;
  institute_number: number | null;
}

export interface MaterialBrief {
  id: number;
  title: string;
  description: string | null;
  type: string | null;
  course: number | null;
  semester: number | null;
  score: number;
  created_at: string | null;
  teacher_id: number | null;
}

export interface GroupSubjectDetail {
  group: StudyGroup;
  subject: { id: number; canonical_name: string; aliases: string[] };
  group_teachers: SubjectTeacher[];
  institute_teachers: SubjectTeacher[];
  relevant_materials: MaterialBrief[];
  other_materials_count: number;
  other_materials: MaterialBrief[];
}

export type FavoriteEntityType = "group" | "subject" | "teacher" | "material";

export interface FavoriteRef {
  entity_type: FavoriteEntityType | string;
  entity_id: number;
  created_at: string | null;
}

export interface ProfileInstitute {
  id: number;
  number: number;
  name: string;
  short_name: string | null;
}

export interface Profile {
  institute: ProfileInstitute | null;
  group: StudyGroup | null;
  course: number | null;
  favorites: FavoriteRef[];
}

export interface FavoriteTeacher {
  id: number;
  full_name: string;
  department_code: string | null;
  reviews_count: number;
  has_profile: boolean;
}

export interface FavoriteSubject {
  id: number;
  canonical_name: string;
}

export interface FavoritesPayload {
  groups: StudyGroup[];
  subjects: FavoriteSubject[];
  teachers: FavoriteTeacher[];
  materials: MaterialBrief[];
}

export interface FavoriteMutationResult {
  ok: boolean;
  created?: boolean | null;
  deleted?: boolean | null;
}

export interface StructureGroupsQuery {
  q?: string;
  institute_id?: number | string | null;
  course?: number | string | null;
  level?: string | null;
  limit?: number;
}

export interface SubjectQuery {
  q?: string;
  department_code?: string;
  institute_id?: number | string | null;
  with_materials?: boolean;
  limit?: number;
  include_id?: number | string | null;
}

export interface DirectoryTeachersQuery {
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  q?: string;
  limit?: number;
}

export interface TeacherQuery {
  q?: string;
  department_code?: string;
  institute_number?: number | string | null;
  institute_id?: number | string | null;
  subject_id?: number | string | null;
  has_profile?: boolean;
  subject?: string;
  sort?: TeacherSort;
  page?: number;
  page_size?: number;
}

export interface TreeSubjectTeachersQuery {
  institute_id?: number | string | null;
  page?: number;
  page_size?: number;
}

export interface TeacherMaterialsQuery {
  type?: string;
  subject_id?: number | string | null;
  sort?: TeacherMaterialSort;
  page?: number;
  page_size?: number;
}
