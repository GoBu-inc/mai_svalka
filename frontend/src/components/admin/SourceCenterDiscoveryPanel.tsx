import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Check, ExternalLink, RefreshCw, Search, X } from "lucide-react";
import {
  AdminAuthError,
  approveDiscovered,
  fetchDiscoveredPage,
  rejectDiscovered,
  type DiscoveredSourceItem,
  type DiscoveredSummary,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import { Badge } from "@/components/ui/badge";
import { useToast } from "../ToastProvider";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

type StatusTab = "candidate" | "approved" | "rejected" | "all";
type TypeFilter = "all" | "telegram" | "github" | "gitlab" | "website" | "cloud_folder";

interface SourceCenterDiscoveryPanelProps {
  summary: DiscoveredSummary | null;
  onAuthError: (message: string) => void;
  onChanged: () => void;
}

const PAGE_SIZE = 25;

export default function SourceCenterDiscoveryPanel({
  summary,
  onAuthError,
  onChanged,
}: SourceCenterDiscoveryPanelProps) {
  const toast = useToast();
  const [items, setItems] = useState<DiscoveredSourceItem[]>([]);
  const [total, setTotal] = useState(0);
  const [countsByStatus, setCountsByStatus] = useState<Record<string, number>>({});
  const [status, setStatus] = useState<StatusTab>("candidate");
  const [sourceType, setSourceType] = useState<TypeFilter>("all");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchDiscoveredPage(
        { status, source_type: sourceType, q: query.trim(), limit: PAGE_SIZE, offset },
        signal,
      );
      setItems(res.items);
      setTotal(res.total);
      setCountsByStatus(res.counts_by_status);
    } catch (err) {
      if (isAbortError(err)) return;
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      setError(extractErrorMessage(err, "Не удалось загрузить журнал Discovery."));
    } finally {
      setLoading(false);
    }
  }, [status, sourceType, query, offset, onAuthError]);

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleDecision = async (item: DiscoveredSourceItem, action: "approve" | "reject") => {
    setBusyId(item.id);
    try {
      if (action === "approve") {
        await approveDiscovered(item.id);
        toast.success(`Кандидат «${item.title || item.identifier}» одобрен и добавлен в сбор.`);
      } else {
        await rejectDiscovered(item.id);
        toast.info(`Кандидат «${item.title || item.identifier}» отклонён.`);
      }
      onChanged();
      await load();
    } catch (err) {
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      toast.error(extractErrorMessage(err, "Не удалось применить решение Discovery."));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="tech-panel p-3"><div className="font-mono text-[10px] uppercase text-ink-dim">Новые за 24 ч</div><div className="mt-0.5 font-mono text-lg font-bold text-[#38BDF8]">{summary?.new_candidates ?? 0}</div></div>
        <div className="tech-panel p-3"><div className="font-mono text-[10px] uppercase text-ink-dim">Кандидаты</div><div className="mt-0.5 font-mono text-lg font-bold text-ink">{countsByStatus.candidate ?? summary?.total_candidates ?? 0}</div></div>
        <div className="tech-panel p-3"><div className="font-mono text-[10px] uppercase text-ink-dim">Авто-одобрено (24 ч)</div><div className="mt-0.5 font-mono text-lg font-bold text-signal-emerald">{summary?.auto_approved ?? 0}</div></div>
        <div className="tech-panel p-3"><div className="font-mono text-[10px] uppercase text-ink-dim">Авто-отсеяно (24 ч)</div><div className="mt-0.5 font-mono text-lg font-bold text-ink-muted">{summary?.auto_rejected ?? 0}</div></div>
      </div>

      <div className="tech-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { key: "candidate", label: `Кандидаты (${countsByStatus.candidate ?? 0})` },
                { key: "approved", label: `Одобренные (${countsByStatus.approved ?? 0})` },
                { key: "rejected", label: `Отклонённые (${countsByStatus.rejected ?? 0})` },
                { key: "all", label: `Все (${countsByStatus.all ?? 0})` },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => { setStatus(opt.key); setOffset(0); }}
                className={`rounded-[3px] border px-2.5 py-1 text-[11px] font-medium ${
                  status === opt.key ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]" : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-dim" />
              <input
                type="text"
                value={query}
                onChange={(e) => { setQuery(e.target.value); setOffset(0); }}
                placeholder="Поиск по названию, URL..."
                aria-label="Поиск кандидатов Discovery"
                className="tech-input w-44 py-1 pl-7 text-xs sm:w-52"
              />
            </div>
            <button type="button" onClick={() => void load()} disabled={loading} className="tech-btn-ghost px-2.5 py-1 text-xs" aria-label="Обновить журнал Discovery">
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 border-b border-line/70 bg-surface-2/40 px-4 py-2">
          {(
            [
              { key: "all", label: "Все типы" },
              { key: "telegram", label: "Telegram" },
              { key: "github", label: "GitHub" },
              { key: "gitlab", label: "GitLab" },
              { key: "website", label: "Сайт" },
              { key: "cloud_folder", label: "Облако" },
            ] as const
          ).map((opt) => (
            <button
              key={opt.key}
              type="button"
              onClick={() => { setSourceType(opt.key); setOffset(0); }}
              className={`rounded-[2px] border px-2 py-0.5 font-mono text-[10px] uppercase ${
                sourceType === opt.key ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]" : "border-line bg-[#060C16] text-ink-dim hover:text-ink"
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>

        {error && (
          <div className="flex items-center gap-2 border-b border-signal-red/40 bg-signal-red/10 px-4 py-2.5 text-xs text-signal-red">
            <AlertTriangle size={14} /><span>{error}</span>
          </div>
        )}

        {items.length === 0 && !loading ? (
          <div className="p-6 text-center text-xs text-ink-muted">Кандидаты Discovery по выбранным фильтрам отсутствуют.</div>
        ) : (
          <div className="divide-y divide-line/70">
            {items.map((item) => {
              const meta = item.preview_meta;
              const filesCount = Number(meta.files ?? meta.file_count ?? 0);
              const markers = Array.isArray(meta.matched_markers) ? meta.matched_markers.map(String).slice(0, 4) : [];
              const samples = Array.isArray(meta.sample_files ?? meta.samples)
                ? ((meta.sample_files ?? meta.samples) as unknown[]).map(String).slice(0, 2)
                : [];
              const isBusy = busyId === item.id;
              const safeUrl = item.url && /^https?:\/\//i.test(item.url) ? item.url : null;
              return (
                <div key={item.id} className="flex flex-col gap-3 p-3.5 hover:bg-surface-2/50 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="default">{item.source_type}</Badge>
                      <Badge variant={item.score >= 55 ? "success" : "secondary"}>score {item.score}</Badge>
                      <span className="font-medium text-ink">{item.title || item.identifier}</span>
                      {item.decided_by && <Badge variant="outline">{item.decided_by}</Badge>}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px]">
                      {safeUrl ? (
                        <a href={safeUrl} target="_blank" rel="noopener noreferrer" className="inline-flex max-w-full items-center gap-1 truncate text-[#38BDF8] hover:underline">
                          <span className="truncate">{safeUrl}</span><ExternalLink size={11} className="shrink-0" />
                        </a>
                      ) : (
                        <span className="truncate text-ink-muted">{item.identifier}</span>
                      )}
                      {item.discovered_from && <span className="truncate text-ink-dim">откуда: {item.discovered_from}</span>}
                      <span className="text-ink-dim">{formatAdminDate(item.created_at)}</span>
                    </div>

                    {(filesCount > 0 || markers.length > 0 || samples.length > 0) && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {filesCount > 0 && <Badge variant="secondary">файлов: {filesCount}</Badge>}
                        {markers.map((m) => <Badge key={m} variant="outline">{m}</Badge>)}
                        {samples.map((s) => <Badge key={s} variant="secondary" className="max-w-[200px] truncate">{s}</Badge>)}
                      </div>
                    )}
                  </div>

                  {item.status !== "approved" && (
                    <div className="flex shrink-0 items-center gap-1.5">
                      <button type="button" disabled={isBusy} onClick={() => void handleDecision(item, "approve")} className="inline-flex items-center gap-1 rounded-[2px] border border-signal-emerald/40 bg-signal-emerald/10 px-2.5 py-1 text-[11px] font-medium text-signal-emerald hover:bg-signal-emerald/20 disabled:opacity-50">
                        <Check size={12} /> Одобрить
                      </button>
                      {item.status !== "rejected" && (
                        <button type="button" disabled={isBusy} onClick={() => void handleDecision(item, "reject")} className="inline-flex items-center gap-1 rounded-[2px] border border-signal-red/40 bg-signal-red/10 px-2.5 py-1 text-[11px] font-medium text-signal-red hover:bg-signal-red/20 disabled:opacity-50">
                          <X size={12} /> Отклонить
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-ink-muted">
            <span className="font-mono">{offset + 1}–{Math.min(offset + PAGE_SIZE, total)} из {total}</span>
            <div className="flex items-center gap-2">
              <button type="button" disabled={offset === 0} onClick={() => setOffset((v) => Math.max(0, v - PAGE_SIZE))} className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40">Назад</button>
              <button type="button" disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset((v) => v + PAGE_SIZE)} className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40">Вперёд</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
