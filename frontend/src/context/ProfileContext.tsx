import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  addFavorite,
  authTelegramWebApp,
  getMyProfile,
  isAbortError,
  removeFavorite,
  resetProfileRemote,
  saveProfileGroup,
  saveProfileManual,
  type FavoriteEntityType,
  type FavoriteRef,
  type Profile,
} from "../api";
import { getTmaInitData, initTelegramWebApp } from "../lib/telegramWebApp";
import { useToast } from "../components/ToastProvider";

/** Флаг «шторку уже показали/закрыли» — больше не навязываемся (Фаза 7B). */
const ONBOARDING_KEY = "mai_onboarding_dismissed";

const EMPTY_PROFILE: Profile = { institute: null, group: null, course: null, favorites: [] };

function favoriteKey(entityType: string, entityId: number): string {
  return `${entityType}:${entityId}`;
}

function favoriteKeysHas(
  favorites: FavoriteRef[],
  entityType: string,
  entityId: number,
): boolean {
  const key = favoriteKey(entityType, entityId);
  return favorites.some((item) => favoriteKey(item.entity_type, item.entity_id) === key);
}

/** Подпись профиля для шапки: группа важнее ручного выбора института+курса. */
export function profileLabelOf(profile: Profile | null): string {
  if (!profile) return "Выбрать группу";
  if (profile.group) {
    return `${profile.group.code} · ${profile.group.course} курс`;
  }
  if (profile.institute) {
    const code = profile.institute.short_name || `И${profile.institute.number}`;
    return profile.course ? `${code} · ${profile.course} курс` : code;
  }
  return "Выбрать группу";
}

export interface ProfileContextValue {
  profile: Profile | null;
  loading: boolean;
  error: string | null;
  /** `true`, если задана группа ИЛИ институт+курс. */
  hasProfile: boolean;
  /** Готовая подпись для чипа в шапке. */
  profileLabel: string;
  onboardingOpen: boolean;
  openOnboarding: () => void;
  /** `dismiss = true` — запомнить отказ в `localStorage`. */
  closeOnboarding: (dismiss?: boolean) => void;
  favorites: FavoriteRef[];
  favoritesCount: number;
  isFavorite: (entityType: FavoriteEntityType, entityId: number) => boolean;
  /** Оптимистичное переключение с откатом при ошибке сети/API. */
  toggleFavorite: (entityType: FavoriteEntityType, entityId: number) => Promise<void>;
  saveGroupProfile: (groupId: number) => Promise<void>;
  saveManualProfile: (instituteId: number, course: number) => Promise<void>;
  resetProfile: () => Promise<void>;
  refreshProfile: () => Promise<void>;
  /** Перечитать ссылки избранного из профиля. */
  refreshFavorites: () => Promise<void>;
}

const ProfileContext = createContext<ProfileContextValue | null>(null);

/** Хук профиля: используется шапкой, шторкой, деревом и кабинетом. */
export function useProfile(): ProfileContextValue {
  const value = useContext(ProfileContext);
  if (value === null) {
    throw new Error("useProfile должен вызываться внутри <ProfileProvider>");
  }
  return value;
}

export default function ProfileProvider({ children }: { children: ReactNode }) {
  const toast = useToast();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [favorites, setFavorites] = useState<FavoriteRef[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const autoOpenedRef = useRef(false);

  const applyProfile = useCallback((next: Profile) => {
    setProfile(next);
    setFavorites(next.favorites ?? []);
    setError(null);
  }, []);

  // Один запрос на старте: в Telegram Mini App сначала синхронизируем cookie `anon_token`.
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    const load = async () => {
      const initData = getTmaInitData();
      if (initData) {
        initTelegramWebApp();
        try {
          await authTelegramWebApp(initData, controller.signal);
        } catch (authError) {
          if (isAbortError(authError)) return;
          // Не блокируем чтение профиля, если TMA-синк недоступен.
        }
      }
      if (controller.signal.aborted) return;
      const data = await getMyProfile(controller.signal);
      if (!controller.signal.aborted) applyProfile(data);
    };
    load()
      .catch((requestError) => {
        if (isAbortError(requestError) || controller.signal.aborted) return;
        setError(
          requestError instanceof Error ? requestError.message : "Профиль недоступен",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [applyProfile]);

  const refreshProfile = useCallback(async () => {
    setLoading(true);
    try {
      applyProfile(await getMyProfile());
    } catch (requestError) {
      if (!isAbortError(requestError)) {
        setError(
          requestError instanceof Error ? requestError.message : "Профиль недоступен",
        );
      }
    } finally {
      setLoading(false);
    }
  }, [applyProfile]);

  // Шторка при первом визите: не авто-открываем, если GET /me/profile завершился ошибкой (W4-03 P3-08).
  useEffect(() => {
    if (loading || error !== null || autoOpenedRef.current) return;
    autoOpenedRef.current = true;
    const hasProfile = Boolean(profile?.group || profile?.institute);
    let dismissed = false;
    try {
      dismissed = window.localStorage.getItem(ONBOARDING_KEY) === "1";
    } catch {
      dismissed = false;
    }
    if (!hasProfile && !dismissed) setOnboardingOpen(true);
  }, [loading, error, profile]);

  const closeOnboarding = useCallback((dismiss = false) => {
    setOnboardingOpen(false);
    if (dismiss) {
      try {
        window.localStorage.setItem(ONBOARDING_KEY, "1");
      } catch {
        // Приватный режим — просто не запомним отказ.
      }
    }
  }, []);

  const openOnboarding = useCallback(() => setOnboardingOpen(true), []);

  const isFavorite = useCallback(
    (entityType: FavoriteEntityType, entityId: number) =>
      favoriteKeysHas(favorites, entityType, entityId),
    [favorites],
  );

  const toggleFavorite = useCallback(
    async (entityType: FavoriteEntityType, entityId: number) => {
      const wasFavorite = favoriteKeysHas(favorites, entityType, entityId);
      const sameKey = (item: FavoriteRef) =>
        item.entity_type === entityType && item.entity_id === entityId;

      // Оптимистичное изменение: UI реагирует мгновенно.
      setFavorites((prev) =>
        wasFavorite
          ? prev.filter((item) => !sameKey(item))
          : [{ entity_type: entityType, entity_id: entityId, created_at: null }, ...prev],
      );

      try {
        if (wasFavorite) await removeFavorite(entityType, entityId);
        else await addFavorite(entityType, entityId);
      } catch (requestError) {
        // Откат: состояние возвращается ровно к прежнему набору.
        setFavorites((prev) => {
          if (wasFavorite) {
            if (prev.some(sameKey)) return prev;
            return [
              { entity_type: entityType, entity_id: entityId, created_at: null },
              ...prev,
            ];
          }
          return prev.filter((item) => !sameKey(item));
        });
        toast.error(
          requestError instanceof Error
            ? requestError.message
            : "Не удалось обновить избранное",
        );
      }
    },
    [favorites, toast],
  );

  const saveGroupProfile = useCallback(
    async (groupId: number) => {
      try {
        const data = await saveProfileGroup(groupId);
        applyProfile(data);
        setOnboardingOpen(false);
        toast.success(
          data.group ? `Группа ${data.group.code} сохранена` : "Группа сохранена",
        );
      } catch (requestError) {
        toast.error(
          requestError instanceof Error
            ? requestError.message
            : "Не удалось сохранить группу",
        );
      }
    },
    [applyProfile, toast],
  );

  const saveManualProfile = useCallback(
    async (instituteId: number, course: number) => {
      try {
        const data = await saveProfileManual(instituteId, course);
        applyProfile(data);
        setOnboardingOpen(false);
        toast.success("Профиль сохранён");
      } catch (requestError) {
        toast.error(
          requestError instanceof Error
            ? requestError.message
            : "Не удалось сохранить профиль",
        );
      }
    },
    [applyProfile, toast],
  );

  const resetProfile = useCallback(async () => {
    try {
      await resetProfileRemote();
      // Избранное не трогаем: сброс профиля его не удаляет.
      setProfile((prev) => ({ ...EMPTY_PROFILE, favorites: prev?.favorites ?? [] }));
      toast.info("Профиль сброшен");
    } catch (requestError) {
      toast.error(
        requestError instanceof Error ? requestError.message : "Не удалось сбросить профиль",
      );
    }
  }, [toast]);

  const refreshFavorites = useCallback(async () => {
    try {
      const data = await getMyProfile();
      setFavorites(data.favorites ?? []);
    } catch {
      // тихо: избранное обновится при следующем открытии кабинета
    }
  }, []);

  const hasProfile = Boolean(profile?.group || profile?.institute);

  const value = useMemo<ProfileContextValue>(
    () => ({
      profile,
      loading,
      error,
      hasProfile,
      profileLabel: profileLabelOf(profile),
      onboardingOpen,
      openOnboarding,
      closeOnboarding,
      favorites,
      favoritesCount: favorites.length,
      isFavorite,
      toggleFavorite,
      saveGroupProfile,
      saveManualProfile,
      resetProfile,
      refreshProfile,
      refreshFavorites,
    }),
    [
      profile,
      loading,
      error,
      hasProfile,
      onboardingOpen,
      openOnboarding,
      closeOnboarding,
      favorites,
      isFavorite,
      toggleFavorite,
      saveGroupProfile,
      saveManualProfile,
      resetProfile,
      refreshProfile,
      refreshFavorites,
    ],
  );

  return <ProfileContext.Provider value={value}>{children}</ProfileContext.Provider>;
}

