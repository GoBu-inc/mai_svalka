import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, RefreshCw } from "lucide-react";
import {
  AdminAuthError,
  fetchDiscoveredSummary,
  fetchScraperAlertsStatus,
  fetchScraperHealth,
  fetchScraperRuns,
  fetchScraperSources,
  toggleScraperSourceActive,
  triggerScraperSourceRun,
  type AdminLlmBudget,
  type DiscoveredSummary,
  type ScraperAlertsStatus,
  type ScraperHealthResponse,
  type ScraperRun,
  type ScraperSource,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import { useToast } from "../ToastProvider";
import DeepSeekQuotaCards from "./DeepSeekQuotaCards";
import ScraperSourcesTable from "./ScraperSourcesTable";
import { extractErrorMessage, formatAdminDate, formatDurationSec } from "./adminFormat";

interface ScraperQuotasTabProps {
  budget: AdminLlmBudget;
  onAuthError: (message: string) => void;
  onRefreshOverview: () => void;
}

export default function ScraperQuotasTab({
  budget,
  onAuthError,
  onRefreshOverview,
}: ScraperQuotasTabProps) {
  const toast = useToast();
  const [health, setHealth] = useState<ScraperHealthResponse | null>(null);
  const [alerts, setAlerts] = useState<ScraperAlertsStatus | null>(null);
  const [sources, setSources] = useState<ScraperSource[]>([]);
  const [runs, setRuns] = useState<ScraperRun[]>([]);
  const [discovered, setDiscovered] = useState<DiscoveredSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [confirmAction, setConfirmAction] = useState<{
    sourceId: number;
    kind: "run" | "toggle";
  } | null>(null);
  const [busySourceId, setBusySourceId] = useState<number | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const [h, a, s, r, d] = await Promise.all([
          fetchScraperHealth(signal),
          fetchScraperAlertsStatus(signal),
          fetchScraperSources(signal),
          fetchScraperRuns(20, signal),
          fetchDiscoveredSummary(24, signal),
        ]);
        setHealth(h);
        setAlerts(a);
        setSources(s);
        setRuns(r);
        setDiscovered(d);
      } catch (err) {
        if (isAbortError(err)) return;
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        setError(extractErrorMessage(err, "Не удалось загрузить данные скрапера."));
      } finally {
        setLoading(false);
      }
    },
    [onAuthError],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const sourceNamesById = useMemo(() => {
    const map = new Map<number, string>();
    for (const s of sources) {
      map.set(s.id, s.name);
    }
    return map;
  }, [sources]);

  const handleTriggerRun = async (source: ScraperSource) => {
    if (confirmAction?.sourceId !== source.id || confirmAction.kind !== "run") {
      setConfirmAction({ sourceId: source.id, kind: "run" });
      return;
    }
    setBusySourceId(source.id);
    try {
      await triggerScraperSourceRun(source.id);
      toast.success(`Запрошен обход источника «${source.name}».`);
      setConfirmAction(null);
      await load();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Не удалось запустить источник."));
    } finally {
      setBusySourceId(null);
    }
  };

  const handleToggleActive = async (source: ScraperSource) => {
    if (confirmAction?.sourceId !== source.id || confirmAction.kind !== "toggle") {
      setConfirmAction({ sourceId: source.id, kind: "toggle" });
      return;
    }
    setBusySourceId(source.id);
    try {
      const updated = await toggleScraperSourceActive(source.id, !source.is_active);
      toast.success(
        `Источник «${updated.name}» ${updated.is_active ? "включён" : "отключён"}.`,
      );
      setConfirmAction(null);
      await load();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Не удалось изменить статус источника."));
    } finally {
      setBusySourceId(null);
    }
  };

  const details = health?.details;
  const scraperOk = alerts ? alerts.scraper_ok : health?.scraper === "ok";
  const pipelineLockAge = alerts?.pipeline_lock_age_sec ?? details?.pipeline_lock_age_sec;
  const telegramLockAge = alerts?.telegram_lock_age_sec ?? details?.telegram_lock_age_sec;

  return (
    <section className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="tech-kicker text-[#38BDF8]">DEEPSEEK QUOTAS // {budget.date || "MSK"}</p>
          <h2 className="mt-0.5 text-sm font-semibold text-ink">
            Суточный расход DeepSeek и статус скрапера
          </h2>
        </div>
        <button
          type="button"
          onClick={() => {
            setConfirmAction(null);
            onRefreshOverview();
            void load();
          }}
          disabled={loading}
          className="tech-btn-ghost px-3 py-1.5 text-xs"
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          Обновить
        </button>
      </div>

      <DeepSeekQuotaCards budget={budget} />

      {error && (
        <div className="flex items-center gap-2 border border-signal-red/40 bg-signal-red/10 px-4 py-3 text-xs text-signal-red">
          <AlertTriangle size={15} className="shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="tech-panel space-y-2.5 p-4">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-2 font-mono text-xs uppercase text-ink">
              <Activity size={15} className="text-[#38BDF8]" />
              Здоровье скрапера
            </span>
            <span
              className={`tech-badge ${
                scraperOk
                  ? "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald"
                  : "border-signal-red/40 bg-signal-red/10 text-signal-red"
              }`}
            >
              {scraperOk ? "HEALTHY" : health?.scraper || "ERROR"}
            </span>
          </div>
          <dl className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Последний тик</dt>
              <dd className="font-mono text-ink">{formatAdminDate(details?.last_tick)}</dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Активных источников</dt>
              <dd className="font-mono text-ink">
                {details?.sources_active ?? sources.filter((s) => s.is_active).length}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">pipeline.lock</dt>
              <dd className="font-mono text-ink">
                {pipelineLockAge !== null && pipelineLockAge !== undefined
                  ? formatDurationSec(pipelineLockAge)
                  : "свободен"}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">telegram.lock</dt>
              <dd className="font-mono text-ink">
                {telegramLockAge !== null && telegramLockAge !== undefined
                  ? formatDurationSec(telegramLockAge)
                  : "свободен"}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Autoheal fast</dt>
              <dd className="font-mono text-ink">
                {formatAdminDate(details?.last_autoheal_fast_at)}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Discovery</dt>
              <dd className="font-mono text-ink">
                {details?.last_discovery_status || "—"} ({formatAdminDate(details?.last_discovery_at)})
              </dd>
            </div>
          </dl>
          {(health?.error || alerts?.scraper_error || details?.last_error) && (
            <p className="break-words rounded-[2px] border border-signal-red/40 bg-signal-red/10 p-2 font-mono text-[11px] text-signal-red">
              {health?.error || alerts?.scraper_error || details?.last_error}
            </p>
          )}
        </div>

        <div className="tech-panel space-y-2.5 p-4">
          <p className="font-mono text-xs uppercase text-ink">Discovery за 24 ч и очередь</p>
          <dl className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Новые кандидаты</dt>
              <dd className="font-mono text-lg font-bold text-[#38BDF8]">
                {discovered?.new_candidates ?? 0}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Всего кандидатов</dt>
              <dd className="font-mono text-lg font-bold text-ink">
                {discovered?.total_candidates ?? 0}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Авто-одобрено</dt>
              <dd className="font-mono text-signal-emerald">{discovered?.auto_approved ?? 0}</dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase text-ink-dim">Авто-отклонено</dt>
              <dd className="font-mono text-ink-muted">{discovered?.auto_rejected ?? 0}</dd>
            </div>
          </dl>
          {details?.web_discovery_cooldown_until && (
            <p className="font-mono text-[11px] text-signal-amber">
              Web discovery cooldown до: {formatAdminDate(details.web_discovery_cooldown_until)}
            </p>
          )}
        </div>
      </div>

      <ScraperSourcesTable
        sources={sources}
        busySourceId={busySourceId}
        confirmAction={confirmAction}
        onTriggerRun={(src) => void handleTriggerRun(src)}
        onToggleActive={(src) => void handleToggleActive(src)}
        onCancelConfirm={() => setConfirmAction(null)}
      />

      {runs.length > 0 && (
        <div className="tech-panel overflow-hidden">
          <div className="border-b border-line px-4 py-3">
            <h3 className="font-mono text-xs uppercase tracking-[0.08em] text-ink">
              Последние запуски ({runs.length})
            </h3>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] border-collapse text-left text-xs">
              <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase text-ink-dim">
                <tr>
                  <th className="px-3 py-2">Run</th>
                  <th className="px-3 py-2">Источник</th>
                  <th className="px-3 py-2">Статус</th>
                  <th className="px-3 py-2">Старт</th>
                  <th className="px-3 py-2">Страниц / создано</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {runs.map((run) => (
                  <tr key={run.id} className="hover:bg-surface-2/60">
                    <td className="px-3 py-2 font-mono text-[#38BDF8]">#{run.id}</td>
                    <td className="px-3 py-2">
                      <div className="max-w-[220px] truncate text-ink">
                        {sourceNamesById.get(run.source_id) ?? `#${run.source_id}`}
                      </div>
                      {run.error_summary && (
                        <div className="max-w-[260px] truncate font-mono text-[10px] text-signal-red" title={run.error_summary}>
                          {run.error_summary}
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2 font-mono text-ink">{run.status}</td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {formatAdminDate(run.started_at)}
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {run.pages_scanned} / +{run.items_created}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
