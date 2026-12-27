import { Fragment, useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import {
  AdminAuthError,
  fetchAdminOutbox,
  retryAllDeadOutbox,
  retryOutboxEvent,
  type OutboxEvent,
  type OutboxFilterStatus,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import {
  getAdminCache,
  invalidateAdminCache,
  setAdminCache,
} from "../../lib/adminTabCache";
import { useToast } from "../ToastProvider";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

interface OutboxDlqTabProps {
  onAuthError: (message: string) => void;
  onDataChanged: () => void;
}

interface OutboxCacheValue {
  counts: Record<string, number>;
  items: OutboxEvent[];
  total: number;
}

const STATUS_CARDS: { key: OutboxFilterStatus; label: string; accent: string }[] = [
  { key: "dead", label: "Dead (DLQ)", accent: "text-signal-red border-signal-red/40" },
  { key: "pending", label: "Pending", accent: "text-signal-amber border-signal-amber/40" },
  { key: "claimed", label: "Claimed", accent: "text-[#38BDF8] border-[#0EA5E9]/40" },
  { key: "done", label: "Done", accent: "text-signal-emerald border-signal-emerald/40" },
  { key: "all", label: "Все", accent: "text-ink border-line-strong" },
];

const PAGE_SIZE = 50;

function outboxCacheKey(filter: OutboxFilterStatus, offset: number): string {
  return `outbox:${filter}:${offset}`;
}

function statusBadge(st: string): string {
  switch (st) {
    case "dead":
      return "border-signal-red/40 bg-signal-red/10 text-signal-red";
    case "pending":
      return "border-signal-amber/40 bg-signal-amber/10 text-signal-amber";
    case "claimed":
      return "border-[#0EA5E9]/40 bg-[#0EA5E9]/10 text-[#38BDF8]";
    case "done":
      return "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald";
    default:
      return "border-line bg-surface-2 text-ink-muted";
  }
}

export default function OutboxDlqTab({ onAuthError, onDataChanged }: OutboxDlqTabProps) {
  const toast = useToast();
  const [filter, setFilter] = useState<OutboxFilterStatus>("dead");
  const [offset, setOffset] = useState(0);
  const [counts, setCounts] = useState<Record<string, number>>({
    dead: 0,
    pending: 0,
    claimed: 0,
    done: 0,
  });
  const [items, setItems] = useState<OutboxEvent[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [confirmRetryAll, setConfirmRetryAll] = useState(false);
  const [retryingAll, setRetryingAll] = useState(false);

  const load = useCallback(
    async (signal?: AbortSignal, force = false) => {
      const key = outboxCacheKey(filter, offset);
      if (!force) {
        const cached = getAdminCache<OutboxCacheValue>(key);
        if (cached) {
          setCounts(cached.counts);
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
        const res = await fetchAdminOutbox({ status: filter, limit: PAGE_SIZE, offset }, signal);
        if (offset > 0 && res.items.length === 0 && res.total > 0) {
          setCounts(res.counts_by_status);
          setTotal(res.total);
          setOffset(Math.max(0, Math.floor((res.total - 1) / PAGE_SIZE) * PAGE_SIZE));
          return;
        }
        setAdminCache<OutboxCacheValue>(key, {
          counts: res.counts_by_status,
          items: res.items,
          total: res.total,
        });
        setCounts(res.counts_by_status);
        setItems(res.items);
        setTotal(res.total);
      } catch (err) {
        if (isAbortError(err)) return;
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        setError(extractErrorMessage(err, "Не удалось загрузить события Outbox."));
      } finally {
        setLoading(false);
      }
    },
    [filter, offset, onAuthError],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleRetryOne = async (event: OutboxEvent) => {
    setBusyId(event.id);
    try {
      await retryOutboxEvent(event.id);
      toast.success(`Событие #${event.id} возвращено в pending.`);
      invalidateAdminCache("outbox:");
      await load(undefined, true);
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, `Не удалось повторить событие #${event.id}.`));
    } finally {
      setBusyId(null);
    }
  };

  const handleRetryAllDead = async () => {
    if (!confirmRetryAll) {
      setConfirmRetryAll(true);
      return;
    }
    setRetryingAll(true);
    try {
      const res = await retryAllDeadOutbox(200);
      toast.success(
        `Возвращено в pending: ${res.retried}${res.skipped_conflict ? `, пропущено конфликтов: ${res.skipped_conflict}` : ""}.`,
      );
      setConfirmRetryAll(false);
      invalidateAdminCache("outbox:");
      await load(undefined, true);
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка массового повтора dead-событий."));
    } finally {
      setRetryingAll(false);
    }
  };

  const allCount =
    (counts.dead ?? 0) + (counts.pending ?? 0) + (counts.claimed ?? 0) + (counts.done ?? 0);
  const deadCount = counts.dead ?? 0;

  return (
    <section className="space-y-4">
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
        {STATUS_CARDS.map((card) => {
          const val = card.key === "all" ? allCount : (counts[card.key] ?? 0);
          const active = filter === card.key;
          return (
            <button
              key={card.key}
              type="button"
              onClick={() => {
                setFilter(card.key);
                setOffset(0);
                setExpandedId(null);
                setConfirmRetryAll(false);
              }}
              className={`tech-panel flex flex-col items-start p-3 text-left transition-colors ${
                active ? `${card.accent} bg-surface-2` : "hover:border-line-strong"
              }`}
            >
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                {card.label}
              </span>
              <span className="mt-1 font-mono text-xl font-bold text-ink">{val}</span>
            </button>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={deadCount === 0 || retryingAll}
            onClick={() => void handleRetryAllDead()}
            className="inline-flex items-center gap-1.5 rounded-[3px] bg-[#0EA5E9] px-3 py-1.5 text-xs font-semibold text-[#05080E] transition-colors hover:bg-[#38BDF8] disabled:cursor-not-allowed disabled:opacity-45"
          >
            <RotateCcw size={14} />
            {confirmRetryAll
              ? `Подтвердить повтор ${deadCount > 200 ? `до 200 из ${deadCount}` : `всех dead (${deadCount})`}?`
              : `Повторить все dead (${deadCount > 200 ? `до 200 из ${deadCount}` : deadCount})`}
          </button>
          {confirmRetryAll && (
            <button
              type="button"
              onClick={() => setConfirmRetryAll(false)}
              className="tech-btn-ghost px-2.5 py-1.5 text-xs"
            >
              Отмена
            </button>
          )}
        </div>

        <button
          type="button"
          onClick={() => {
            setConfirmRetryAll(false);
            invalidateAdminCache("outbox:");
            void load(undefined, true);
          }}
          disabled={loading}
          className="tech-btn-ghost px-3 py-1.5 text-xs"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          Обновить
        </button>
      </div>

      {error && (
        <div className="flex items-center gap-2 border border-signal-red/40 bg-signal-red/10 px-4 py-3 text-xs text-signal-red">
          <AlertTriangle size={15} className="shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && items.length === 0 ? (
        <div className="tech-panel p-6 text-sm text-ink-muted">Загрузка Outbox...</div>
      ) : items.length === 0 ? (
        <div className="tech-panel p-8 text-center text-sm text-ink-muted">
          Событий в статусе <span className="font-mono text-ink">{filter}</span> нет.
        </div>
      ) : (
        <div className="tech-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[700px] border-collapse text-left text-xs">
              <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                <tr>
                  <th className="px-3 py-2.5">ID</th>
                  <th className="px-3 py-2.5">Тип</th>
                  <th className="px-3 py-2.5">Статус</th>
                  <th className="px-3 py-2.5">Попытки</th>
                  <th className="px-3 py-2.5">Создано</th>
                  <th className="px-3 py-2.5">Доступно с</th>
                  <th className="px-3 py-2.5 text-right">Действия</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {items.map((ev) => {
                  const isOpen = expandedId === ev.id;
                  const isBusy = busyId === ev.id;
                  return (
                    <Fragment key={ev.id}>
                      <tr className="hover:bg-surface-2/60">
                        <td className="px-3 py-2.5 font-mono text-[#38BDF8]">#{ev.id}</td>
                        <td className="px-3 py-2.5 font-mono text-ink">{ev.event_type}</td>
                        <td className="px-3 py-2.5">
                          <span className={`tech-badge ${statusBadge(ev.status)}`}>{ev.status}</span>
                        </td>
                        <td className="px-3 py-2.5 font-mono text-ink-muted">
                          {ev.attempts} / {ev.max_attempts}
                        </td>
                        <td className="px-3 py-2.5 font-mono text-ink-muted">
                          {formatAdminDate(ev.created_at)}
                        </td>
                        <td className="px-3 py-2.5 font-mono text-ink-muted">
                          {formatAdminDate(ev.available_at)}
                        </td>
                        <td className="px-3 py-2.5 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => setExpandedId(isOpen ? null : ev.id)}
                              className="inline-flex items-center gap-1 rounded-[2px] border border-line px-2 py-1 text-[11px] text-ink-muted hover:border-line-strong hover:text-ink"
                            >
                              {isOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                              Payload
                            </button>
                            {ev.status !== "done" && (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => void handleRetryOne(ev)}
                                className="inline-flex items-center gap-1 rounded-[2px] border border-[#0EA5E9]/50 bg-[#0EA5E9]/10 px-2 py-1 text-[11px] font-semibold text-[#38BDF8] hover:bg-[#0EA5E9]/20 disabled:opacity-50"
                              >
                                <RotateCcw size={12} />
                                Retry
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-[#060C16]">
                          <td colSpan={7} className="space-y-2 px-4 py-3">
                            {ev.dedup_key && (
                              <p className="break-all font-mono text-[11px] text-ink-muted">
                                dedup_key: <span className="text-ink">{ev.dedup_key}</span>
                              </p>
                            )}
                            {ev.last_error && (
                              <div className="rounded-[2px] border border-signal-red/40 bg-signal-red/10 p-2.5 font-mono text-[11px] text-signal-red">
                                {ev.last_error}
                              </div>
                            )}
                            <pre className="max-h-56 overflow-auto rounded-[2px] border border-line bg-canvas p-2.5 font-mono text-[11px] text-ink-muted">
                              {JSON.stringify(ev.payload, null, 2)}
                            </pre>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          {total > PAGE_SIZE && (
            <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-ink-muted">
              <span className="font-mono">
                Показано {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} из {total}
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
