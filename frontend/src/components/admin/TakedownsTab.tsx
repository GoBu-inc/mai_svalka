import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AlertTriangle, Check, Copy, RefreshCw, Search, Trash2 } from "lucide-react";
import {
  AdminAuthError,
  deleteTakedownHash,
  fetchTakedownHashes,
  type TakedownHashItem,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import {
  getAdminCache,
  invalidateAdminCache,
  setAdminCache,
} from "../../lib/adminTabCache";
import { copyTextWithFallback } from "../../lib/clipboard";
import { useToast } from "../ToastProvider";
import TakedownAddForm from "./TakedownAddForm";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

interface TakedownsTabProps {
  onAuthError: (message: string) => void;
  onDataChanged: () => void;
}

interface TakedownsCacheValue {
  items: TakedownHashItem[];
  total: number;
}

const PAGE_SIZE = 25;

function takedownsCacheKey(query: string, offset: number): string {
  return `takedowns:${query}:${offset}`;
}

export default function TakedownsTab({ onAuthError, onDataChanged }: TakedownsTabProps) {
  const toast = useToast();
  const [queryInput, setQueryInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<TakedownHashItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const copiedTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (copiedTimerRef.current !== null) {
        window.clearTimeout(copiedTimerRef.current);
        copiedTimerRef.current = null;
      }
    };
  }, []);

  const load = useCallback(
    async (signal?: AbortSignal, force = false) => {
      const key = takedownsCacheKey(activeQuery, offset);
      if (!force) {
        const cached = getAdminCache<TakedownsCacheValue>(key);
        if (cached) {
          setItems(cached.items);
          setTotal(cached.total);
          setError(null);
          setLoading(false);
          return;
        }
      }

      setLoading(true);
      setError(null);
      try {
        const res = await fetchTakedownHashes(
          { q: activeQuery, limit: PAGE_SIZE, offset },
          signal,
        );
        if (offset > 0 && res.items.length === 0 && res.total > 0) {
          setTotal(res.total);
          setOffset(Math.max(0, Math.floor((res.total - 1) / PAGE_SIZE) * PAGE_SIZE));
          return;
        }
        setAdminCache<TakedownsCacheValue>(key, { items: res.items, total: res.total });
        setItems(res.items);
        setTotal(res.total);
      } catch (err) {
        if (isAbortError(err)) return;
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        setError(extractErrorMessage(err, "Не удалось загрузить реестр takedown_hashes."));
      } finally {
        setLoading(false);
      }
    },
    [activeQuery, offset, onAuthError],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleCopySha = async (item: TakedownHashItem) => {
    if (!item.sha256) return;
    const ok = await copyTextWithFallback(item.sha256);
    if (!mountedRef.current) return;
    if (!ok) {
      toast.error("Не удалось скопировать SHA-256 в буфер обмена.");
      return;
    }
    setCopiedId(item.id);
    if (copiedTimerRef.current !== null) {
      window.clearTimeout(copiedTimerRef.current);
    }
    copiedTimerRef.current = window.setTimeout(() => {
      copiedTimerRef.current = null;
      setCopiedId((prev) => (prev === item.id ? null : prev));
    }, 1500);
  };

  const handleSearch = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setOffset(0);
    setActiveQuery(queryInput.trim());
  };

  const handleDelete = async (id: number) => {
    if (confirmDeleteId !== id) {
      setConfirmDeleteId(id);
      return;
    }
    setDeletingId(id);
    try {
      await deleteTakedownHash(id);
      toast.success(`Запись #${id} удалена из takedown_hashes.`);
      setConfirmDeleteId(null);
      invalidateAdminCache("takedowns:");
      await load(undefined, true);
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка удаления записи."));
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <section className="space-y-4">
      <TakedownAddForm
        onAuthError={onAuthError}
        onSuccess={() => {
          invalidateAdminCache("takedowns:");
          if (offset !== 0) {
            setOffset(0);
          } else {
            void load(undefined, true);
          }
          onDataChanged();
        }}
      />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <form onSubmit={handleSearch} className="flex min-w-0 flex-1 items-center gap-2 sm:max-w-md">
          <div className="relative min-w-0 flex-1">
            <Search
              size={14}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
            />
            <input
              type="text"
              value={queryInput}
              onChange={(e) => setQueryInput(e.target.value)}
              placeholder="Поиск по sha256, dhash, причине или имени файла"
              className="tech-input py-1.5 pl-8 text-xs"
            />
          </div>
          <button type="submit" className="tech-btn-ghost px-3 py-1.5 text-xs">
            Найти
          </button>
          {activeQuery && (
            <button
              type="button"
              onClick={() => {
                setQueryInput("");
                setOffset(0);
                setActiveQuery("");
              }}
              className="tech-btn-ghost px-2.5 py-1.5 text-xs text-ink-muted"
            >
              Сбросить
            </button>
          )}
        </form>

        <div className="flex items-center gap-2">
          <span className="font-mono text-xs text-ink-dim">Всего: {total}</span>
          <button
            type="button"
            onClick={() => {
              invalidateAdminCache("takedowns:");
              void load(undefined, true);
            }}
            disabled={loading}
            className="tech-btn-ghost px-3 py-1.5 text-xs"
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
            Обновить
          </button>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 border border-signal-red/40 bg-signal-red/10 px-4 py-3 text-xs text-signal-red">
          <AlertTriangle size={15} className="shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && items.length === 0 ? (
        <div className="tech-panel p-6 text-sm text-ink-muted">Загрузка реестра...</div>
      ) : items.length === 0 ? (
        <div className="tech-panel p-8 text-center text-sm text-ink-muted">
          Записей в <span className="font-mono text-ink">takedown_hashes</span> нет.
        </div>
      ) : (
        <div className="tech-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[780px] border-collapse text-left text-xs">
              <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                <tr>
                  <th className="px-3 py-2.5">ID</th>
                  <th className="px-3 py-2.5">SHA-256</th>
                  <th className="px-3 py-2.5">dHash</th>
                  <th className="px-3 py-2.5">Причина</th>
                  <th className="px-3 py-2.5">Файл / материал</th>
                  <th className="px-3 py-2.5">Создано</th>
                  <th className="px-3 py-2.5 text-right">Удалить</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {items.map((row) => {
                  const isConfirm = confirmDeleteId === row.id;
                  const isDeleting = deletingId === row.id;
                  return (
                    <tr key={row.id} className="hover:bg-surface-2/60">
                      <td className="px-3 py-2.5 font-mono text-[#38BDF8]">#{row.id}</td>
                      <td className="px-3 py-2.5 font-mono text-ink">
                        {row.sha256 ? (
                          <div className="inline-flex items-center gap-1.5">
                            <span title={row.sha256}>
                              {row.sha256.slice(0, 12)}…{row.sha256.slice(-6)}
                            </span>
                            <button
                              type="button"
                              onClick={() => void handleCopySha(row)}
                              aria-label="Скопировать SHA-256"
                              className="p-0.5 text-ink-dim hover:text-[#38BDF8]"
                            >
                              {copiedId === row.id ? <Check size={13} /> : <Copy size={13} />}
                            </button>
                          </div>
                        ) : (
                          <span className="text-ink-dim">—</span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-ink-muted">
                        {row.dhash || "—"}
                      </td>
                      <td className="max-w-[260px] break-words px-3 py-2.5 text-ink">
                        {row.reason}
                      </td>
                      <td className="px-3 py-2.5 text-ink-muted">
                        <div className="max-w-[180px] truncate">{row.original_filename || "—"}</div>
                        {row.source_material_id !== null && (
                          <div className="font-mono text-[10px] text-ink-dim">
                            material #{row.source_material_id}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-ink-muted">
                        {formatAdminDate(row.created_at)}
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={isDeleting}
                            onClick={() => void handleDelete(row.id)}
                            className={`inline-flex items-center gap-1 rounded-[2px] border px-2 py-1 text-[11px] font-medium transition-colors disabled:opacity-50 ${
                              isConfirm
                                ? "border-signal-red bg-signal-red text-white"
                                : "border-signal-red/40 bg-signal-red/10 text-signal-red hover:bg-signal-red/20"
                            }`}
                          >
                            <Trash2 size={12} />
                            {isConfirm ? "Точно?" : "Удалить"}
                          </button>
                          {isConfirm && (
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteId(null)}
                              className="rounded-[2px] border border-line px-1.5 py-1 text-[11px] text-ink-muted hover:text-ink"
                            >
                              Нет
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {total > PAGE_SIZE && (
            <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-ink-muted">
              <span className="font-mono">
                {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} из {total}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={offset === 0}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                  className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
                >
                  Назад
                </button>
                <button
                  type="button"
                  disabled={offset + PAGE_SIZE >= total}
                  onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                  className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
                >
                  Вперёд
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
