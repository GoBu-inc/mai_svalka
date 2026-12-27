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
import { useLocation, useNavigate } from "react-router-dom";
import {
  ApiError,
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
import { toRussianErrorMessage } from "../lib/errorMessages";
import {
  clearTmaInitData,
  consumeTmaStartParam,
  getTmaInitData,
  initTelegramWebApp,
  resolveTmaStartRoute,
} from "../lib/telegramWebApp";
import { useToast } from "../components/ToastProvider";

/** Флаг «подсказка о выборе группы скрыта» — не навязываемся повторно. */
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

function readDismissedFlag(): boolean {
  try {
    return typeof window !== "undefined" && window.localStorage.getItem(ONBOARDING_KEY) === "1";
  } catch {
    return false;
  }
}

function writeDismissedFlag(): void {
  try {
    window.localStorage.setItem(ONBOARDING_KEY, "1");
  } catch {
    // Приватный режим — просто не запомним отказ.
  }
}

/** Подпись профиля для шапки: группа важнее ручного выбора института+курса. */
export function profileLabelOf(profile: Profile | null): string {
  if (!profile) return "Выбрать группу";
  if (profile.group) return `${profile.group.code} · ${profile.group.course} курс`;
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
  onboardingBannerVisible: boolean;
  dismissOnboardingBanner: () => void;
  favorites: FavoriteRef[];
  favoritesCount: number;
  isFavorite: (entityType: FavoriteEntityType, entityId: number) => boolean;
  isFavoritePending: (entityType: FavoriteEntityType, entityId: number) => boolean;
  /** Сериализованное по `(entityType, entityId)` оптимистичное переключение с откатом при ошибке. */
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
  const location = useLocation();
  const navigate = useNavigate();

  const [profile, setProfile] = useState<Profile | null>(null);
  const [favorites, setFavorites] = useState<FavoriteRef[]>([]);
  const [pendingFavoriteKeys, setPendingFavoriteKeys] = useState<Set<string>>(() => new Set());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [bannerDismissed, setBannerDismissed] = useState<boolean>(readDismissedFlag);

  const favoritesRef = useRef<FavoriteRef[]>([]);
  const favoriteQueueRef = useRef<Map<string, Promise<void>>>(new Map());
  const profileAbortRef = useRef<AbortController | null>(null);
  const favoritesAbortRef = useRef<AbortController | null>(null);
  const profileEpochRef = useRef(0);
  const tmaNavigatedRef = useRef(false);
  const mountedRef = useRef(true);

  const updateFavorites = useCallback(
    (nextOrUpdater: FavoriteRef[] | ((prev: FavoriteRef[]) => FavoriteRef[])) => {
      const next =
        typeof nextOrUpdater === "function" ? nextOrUpdater(favoritesRef.current) : nextOrUpdater;
      favoritesRef.current = next;
      setFavorites(next);
    },
    [],
  );

  const applyProfile = useCallback(
    (next: Profile) => {
      setProfile(next);
      updateFavorites(next.favorites ?? []);
      setError(null);
    },
    [updateFavorites],
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      profileAbortRef.current?.abort();
      favoritesAbortRef.current?.abort();
    };
  }, []);

  // Один запрос на старте: в Telegram Mini App синхронизируем cookie `anon_token` и startapp-маршрут.
  useEffect(() => {
    const controller = new AbortController();
    profileAbortRef.current?.abort();
    profileAbortRef.current = controller;
    const epoch = ++profileEpochRef.current;
    let tmaCleanup: (() => void) | undefined;

    const isCurrent = () =>
      !controller.signal.aborted && epoch === profileEpochRef.current && mountedRef.current;

    setLoading(true);
    const load = async () => {
      const initData = getTmaInitData();
      if (!tmaNavigatedRef.current) {
        const startParam = consumeTmaStartParam();
        const route = startParam ? resolveTmaStartRoute(startParam) : null;
        if (route) {
          tmaNavigatedRef.current = true;
          navigate(route, { replace: true });
        }
      }

      if (initData) {
        tmaCleanup = initTelegramWebApp();
        try {
          await authTelegramWebApp(initData, controller.signal);
        } catch (authError) {
          if (isAbortError(authError) || controller.signal.aborted) return;
          if (authError instanceof ApiError && (authError.status === 401 || authError.status === 403)) {
            clearTmaInitData();
          }
          // Не блокируем чтение профиля, если TMA-синк недоступен.
        }
      }

      if (!isCurrent()) return;
      const data = await getMyProfile(controller.signal);
      if (isCurrent()) applyProfile(data);
    };

    load()
      .catch((requestError) => {
        if (!isAbortError(requestError) && isCurrent()) {
          setError(toRussianErrorMessage(requestError, "generic"));
        }
      })
      .finally(() => {
        if (isCurrent()) setLoading(false);
      });

    return () => {
      controller.abort();
      tmaCleanup?.();
    };
  }, [applyProfile, navigate]);

  const refreshProfile = useCallback(async () => {
    profileAbortRef.current?.abort();
    const controller = new AbortController();
    profileAbortRef.current = controller;
    const epoch = ++profileEpochRef.current;
    const isCurrent = () =>
      !controller.signal.aborted && epoch === profileEpochRef.current && mountedRef.current;

    setLoading(true);
    try {
      const data = await getMyProfile(controller.signal);
      if (isCurrent()) applyProfile(data);
    } catch (requestError) {
      if (!isAbortError(requestError) && isCurrent()) {
        setError(toRussianErrorMessage(requestError, "generic"));
      }
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, [applyProfile]);

  const closeOnboarding = useCallback((dismiss = false) => {
    setOnboardingOpen(false);
    if (dismiss) {
      setBannerDismissed(true);
      writeDismissedFlag();
    }
  }, []);

  const dismissOnboardingBanner = useCallback(() => {
    setBannerDismissed(true);
    writeDismissedFlag();
  }, []);

  const openOnboarding = useCallback(() => setOnboardingOpen(true), []);

  const isFavorite = useCallback(
    (entityType: FavoriteEntityType, entityId: number) =>
      favoriteKeysHas(favorites, entityType, entityId),
    [favorites],
  );

  const isFavoritePending = useCallback(
    (entityType: FavoriteEntityType, entityId: number) =>
      pendingFavoriteKeys.has(favoriteKey(entityType, entityId)),
    [pendingFavoriteKeys],
  );

  const toggleFavorite = useCallback(
    (entityType: FavoriteEntityType, entityId: number): Promise<void> => {
      const key = favoriteKey(entityType, entityId);
      const sameKey = (item: FavoriteRef) =>
        item.entity_type === entityType && item.entity_id === entityId;

      setPendingFavoriteKeys((prev) => {
        if (prev.has(key)) return prev;
        const next = new Set(prev);
        next.add(key);
        return next;
      });

      const prevTask = favoriteQueueRef.current.get(key) ?? Promise.resolve();
      const task = prevTask
        .catch(() => undefined)
        .then(async () => {
          const wasFavorite = favoriteKeysHas(favoritesRef.current, entityType, entityId);
          updateFavorites((prev) =>
            wasFavorite
              ? prev.filter((item) => !sameKey(item))
              : [{ entity_type: entityType, entity_id: entityId, created_at: null }, ...prev],
          );

          try {
            if (wasFavorite) await removeFavorite(entityType, entityId);
            else await addFavorite(entityType, entityId);
          } catch (requestError) {
            updateFavorites((prev) => {
              if (wasFavorite) {
                if (prev.some(sameKey)) return prev;
                return [
                  { entity_type: entityType, entity_id: entityId, created_at: null },
                  ...prev,
                ];
              }
              return prev.filter((item) => !sameKey(item));
            });
            toast.error(toRussianErrorMessage(requestError, "generic"));
          }
        })
        .finally(() => {
          if (favoriteQueueRef.current.get(key) === task) {
            favoriteQueueRef.current.delete(key);
            if (mountedRef.current) {
              setPendingFavoriteKeys((prev) => {
                if (!prev.has(key)) return prev;
                const next = new Set(prev);
                next.delete(key);
                return next;
              });
            }
          }
        });

      favoriteQueueRef.current.set(key, task);
      return task;
    },
    [toast, updateFavorites],
  );

  const saveGroupProfile = useCallback(
    async (groupId: number) => {
      profileAbortRef.current?.abort();
      const controller = new AbortController();
      profileAbortRef.current = controller;
      const epoch = ++profileEpochRef.current;
      const isCurrent = () =>
        !controller.signal.aborted && epoch === profileEpochRef.current && mountedRef.current;

      try {
        const data = await saveProfileGroup(groupId);
        if (!isCurrent()) return;
        applyProfile(data);
        setOnboardingOpen(false);
        toast.success(data.group ? `Группа ${data.group.code} сохранена` : "Группа сохранена");
      } catch (requestError) {
        if (!isAbortError(requestError) && isCurrent()) {
          toast.error(toRussianErrorMessage(requestError, "generic"));
        }
      }
    },
    [applyProfile, toast],
  );

  const saveManualProfile = useCallback(
    async (instituteId: number, course: number) => {
      profileAbortRef.current?.abort();
      const controller = new AbortController();
      profileAbortRef.current = controller;
      const epoch = ++profileEpochRef.current;
      const isCurrent = () =>
        !controller.signal.aborted && epoch === profileEpochRef.current && mountedRef.current;

      try {
        const data = await saveProfileManual(instituteId, course);
        if (!isCurrent()) return;
        applyProfile(data);
        setOnboardingOpen(false);
        toast.success("Профиль сохранён");
      } catch (requestError) {
        if (!isAbortError(requestError) && isCurrent()) {
          toast.error(toRussianErrorMessage(requestError, "generic"));
        }
      }
    },
    [applyProfile, toast],
  );

  const resetProfile = useCallback(async () => {
    profileAbortRef.current?.abort();
    const controller = new AbortController();
    profileAbortRef.current = controller;
    const epoch = ++profileEpochRef.current;
    const isCurrent = () =>
      !controller.signal.aborted && epoch === profileEpochRef.current && mountedRef.current;

    try {
      await resetProfileRemote();
      if (!isCurrent()) return;
      // Избранное не трогаем: сброс профиля его не удаляет.
      setProfile({ ...EMPTY_PROFILE, favorites: favoritesRef.current });
      toast.info("Профиль сброшен");
    } catch (requestError) {
      if (!isAbortError(requestError) && isCurrent()) {
        toast.error(toRussianErrorMessage(requestError, "generic"));
      }
    }
  }, [toast]);

  const refreshFavorites = useCallback(async () => {
    favoritesAbortRef.current?.abort();
    const controller = new AbortController();
    favoritesAbortRef.current = controller;
    try {
      const data = await getMyProfile(controller.signal);
      if (!controller.signal.aborted && mountedRef.current) {
        updateFavorites(data.favorites ?? []);
      }
    } catch {
      // тихо: избранное обновится при следующем открытии кабинета
    }
  }, [updateFavorites]);

  const hasProfile = Boolean(profile?.group || profile?.institute);
  const isAdminRoute =
    location.pathname === "/admin" || location.pathname.startsWith("/admin/");
  const onboardingBannerVisible =
    !loading && error === null && !hasProfile && !bannerDismissed && !isAdminRoute;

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
      onboardingBannerVisible,
      dismissOnboardingBanner,
      favorites,
      favoritesCount: favorites.length,
      isFavorite,
      isFavoritePending,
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
      onboardingBannerVisible,
      dismissOnboardingBanner,
      favorites,
      isFavorite,
      isFavoritePending,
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
