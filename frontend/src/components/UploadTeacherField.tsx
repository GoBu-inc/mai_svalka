import { useEffect, useRef, useState } from "react";
import { getAutocomplete, isAbortError, type AutocompleteItem } from "@/api";

interface UploadTeacherFieldProps {
  value: string;
  teacherId: string;
  onChangeValue: (value: string) => void;
  onSelectTeacher: (label: string, id: string) => void;
}

/** Поле ввода преподавателя с живым автодополнением для формы загрузки материала. */
export default function UploadTeacherField({
  value,
  teacherId,
  onChangeValue,
  onSelectTeacher,
}: UploadTeacherFieldProps) {
  const [suggestions, setSuggestions] = useState<AutocompleteItem[]>([]);
  const [open, setOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState(-1);
  const boxRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(event.target as Node)) {
        setOpen(false);
        setActiveIdx(-1);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  useEffect(() => {
    const trimmed = value.trim();
    if (trimmed.length < 2) {
      setSuggestions([]);
      setActiveIdx(-1);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      getAutocomplete("teachers", trimmed, 6, controller.signal)
        .then((data) => {
          setSuggestions(data.items);
          setActiveIdx(-1);
        })
        .catch((requestError) => {
          if (!isAbortError(requestError)) setSuggestions([]);
        });
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [value]);

  return (
    <div ref={boxRef} className="relative block">
      <label
        htmlFor="upload-teacher-input"
        className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400"
      >
        Преподаватель
      </label>
      <input
        id="upload-teacher-input"
        role="combobox"
        aria-expanded={open && suggestions.length > 0}
        aria-controls="upload-teacher-listbox"
        aria-autocomplete="list"
        aria-activedescendant={
          open && activeIdx >= 0 && suggestions[activeIdx]
            ? `upload-teacher-opt-${suggestions[activeIdx].id}`
            : undefined
        }
        value={value}
        onFocus={() => {
          if (suggestions.length > 0) setOpen(true);
        }}
        onChange={(event) => {
          onChangeValue(event.target.value);
          setOpen(true);
          setActiveIdx(-1);
        }}
        onKeyDown={(event) => {
          if (!open || suggestions.length === 0) {
            if (event.key === "Escape") setOpen(false);
            return;
          }
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setActiveIdx((prev) => (prev < suggestions.length - 1 ? prev + 1 : 0));
          } else if (event.key === "ArrowUp") {
            event.preventDefault();
            setActiveIdx((prev) => (prev > 0 ? prev - 1 : suggestions.length - 1));
          } else if (event.key === "Enter" && activeIdx >= 0) {
            event.preventDefault();
            const picked = suggestions[activeIdx];
            if (picked) {
              onSelectTeacher(picked.label, String(picked.id));
              setOpen(false);
              setActiveIdx(-1);
            }
          } else if (event.key === "Escape") {
            setOpen(false);
            setActiveIdx(-1);
          }
        }}
        className="tech-input placeholder:text-slate-500"
        placeholder="Например: Афонин А.А."
        maxLength={200}
        autoComplete="off"
      />
      {open && suggestions.length > 0 && (
        <ul
          id="upload-teacher-listbox"
          role="listbox"
          aria-label="Подсказки преподавателей"
          className="absolute left-0 right-0 top-full z-20 mt-1 max-h-56 overflow-y-auto border border-line-strong bg-surface shadow-xl"
        >
          {suggestions.map((item, idx) => {
            const selected = String(item.id) === teacherId;
            const active = idx === activeIdx;
            return (
              <li
                key={item.id}
                id={`upload-teacher-opt-${item.id}`}
                role="option"
                aria-selected={selected || active}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => {
                  onSelectTeacher(item.label, String(item.id));
                  setOpen(false);
                  setActiveIdx(-1);
                }}
                className={`cursor-pointer px-3 py-2 text-xs transition-colors ${
                  active
                    ? "bg-mai/15 text-ink"
                    : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                }`}
              >
                <div className="truncate font-medium text-ink">{item.label}</div>
                {item.extra && (
                  <div className="truncate text-[11px] text-ink-dim">{item.extra}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
