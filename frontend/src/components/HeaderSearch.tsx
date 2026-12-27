import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowRight, BookOpen, CornerDownLeft, GraduationCap, Search, User, X } from "lucide-react";
import {
  getMaterials,
  getStructureGroups,
  getTeacherList,
  isAbortError,
  type MaterialListItem,
  type StudyGroup,
  type TeacherListItem,
} from "../api";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { cleanMaterialTitle, cleanMetaText, formatDiscipline, materialTypeMeta } from "../lib/labels";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";

const QUICK_LINKS = [
  { to: "/library", label: "Библиотека — все материалы" },
  { to: "/tree", label: "Дерево МАИ" },
  { to: "/teachers", label: "Каталог преподавателей" },
  { to: "/ai", label: "ИИ-поиск по методичкам" },
  { to: "/forum", label: "Форум студентов" },
];

type PaletteNavItem = { kind: "material" | "teacher" | "group"; url: string };

/**
 * Быстрый поиск в шапке (Command Palette на базе shadcn/ui Dialog).
 * Ищет параллельно по материалам, преподавателям и группам (`UX-014`).
 */
export default function HeaderSearch() {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [materials, setMaterials] = useState<MaterialListItem[]>([]);
  const [materialsTotal, setMaterialsTotal] = useState<number | null>(null);
  const [teachers, setTeachers] = useState<TeacherListItem[]>([]);
  const [groups, setGroups] = useState<StudyGroup[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [active, setActive] = useState(-1);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const trimmed = value.trim();

  // Глобальный хоткей Ctrl+K / Cmd+K открывает палитру.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Сброс состояния после закрытия.
  useEffect(() => {
    if (open) return;
    setValue("");
    setMaterials([]);
    setMaterialsTotal(null);
    setTeachers([]);
    setGroups([]);
    setSearching(false);
    setSearchError(null);
    setActive(-1);
  }, [open]);

  // Живой поиск по 3 секциям (debounce 220 мс), при 2+ символах.
  useEffect(() => {
    if (!open) return;
    if (trimmed.length < 2) {
      setMaterials([]);
      setMaterialsTotal(null);
      setTeachers([]);
      setGroups([]);
      setSearching(false);
      setSearchError(null);
      setActive(-1);
      return;
    }
    const qParam = trimmed.slice(0, 200);
    const controller = new AbortController();
    setSearching(true);
    setSearchError(null);

    const timer = window.setTimeout(() => {
      Promise.allSettled([
        getMaterials({ q: qParam, sort: "relevance", page: 1, page_size: 6 }, controller.signal),
        getTeacherList({ q: qParam, sort: "relevance", page: 1, page_size: 4 }, controller.signal),
        getStructureGroups({ q: qParam, limit: 4 }, controller.signal),
      ])
        .then(([matRes, tchRes, grpRes]) => {
          if (controller.signal.aborted) return;

          let successCount = 0;
          let firstError: unknown = null;

          if (matRes.status === "fulfilled") {
            successCount += 1;
            setMaterials(matRes.value.items ?? []);
            setMaterialsTotal(typeof matRes.value.total === "number" ? matRes.value.total : null);
          } else {
            setMaterials([]);
            setMaterialsTotal(null);
            if (!isAbortError(matRes.reason)) firstError ??= matRes.reason;
          }

          if (tchRes.status === "fulfilled") {
            successCount += 1;
            setTeachers(tchRes.value.items ?? []);
          } else {
            setTeachers([]);
            if (!isAbortError(tchRes.reason)) firstError ??= tchRes.reason;
          }

          if (grpRes.status === "fulfilled") {
            successCount += 1;
            setGroups(grpRes.value.items ?? []);
          } else {
            setGroups([]);
            if (!isAbortError(grpRes.reason)) firstError ??= grpRes.reason;
          }

          if (successCount === 0 && firstError !== null) {
            setSearchError(toRussianErrorMessage(firstError, "generic"));
          }
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, 220);

    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [open, trimmed, reloadKey]);

  const navItems = useMemo<PaletteNavItem[]>(
    () => [
      ...materials.map((item): PaletteNavItem => ({ kind: "material", url: `/m/${item.id}` })),
      ...teachers.map((item): PaletteNavItem => ({ kind: "teacher", url: `/teachers/${item.id}` })),
      ...groups.map((item): PaletteNavItem => ({ kind: "group", url: `/tree?group_id=${item.id}` })),
    ],
    [materials, teachers, groups],
  );

  const close = () => setOpen(false);
  const goTo = (url: string) => {
    setOpen(false);
    navigate(url);
  };
  const goToLibrary = () => {
    const query = value.trim().slice(0, 200);
    setOpen(false);
    navigate(query ? `/library?q=${encodeURIComponent(query)}` : "/library");
  };

  const onInputKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (navItems.length > 0) setActive((prev) => Math.min(prev + 1, navItems.length - 1));
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((prev) => Math.max(prev - 1, -1));
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (active >= 0 && navItems[active]) goTo(navItems[active].url);
      else goToLibrary();
    }
  };

  const teacherOffset = materials.length;
  const groupOffset = materials.length + teachers.length;
  const hasAnyResults = materials.length > 0 || teachers.length > 0 || groups.length > 0;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Открыть быстрый поиск (Ctrl+K)"
        className="hidden h-10 w-[112px] shrink-0 items-center gap-2 rounded-[3px] border border-line bg-[#060C16] px-2.5 text-left text-xs text-ink-muted transition-colors hover:border-mai/60 hover:text-ink lg:flex xl:w-[144px] min-[1400px]:w-[184px]"
      >
        <Search size={14} className="shrink-0 text-ink-dim" />
        <span className="flex-1 truncate">Поиск</span>
      </button>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Поиск материалов"
        className="grid h-10 w-10 shrink-0 place-items-center rounded-[3px] border border-line bg-surface text-ink-muted transition-colors hover:border-mai/60 hover:text-cyan lg:hidden"
      >
        <Search size={16} />
      </button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          hideCloseButton
          className="top-[6vh] sm:top-[12vh] max-w-[640px] translate-y-0 overflow-hidden p-0 sm:p-0"
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            inputRef.current?.focus();
            inputRef.current?.select();
          }}
        >
          <DialogTitle className="sr-only">
            Быстрый поиск по материалам, преподавателям и группам
          </DialogTitle>
          <DialogDescription className="sr-only">
            Введите название методички, предмета, фамилию преподавателя или шифр группы
          </DialogDescription>

          <div className="flex items-center gap-2 border-b border-line px-4 py-3">
            <Search size={16} className="shrink-0 text-cyan" />
            <input
              ref={inputRef}
              value={value}
              onChange={(event) => {
                setValue(event.target.value);
                setActive(-1);
              }}
              onKeyDown={onInputKeyDown}
              maxLength={200}
              placeholder="Поиск материалов, преподавателей и групп…"
              aria-label="Быстрый поиск"
              autoComplete="off"
              className="h-8 w-full min-w-0 bg-transparent text-sm text-ink outline-none placeholder:text-ink-dim"
            />
            <button
              type="button"
              onClick={close}
              aria-label="Закрыть поиск"
              className="grid h-8 w-8 shrink-0 place-items-center rounded-[2px] border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
            >
              <X size={13} />
            </button>
          </div>

          <div className="max-h-[45vh] overflow-y-auto p-2">
            {trimmed.length < 2 && (
              <div>
                <p className="px-2 pb-1 pt-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                  Разделы
                </p>
                <ul>
                  {QUICK_LINKS.map((link) => (
                    <li key={link.to}>
                      <button
                        type="button"
                        onClick={() => goTo(link.to)}
                        className="flex w-full items-center justify-between gap-2 rounded-[2px] px-2 py-2 text-left text-xs text-ink-muted transition-colors hover:bg-surface-2 hover:text-ink"
                      >
                        <span className="truncate">{link.label}</span>
                        <ArrowRight size={12} className="shrink-0 text-ink-dim" />
                      </button>
                    </li>
                  ))}
                </ul>
                <p className="px-2 pb-1 pt-2 text-[11px] text-ink-dim">
                  Введите минимум 2 символа, чтобы искать по материалам, преподавателям и группам.
                </p>
              </div>
            )}

            {trimmed.length >= 2 && (
              <div className="space-y-3">
                {searching && !hasAnyResults && (
                  <p className="px-2 py-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                    Ищу…
                  </p>
                )}

                {!searching && searchError && (
                  <div role="alert" className="px-2 py-3 text-xs text-signal-red">
                    <p>{searchError}</p>
                    <button
                      type="button"
                      onClick={() => setReloadKey((v) => v + 1)}
                      className="mt-1 underline hover:text-ink"
                    >
                      Повторить
                    </button>
                  </div>
                )}

                {!searching && !searchError && !hasAnyResults && (
                  <p className="px-2 py-3 text-xs text-ink-muted">
                    Ничего не найдено. Попробуйте другой запрос.
                  </p>
                )}

                {materials.length > 0 && (
                  <div>
                    <p className="px-2 pb-1 pt-1 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                      {materialsTotal !== null ? `Материалы · ${materialsTotal}` : "Материалы"}
                    </p>
                    <ul>
                      {materials.map((item, index) => {
                        const metaLine = [
                          materialTypeMeta(item.type).label,
                          formatDiscipline(item.discipline),
                          cleanMetaText(item.teacher),
                        ]
                          .filter(Boolean)
                          .join(" · ");
                        return (
                          <li key={`m-${item.id}`}>
                            <button
                              type="button"
                              onMouseEnter={() => setActive(index)}
                              onClick={() => goTo(`/m/${item.id}`)}
                              className={`flex w-full items-center justify-between gap-3 rounded-[2px] px-2 py-2 text-left transition-colors ${
                                active === index
                                  ? "bg-surface-2 text-ink"
                                  : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                              }`}
                            >
                              <span className="flex min-w-0 flex-1 items-start gap-2">
                                <BookOpen size={13} className="mt-0.5 shrink-0 text-cyan" />
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-xs font-medium text-ink">
                                    {cleanMaterialTitle(item.title)}
                                  </span>
                                  <span className="mt-0.5 block truncate font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                                    {metaLine}
                                  </span>
                                </span>
                              </span>
                              <ArrowRight size={12} className="shrink-0 text-ink-dim" />
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                {teachers.length > 0 && (
                  <div>
                    <p className="px-2 pb-1 pt-1 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                      Преподаватели
                    </p>
                    <ul>
                      {teachers.map((teacher, index) => {
                        const flatIdx = teacherOffset + index;
                        const metaLine = [
                          teacher.department_code,
                          teacher.institute_number ? `И${teacher.institute_number}` : null,
                          teacher.reviews_count > 0 ? `Отзывов: ${teacher.reviews_count}` : null,
                        ]
                          .filter(Boolean)
                          .join(" · ");
                        return (
                          <li key={`t-${teacher.id}`}>
                            <button
                              type="button"
                              onMouseEnter={() => setActive(flatIdx)}
                              onClick={() => goTo(`/teachers/${teacher.id}`)}
                              className={`flex w-full items-center justify-between gap-3 rounded-[2px] px-2 py-2 text-left transition-colors ${
                                active === flatIdx
                                  ? "bg-surface-2 text-ink"
                                  : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                              }`}
                            >
                              <span className="flex min-w-0 flex-1 items-start gap-2">
                                <User size={13} className="mt-0.5 shrink-0 text-cyan" />
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-xs font-medium text-ink">
                                    {teacher.full_name}
                                  </span>
                                  {metaLine && (
                                    <span className="mt-0.5 block truncate font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                                      {metaLine}
                                    </span>
                                  )}
                                </span>
                              </span>
                              <ArrowRight size={12} className="shrink-0 text-ink-dim" />
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                {groups.length > 0 && (
                  <div>
                    <p className="px-2 pb-1 pt-1 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                      Группы
                    </p>
                    <ul>
                      {groups.map((group, index) => {
                        const flatIdx = groupOffset + index;
                        const metaLine = [
                          group.institute_number ? `И${group.institute_number}` : null,
                          `${group.course} курс`,
                          group.level,
                        ]
                          .filter(Boolean)
                          .join(" · ");
                        return (
                          <li key={`g-${group.id}`}>
                            <button
                              type="button"
                              onMouseEnter={() => setActive(flatIdx)}
                              onClick={() => goTo(`/tree?group_id=${group.id}`)}
                              className={`flex w-full items-center justify-between gap-3 rounded-[2px] px-2 py-2 text-left transition-colors ${
                                active === flatIdx
                                  ? "bg-surface-2 text-ink"
                                  : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                              }`}
                            >
                              <span className="flex min-w-0 flex-1 items-center gap-2">
                                <GraduationCap size={13} className="shrink-0 text-cyan" />
                                <span className="truncate font-mono text-xs font-medium text-ink">
                                  {group.code}
                                </span>
                              </span>
                              <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                                {metaLine}
                              </span>
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}

                <button
                  type="button"
                  onClick={goToLibrary}
                  className="mt-1 flex w-full items-center justify-between gap-2 border-t border-line px-2 py-2 text-left text-xs text-cyan transition-colors hover:text-ink"
                >
                  <span className="truncate">Все материалы по запросу «{trimmed}»</span>
                  <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                    <CornerDownLeft size={11} /> Enter
                  </span>
                </button>
              </div>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-line bg-surface-2 px-4 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            <span>↑ ↓ — выбор · Enter — открыть</span>
            <span>Esc — закрыть</span>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
