/**
 * Методы API для анонимного профиля, предпочтений загрузки, избранного и TMA.
 */
import { request } from "./client";
import type {
  FavoriteEntityType,
  FavoriteMutationResult,
  FavoritesPayload,
  Profile,
  UploadPrefs,
} from "./types";

export function getUploadPrefs(signal?: AbortSignal): Promise<UploadPrefs> {
  return request<UploadPrefs>("/me/upload-prefs", { signal });
}

export function saveUploadPrefs(prefs: Partial<UploadPrefs>): Promise<UploadPrefs> {
  return request<UploadPrefs>("/me/upload-prefs", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(prefs),
  });
}

export function resetUploadPrefs(): Promise<{ status: string }> {
  return request<{ status: string }>("/me/upload-prefs", { method: "DELETE" });
}

export function getMyProfile(signal?: AbortSignal): Promise<Profile> {
  return request<Profile>("/me/profile", { signal });
}

export function authTelegramWebApp(
  initData: string,
  signal?: AbortSignal,
): Promise<{ ok: boolean; synced: boolean }> {
  return request<{ ok: boolean; synced: boolean }>("/auth/telegram-webapp", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ init_data: initData }),
    signal,
  });
}

export function saveProfileGroup(groupId: number): Promise<Profile> {
  return request<Profile>("/me/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ group_id: groupId }),
  });
}

export function saveProfileManual(instituteId: number, course: number): Promise<Profile> {
  return request<Profile>("/me/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ institute_id: instituteId, course }),
  });
}

export function resetProfileRemote(): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>("/me/profile", { method: "DELETE" });
}

export function getFavorites(signal?: AbortSignal): Promise<FavoritesPayload> {
  return request<FavoritesPayload>("/me/favorites", { signal });
}

export function addFavorite(
  entityType: FavoriteEntityType,
  entityId: number,
): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>("/me/favorites", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entity_type: entityType, entity_id: entityId }),
  });
}

export function removeFavorite(
  entityType: FavoriteEntityType,
  entityId: number,
): Promise<FavoriteMutationResult> {
  return request<FavoriteMutationResult>(
    `/me/favorites/${entityType}/${entityId}`,
    { method: "DELETE" },
  );
}
