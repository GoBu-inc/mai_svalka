import { useCallback, useEffect, useMemo, useState } from "react";
import { GraduationCap, Search } from "lucide-react";
import {
  getStructureGroups,
  getStructureInstitutes,
  isAbortError,
  type StructureInstitute,
  type StudyGroup,
} from "../api";
import { useProfile } from "../context/ProfileContext";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DarkSelect } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

type Tab = "search" | "manual";

const COURSE_OPTIONS = [1, 2, 3, 4, 5, 6].map((course) => ({
  value: String(course),
  label: `${course} курс`,
}));

/**
 * Шторка выбора группы (shadcn/ui Dialog + Tabs + Select). Не агрессивная:
 * закрывается крестиком, Escape, кнопкой «Пропустить» и кликом по фону;
 * отказ запоминается в `localStorage.mai_onboarding_dismissed`.
 */
export default function ProfileModal() {
  const { onboardingOpen, closeOnboarding, saveGroupProfile, saveManualProfile, profile } =
    useProfile();

  const [tab, setTab] = useState<Tab>("search");
  const [institutes, setInstitutes] = useState<StructureInstitute[]>([]);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<StudyGroup[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchReload, setSearchReload] = useState(0);
  const [institutesError, setInstitutesError] = useState<string | null>(null);
  const [institutesReload, setInstitutesReload] = useState(0);
  const [manualInstitute, setManualInstitute] = useState("");
  const [manualCourse, setManualCourse] = useState("");
  const [saving, setSaving] = useState(false);

  // Институты нужны только для вкладки «Вручную» — грузим при открытии шторки.
  useEffect(() => {
    if (!onboardingOpen) return;
    const controller = new AbortController();
    setInstitutesError(null);
    getStructureInstitutes(controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) {
          setInstitutes(items.filter((item) => item.is_active_schedule));
        }
      })
      .catch((requestError) => {
        if (!isAbortError(requestError) && !controller.signal.aborted) {
          setInstitutesError(
            requestError instanceof Error ? requestError.message : "Не удалось загрузить институты",
          );
        }
      });
    return () => controller.abort();
  }, [onboardingOpen, institutesReload]);

  // Живой поиск с debounce 250 мс.
  useEffect(() => {
    if (!onboardingOpen) return;
    const term = query.trim();
    if (term.length < 2) {
      setResults([]);
      setSearchError(null);
      setSearching(false);
      return;
    }
    const controller = new AbortController();
    setSearching(true);
    setSearchError(null);
    const timer = window.setTimeout(() => {
      getStructureGroups({ q: term, limit: 12 }, controller.signal)
        .then((data) => {
          if (!controller.signal.aborted) setResults(data.items);
        })
        .catch((requestError) => {
          if (!isAbortError(requestError) && !controller.signal.aborted) {
            setResults([]);
            setSearchError(
              requestError instanceof Error ? requestError.message : "Ошибка поиска группы",
            );
          }
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      setSearching(false);
    };
  }, [query, onboardingOpen, searchReload]);

  const handlePick = useCallback(
    async (group: StudyGroup) => {
      setSaving(true);
      try {
        await saveGroupProfile(group.id);
        setQuery("");
        setResults([]);
      } finally {
        setSaving(false);
      }
    },
    [saveGroupProfile],
  );

  const handleManualSave = useCallback(async () => {
    const instituteId = Number(manualInstitute);
    const course = Number(manualCourse);
    if (!Number.isFinite(instituteId) || instituteId <= 0 || !course) return;
    setSaving(true);
    try {
      await saveManualProfile(instituteId, course);
    } finally {
      setSaving(false);
    }
  }, [manualInstitute, manualCourse, saveManualProfile]);

  const currentHint = useMemo(() => {
    if (profile?.group) return `Текущая группа: ${profile.group.code}`;
    if (profile?.institute) {
      const code = profile.institute.short_name || `И${profile.institute.number}`;
      return `Сейчас выбрано: ${code} · ${profile.course ?? "—"} курс`;
    }
    return null;
  }, [profile]);

  const instituteOptions = useMemo(
    () =>
      institutes.map((institute) => ({
        value: String(institute.id),
        label: `№${institute.number} · ${institute.name}`,
        title: institute.name,
      })),
    [institutes],
  );

  return (
    <Dialog
      open={onboardingOpen}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) closeOnboarding(true);
      }}
    >
      <DialogContent className="max-w-[620px]" closeLabel="Закрыть выбор группы">
        <DialogHeader>
          <p className="tech-kicker">Профиль студента</p>
          <DialogTitle className="text-xl">Выберите свою группу</DialogTitle>
          <DialogDescription>
            Полностью анонимно — без логина и пароля, нужно для дерева, избранного и подсказок ИИ.
          </DialogDescription>
        </DialogHeader>

        {currentHint && (
          <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan">
            {currentHint}
          </p>
        )}

        <Tabs
          value={tab}
          onValueChange={(next) => setTab(next as Tab)}
          className="mt-4"
        >
          <TabsList className="w-full justify-start">
            <TabsTrigger value="search">Найти свою группу</TabsTrigger>
            <TabsTrigger value="manual">Вручную (Институт и курс)</TabsTrigger>
          </TabsList>

          <TabsContent value="search" className="mt-4">
            <div className="relative">
              <Search
                size={15}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
              />
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                className="tech-input pl-9"
                placeholder="Например: М8О-202БВ-25 или 211"
                aria-label="Поиск группы по шифру"
                autoComplete="off"
              />
            </div>

            <div className="mt-3 max-h-[260px] overflow-y-auto">
              {searching && results.length === 0 && (
                <p className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                  Ищу группу…
                </p>
              )}

              {!searching && searchError && (
                <div role="alert" className="text-xs text-signal-red">
                  <p>{searchError}</p>
                  <button
                    type="button"
                    onClick={() => setSearchReload((v) => v + 1)}
                    className="mt-1 underline hover:text-ink"
                  >
                    Повторить
                  </button>
                </div>
              )}

              {!searching && !searchError && query.trim().length >= 2 && results.length === 0 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  Ничего не нашли. Проверьте шифр — например{" "}
                  <span className="font-mono text-cyan">М8О-202БВ-25</span>.
                </p>
              )}

              {query.trim().length < 2 && (
                <p className="text-xs leading-relaxed text-ink-muted">
                  Начните вводить шифр группы — например{" "}
                  <span className="font-mono text-cyan">М8О-202БВ-25</span> или{" "}
                  <span className="font-mono text-cyan">211</span>.
                </p>
              )}

              {results.length > 0 && (
                <ul className="space-y-1.5">
                  {results.map((group) => (
                    <li key={group.id}>
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() => void handlePick(group)}
                        className="flex w-full items-center justify-between gap-3 rounded-[2px] border border-line bg-surface-2 px-3 py-2 text-left transition-colors hover:border-mai/60 hover:bg-surface-hover disabled:opacity-60"
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <GraduationCap size={14} className="shrink-0 text-cyan" />
                          <span className="truncate font-mono text-sm text-ink">{group.code}</span>
                        </span>
                        <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                          И{group.institute_number ?? "—"} · {group.course} курс · {group.level}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </TabsContent>

          <TabsContent value="manual" className="mt-4 space-y-3">
            {institutesError && (
              <div
                role="alert"
                className="border border-signal-red/40 bg-signal-red/5 p-3 text-xs text-signal-red"
              >
                <p>{institutesError}</p>
                <button
                  type="button"
                  onClick={() => setInstitutesReload((v) => v + 1)}
                  className="mt-1 underline hover:text-ink"
                >
                  Повторить
                </button>
              </div>
            )}

            <div>
              <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Институт
              </span>
              <DarkSelect
                value={manualInstitute}
                onValueChange={setManualInstitute}
                options={instituteOptions}
                emptyLabel="Выберите институт"
                ariaLabel="Институт"
              />
            </div>

            <div>
              <span className="mb-1 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Курс
              </span>
              <DarkSelect
                value={manualCourse}
                onValueChange={setManualCourse}
                options={COURSE_OPTIONS}
                emptyLabel="Выберите курс"
                ariaLabel="Курс"
              />
            </div>

            <p className="text-[11px] leading-relaxed text-ink-dim">
              Позже можно уточнить группу — институт и курс подтянутся автоматически.
            </p>

            <Button
              type="button"
              disabled={saving || !manualInstitute || !manualCourse}
              onClick={() => void handleManualSave()}
              className="w-full"
              size="sm"
            >
              Сохранить профиль
            </Button>
          </TabsContent>
        </Tabs>

        <DialogFooter className="justify-between">
          <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Можно пропустить и выбрать позже
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => closeOnboarding(true)}
          >
            Пропустить
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
