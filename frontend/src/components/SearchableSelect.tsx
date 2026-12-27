import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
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

interface MenuPlacement {
  openUp: boolean;
  maxHeight: number;
}

/**
 * Доступный селект с поиском и адаптивным flip вверх/вниз в пределах viewport (`VIS-002`, `FE-UI-010`).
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
  const listboxId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [highlight, setHighlight] = useState(0);
  const [placement, setPlacement] = useState<MenuPlacement>({ openUp: false, maxHeight: 256 });

  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);
  const onSearchRef = useRef(onSearch);
  const lastSentQueryRef = useRef("");
  onSearchRef.current = onSearch;

  const selected = useMemo(
    () => options.find((option) => option.value === value) ?? null,
    [options, value],
  );

  // Серверный поиск с debounce 250 мс (только когда список открыт).
  useEffect(() => {
    if (!open || !onSearchRef.current) return;
    const term = query.trim();
    const timer = window.setTimeout(() => {
      lastSentQueryRef.current = term;
      onSearchRef.current?.(term);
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

  const updatePlacement = useCallback(() => {
    const node = rootRef.current;
    if (!node || typeof window === "undefined") return;
    const rect = node.getBoundingClientRect();
    const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - 12);
    const spaceAbove = Math.max(0, rect.top - 12);
    const openUp = spaceBelow < 200 && spaceAbove > spaceBelow;
    const available = openUp ? spaceAbove : spaceBelow;
    const maxHeight = Math.max(120, Math.min(256, Math.floor(available)));
    setPlacement((prev) =>
      prev.openUp === openUp && prev.maxHeight === maxHeight ? prev : { openUp, maxHeight },
    );
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePlacement();
    window.addEventListener("resize", updatePlacement);
    window.addEventListener("scroll", updatePlacement, true);
    return () => {
      window.removeEventListener("resize", updatePlacement);
      window.removeEventListener("scroll", updatePlacement, true);
    };
  }, [open, updatePlacement]);

  const close = useCallback(() => {
    setOpen(false);
    setQuery("");
    if (onSearchRef.current && lastSentQueryRef.current !== "") {
      lastSentQueryRef.current = "";
      onSearchRef.current("");
    }
  }, []);

  // Клик снаружи закрывает список и сбрасывает внешний поиск.
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | TouchEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        close();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("touchstart", onPointerDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("touchstart", onPointerDown);
    };
  }, [open, close]);

  // Сброс подсветки при смене запроса/открытии.
  useEffect(() => {
    setHighlight(0);
  }, [query, open]);

  // Подсвеченный пункт всегда в зоне видимости.
  useEffect(() => {
    if (!open) return;
    const nodes = listRef.current?.querySelectorAll<HTMLElement>('[role="option"]');
    nodes?.[highlight]?.scrollIntoView?.({ block: "nearest" });
  }, [highlight, open, visible]);

  const openList = () => {
    if (disabled) return;
    setOpen(true);
    setQuery("");
  };

  const select = (next: string) => {
    onChange(next);
    close();
  };

  const clear = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    onChange("");
    close();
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
  const activeOptionId =
    open && visible.length > 0 && highlight >= 0 && highlight < visible.length
      ? `${listboxId}-opt-${highlight}`
      : undefined;

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <div className="relative">
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-controls={open ? listboxId : undefined}
          aria-activedescendant={activeOptionId}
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
          className="tech-input pr-12 text-ink placeholder:text-ink-dim disabled:cursor-not-allowed disabled:opacity-50"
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
          id={listboxId}
          role="listbox"
          aria-label={ariaLabel ?? emptyLabel}
          style={{ maxHeight: `${placement.maxHeight}px` }}
          className={`absolute left-0 right-0 z-40 overflow-auto border border-line bg-canvas shadow-xl ${
            placement.openUp ? "bottom-full mb-1" : "top-full mt-1"
          }`}
        >
          {loading && visible.length === 0 && (
            <li className="px-3 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              Ищу…
            </li>
          )}
          {!loading && visible.length === 0 && (
            <li className="px-3 py-2 text-xs text-ink-muted">Ничего не найдено</li>
          )}
          {visible.map((option, index) => {
            const optionId = `${listboxId}-opt-${index}`;
            const isSelected = option.value === value;
            const isHighlighted = index === highlight;
            return (
              <li
                key={option.value}
                id={optionId}
                role="option"
                aria-selected={isSelected}
                tabIndex={-1}
                onMouseDown={(event) => event.preventDefault()}
                onMouseEnter={() => setHighlight(index)}
                onClick={() => select(option.value)}
                title={option.title ?? option.label}
                className={`flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-2 text-left text-xs transition-colors ${
                  isHighlighted ? "bg-surface-2 text-ink" : "text-ink-muted"
                } ${isSelected ? "text-cyan" : ""}`}
              >
                <span className="truncate normal-case">{option.label}</span>
                {option.hint && (
                  <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                    {option.hint}
                  </span>
                )}
              </li>
            );
          })}
          {filteredCount > visible.length && (
            <li className="border-t border-line px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              Показано {visible.length} из {filteredCount} — уточните запрос
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
