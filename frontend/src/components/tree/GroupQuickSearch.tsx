import { useEffect, useRef, useState } from "react";
import { GraduationCap, Search } from "lucide-react";
import { getStructureGroups, isAbortError, type StudyGroup } from "../../api";
import { toRussianErrorMessage } from "../../lib/errorMessages";
import { groupMetaLine } from "./LessonTypeBadges";

/**
 * Быстрый переход по шифру группы (Фаза 7B, уровень 1 дерева).
 * Debounce 250 мс, `GET /structure/groups?q=…`; выбор сразу открывает
 * уровень 3 выбранной группы.
 */
export default function GroupQuickSearch({
  onPick,
}: {
  onPick: (group: StudyGroup) => void;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<StudyGroup[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [open, setOpen] = useState(false);
  const blurTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (blurTimerRef.current !== null) {
        window.clearTimeout(blurTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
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
      getStructureGroups({ q: term, limit: 8 }, controller.signal)
        .then((data) => {
          if (!controller.signal.aborted) setResults(data.items);
        })
        .catch((requestError) => {
          if (!isAbortError(requestError) && !controller.signal.aborted) {
            setResults([]);
            setSearchError(toRussianErrorMessage(requestError, "generic"));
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
  }, [query, reloadKey]);

  const pick = (group: StudyGroup) => {
    setQuery("");
    setResults([]);
    setOpen(false);
    onPick(group);
  };

  return (
    <div className="tech-panel p-4">
      <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
        Быстрый переход по шифру группы
      </p>
      <div className="relative mt-2">
        <Search
          size={15}
          className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
        />
        <input
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onFocus={() => {
            if (blurTimerRef.current !== null) {
              window.clearTimeout(blurTimerRef.current);
              blurTimerRef.current = null;
            }
            setOpen(true);
          }}
          onBlur={() => {
            if (blurTimerRef.current !== null) {
              window.clearTimeout(blurTimerRef.current);
            }
            blurTimerRef.current = window.setTimeout(() => {
              blurTimerRef.current = null;
              setOpen(false);
            }, 150);
          }}
          className="tech-input pl-9"
          placeholder="М8О-202БВ-25 или 211"
          aria-label="Быстрый переход по шифру группы"
          autoComplete="off"
        />

        {open && query.trim().length >= 2 && (
          <ul className="absolute z-30 mt-1 max-h-72 w-full overflow-auto border border-line bg-canvas shadow-lg">
            {searching && results.length === 0 && (
              <li className="px-3 py-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                Ищу группу…
              </li>
            )}
            {!searching && searchError && (
              <li className="px-3 py-2 text-xs text-signal-red">
                <p>{searchError}</p>
                <button
                  type="button"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => setReloadKey((v) => v + 1)}
                  className="mt-1 underline hover:text-ink"
                >
                  Повторить
                </button>
              </li>
            )}
            {!searching && !searchError && results.length === 0 && (
              <li className="px-3 py-2 text-xs text-ink-dim">Ничего не нашли</li>
            )}
            {results.map((group) => (
              <li key={group.id}>
                <button
                  type="button"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => pick(group)}
                  className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition-colors hover:bg-surface-2"
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <GraduationCap size={13} className="shrink-0 text-cyan" />
                    <span className="truncate font-mono text-xs text-ink">{group.code}</span>
                  </span>
                  <span className="shrink-0 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-dim">
                    {groupMetaLine(group)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <p className="mt-2 text-[11px] leading-relaxed text-ink-dim">
        Например <span className="font-mono text-cyan">М8О-202БВ-25</span> или{" "}
        <span className="font-mono text-cyan">211</span> — подскажем группу и сразу откроем её
        предметы.
      </p>
    </div>
  );
}
