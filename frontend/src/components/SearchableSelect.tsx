import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, X } from "lucide-react";

export interface SearchableSelectOption {
  value: string;
  label: string;
  /** Короткая подпись справа (например, счётчик или код кафедры). */
  hint?: string;
  /** Всплывающая подсказка для длинных названий. */
  title?: string;
}

interface SearchableSelectProps {
  options: SearchableSelectOption[];
  value: string;
  onChange: (value: string) => void;
  /** Текст в поле, когда ничего не выбрано (закрытое состояние). */
  emptyLabel?: string;
  /** Плейсхолдер во время ввода. */
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  className?: string;
  /** Внешний серверный поиск (debounce внутри компонента). Если передан — клиентский фильтр отключается. */
  onSearch?: (query: string) => void;
  /** Индикатор загрузки при серверном поиске. */
  loading?: boolean;
  /** Подпись выбранного элемента, если его нет в текущем `options` (серверный поиск). */
  selectedLabel?: string;
  /** Общее количество записей на сервере (для подсказки «Показано X из Y»). */
  totalCount?: number | null;
  /** Максимум совпадений в выпадающем списке (по умолчанию 50). */
  maxItems?: number;
}

/**
 * Единый селект с поиском по подстроке (замена пары «Фильтр… + <select>»).
 *
 * Одно поле: клик/фокус открывает список, ввод фильтрует до `maxItems`,
 * стрелки ↑/↓ двигают подсветку, Enter выбирает, Esc/клик снаружи закрывают,
 * крестик `×` сбрасывает выбор.
 */
export default function SearchableSelect({
  options,
  value,
  onChange,
  emptyLabel = "Не выбрано",
  placeholder = "Поиск…",
  ariaLabel,
  disabled = false,
  className = "",
  onSearch,
  loading = false,
  selectedLabel,
  totalCount = null,
  maxItems = 50,
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [highlight, setHighlight] = useState(0);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);
  const onSearchRef = useRef(onSearch);
  onSearchRef.current = onSearch;

  const selected = useMemo(
    () => options.find((option) => option.value === value) ?? null,
    [options, value],
  );

  // Серверный поиск с debounce 250 мс (только когда список открыт).
  useEffect(() => {
    if (!open || !onSearchRef.current) return;
    const timer = window.setTimeout(() => {
      onSearchRef.current?.(query.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query, open]);

  const { visible, filteredCount } = useMemo(() => {
    if (onSearch) {
      return {
        visible: options.slice(0, maxItems),
        filteredCount: totalCount !== null ? totalCount : options.length,
      };
    }
    const term = query.trim().toLowerCase();
    const filtered = term
      ? options.filter(
          (option) =>
            option.label.toLowerCase().includes(term) ||
            (option.hint ?? "").toLowerCase().includes(term),
        )
      : options;
    return { visible: filtered.slice(0, maxItems), filteredCount: filtered.length };
  }, [options, query, maxItems, onSearch, totalCount]);

  // Клик снаружи закрывает список.
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | TouchEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
        setQuery("");
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("touchstart", onPointerDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("touchstart", onPointerDown);
    };
  }, [open]);

  // Сброс подсветки при смене запроса/открытии.
  useEffect(() => {
    setHighlight(0);
  }, [query, open]);

  // Подсвеченный пункт всегда в зоне видимости.
  useEffect(() => {
    if (!open) return;
    const node = listRef.current?.children[highlight] as HTMLElement | undefined;
    node?.scrollIntoView({ block: "nearest" });
  }, [highlight, open]);

  const openList = () => {
    if (disabled) return;
    setOpen(true);
    setQuery("");
  };

  const close = () => {
    setOpen(false);
    setQuery("");
  };

  const select = (next: string) => {
    onChange(next);
    close();
  };

  const clear = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    onChange("");
    setQuery("");
    setOpen(false);
    inputRef.current?.focus();
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open) {
        openList();
      } else {
        setHighlight((prev) => Math.min(prev + 1, Math.max(visible.length - 1, 0)));
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlight((prev) => Math.max(prev - 1, 0));
      return;
    }
    if (event.key === "Enter") {
      if (!open) return;
      event.preventDefault();
      const option = visible[highlight];
      if (option) select(option.value);
      return;
    }
    if (event.key === "Escape") {
      if (open) {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    }
  };

  const displayValue = open ? query : (selected?.label ?? (value ? (selectedLabel ?? "") : ""));

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <div className="relative">
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-autocomplete="list"
          aria-label={ariaLabel}
          value={displayValue}
          disabled={disabled}
          autoComplete="off"
          placeholder={open ? placeholder : emptyLabel}
          onFocus={openList}
          onClick={() => {
            if (!open) openList();
          }}
          onChange={(event) => {
            setQuery(event.target.value);
            if (!open) setOpen(true);
          }}
          onKeyDown={onKeyDown}
          className="tech-input pr-12 text-slate-200 placeholder:text-slate-300 disabled:cursor-not-allowed disabled:opacity-50"
        />
        <span className="absolute right-2 top-1/2 flex -translate-y-1/2 items-center gap-1">
          {value !== "" && !disabled && (
            <button
              type="button"
              onMouseDown={(event) => event.preventDefault()}
              onClick={clear}
              aria-label="Сбросить выбор"
              className="grid h-6 w-6 place-items-center text-ink-dim transition-colors hover:text-ink"
            >
              <X size={13} />
            </button>
          )}
          <ChevronDown
            size={14}
            className={`pointer-events-none text-ink-dim transition-transform ${
              open ? "rotate-180" : ""
            }`}
          />
        </span>
      </div>

      {open && (
        <ul
          ref={listRef}
          role="listbox"
          className="absolute left-0 right-0 z-40 mt-1 max-h-64 overflow-auto border border-line bg-canvas shadow-xl"
        >
          {loading && visible.length === 0 && (
            <li className="px-3 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              Ищу…
            </li>
          )}
          {!loading && visible.length === 0 && (
            <li className="px-3 py-2 text-xs text-ink-muted">Ничего не найдено</li>
          )}
          {visible.map((option, index) => (
            <li key={option.value} role="option" aria-selected={option.value === value}>
              <button
                type="button"
                onMouseDown={(event) => event.preventDefault()}
                onMouseEnter={() => setHighlight(index)}
                onClick={() => select(option.value)}
                title={option.title ?? option.label}
                className={`flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition-colors ${
                  index === highlight ? "bg-surface-2 text-ink" : "text-slate-200"
                } ${option.value === value ? "text-cyan" : ""}`}
              >
                <span className="truncate normal-case">{option.label}</span>
                {option.hint && (
                  <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.06em] text-slate-400">
                    {option.hint}
                  </span>
                )}
              </button>
            </li>
          ))}
          {filteredCount > visible.length && (
            <li className="border-t border-line px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
              Показано {visible.length} из {filteredCount} — уточните запрос
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
