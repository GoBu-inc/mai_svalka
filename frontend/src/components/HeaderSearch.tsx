import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowRight, CornerDownLeft, Search, X } from "lucide-react";
import { getMaterials, isAbortError, type MaterialListItem } from "../api";
import { cleanMetaText, formatDiscipline, materialTypeMeta } from "../lib/labels";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";

const QUICK_LINKS = [
  { to: "/library", label: "Библиотека — все материалы" },
  { to: "/tree", label: "Дерево МАИ" },
  { to: "/teachers", label: "Каталог преподавателей" },
  { to: "/ai", label: "ИИ-поиск по методичкам" },
  { to: "/forum", label: "Форум студентов" },
];

/**
 * Быстрый поиск в шапке (Command Palette на базе shadcn/ui Dialog).
 * Открывается по клику или `Ctrl+K` / `Cmd+K`.
 */
export default function HeaderSearch() {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [results, setResults] = useState<MaterialListItem[]>([]);
  const [total, setTotal] = useState<number | null>(null);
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
    setResults([]);
    setTotal(null);
    setSearching(false);
    setSearchError(null);
    setActive(-1);
  }, [open]);

  // Живой поиск (debounce 220 мс), при 2+ символах.
  useEffect(() => {
    if (!open) return;
    if (trimmed.length < 2) {
      setResults([]);
      setTotal(null);
      setSearching(false);
      setSearchError(null);
      setActive(-1);
      return;
    }
    const controller = new AbortController();
    setSearching(true);
    setSearchError(null);
    const timer = window.setTimeout(() => {
      getMaterials(
        { q: trimmed.slice(0, 200), sort: "relevance", page: 1, page_size: 6 },
        controller.signal,
      )
        .then((data) => {
          if (controller.signal.aborted) return;
          setResults(data.items ?? []);
          setTotal(typeof data.total === "number" ? data.total : null);
        })
        .catch((requestError) => {
          if (isAbortError(requestError)) return;
          setResults([]);
          setTotal(null);
          setSearchError(
            requestError instanceof Error ? requestError.message : "Не удалось выполнить поиск",
          );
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

  const close = () => setOpen(false);

  const goToLibrary = () => {
    const query = value.trim().slice(0, 200);
    setOpen(false);
    navigate(query ? `/library?q=${encodeURIComponent(query)}` : "/library");
  };

  const openMaterial = (id: number) => {
    setOpen(false);
    navigate(`/m/${id}`);
  };

  const onInputKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (results.length > 0) {
        setActive((prev) => Math.min(prev + 1, results.length - 1));
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((prev) => Math.max(prev - 1, -1));
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (active >= 0 && results[active]) {
        openMaterial(results[active].id);
      } else {
        goToLibrary();
      }
    }
  };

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
          className="top-[14vh] max-w-[640px] translate-y-0 overflow-hidden p-0 sm:p-0"
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            inputRef.current?.focus();
            inputRef.current?.select();
          }}
        >
          <DialogTitle className="sr-only">Быстрый поиск по материалам</DialogTitle>
          <DialogDescription className="sr-only">
            Введите название методички, предмета или фамилию преподавателя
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
              placeholder="Поиск по методичкам, предметам и преподавателям…"
              aria-label="Быстрый поиск"
              autoComplete="off"
              className="h-8 w-full min-w-0 bg-transparent text-sm text-ink outline-none placeholder:text-slate-500"
            />
            <button
              type="button"
              onClick={close}
              aria-label="Закрыть поиск"
              className="grid h-7 w-7 shrink-0 place-items-center rounded-[2px] border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
            >
              <X size={13} />
            </button>
          </div>

          <div className="max-h-[52vh] overflow-y-auto p-2">
            {trimmed.length < 2 && (
              <div>
                <p className="px-2 pb-1 pt-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-slate-400">
                  Разделы
                </p>
                <ul>
                  {QUICK_LINKS.map((link) => (
                    <li key={link.to}>
                      <button
                        type="button"
                        onClick={() => {
                          setOpen(false);
                          navigate(link.to);
                        }}
                        className="flex w-full items-center justify-between gap-2 rounded-[2px] px-2 py-2 text-left text-xs text-ink-muted transition-colors hover:bg-surface-2 hover:text-ink"
                      >
                        <span className="truncate">{link.label}</span>
                        <ArrowRight size={12} className="shrink-0 text-ink-dim" />
                      </button>
                    </li>
                  ))}
                </ul>
                <p className="px-2 pb-1 pt-2 text-[11px] text-slate-400">
                  Введите минимум 2 символа, чтобы искать по материалам.
                </p>
              </div>
            )}

            {trimmed.length >= 2 && (
              <div>
                <p className="px-2 pb-1 pt-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-slate-400">
                  {searching
                    ? "Ищу…"
                    : total !== null
                      ? `Результаты · ${total}`
                      : "Результаты"}
                </p>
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
                {!searching && !searchError && results.length === 0 && (
                  <p className="px-2 py-3 text-xs text-ink-muted">
                    Ничего не найдено. Попробуйте другой запрос.
                  </p>
                )}
                <ul>
                  {results.map((item, index) => {
                    const meta = materialTypeMeta(item.type);
                    const metaLine = [
                      meta.label,
                      formatDiscipline(item.discipline),
                      cleanMetaText(item.teacher),
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <li key={item.id}>
                        <button
                          type="button"
                          onMouseEnter={() => setActive(index)}
                          onClick={() => openMaterial(item.id)}
                          className={`flex w-full items-center justify-between gap-3 rounded-[2px] px-2 py-2 text-left transition-colors ${
                            active === index
                              ? "bg-surface-2 text-ink"
                              : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                          }`}
                        >
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-xs font-medium text-ink">
                              {item.title}
                            </span>
                            <span className="mt-0.5 block truncate font-mono text-[10px] uppercase tracking-[0.06em] text-slate-400">
                              {metaLine}
                            </span>
                          </span>
                          <ArrowRight size={12} className="shrink-0 text-ink-dim" />
                        </button>
                      </li>
                    );
                  })}
                </ul>
                <button
                  type="button"
                  onClick={goToLibrary}
                  className="mt-1 flex w-full items-center justify-between gap-2 border-t border-line px-2 py-2 text-left text-xs text-cyan transition-colors hover:text-ink"
                >
                  <span className="truncate">Все результаты по запросу «{trimmed}»</span>
                  <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
                    <CornerDownLeft size={11} /> Enter
                  </span>
                </button>
              </div>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 border-t border-line bg-surface-2 px-4 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
            <span>↑ ↓ — выбор · Enter — открыть</span>
            <span>Esc — закрыть</span>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
