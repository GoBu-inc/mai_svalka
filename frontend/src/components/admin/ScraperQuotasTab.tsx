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
import { getInstitutes } from "../../api/tree";
import type { Institute } from "../../api/types";
import { getAdminCache, invalidateAdminCache, setAdminCache } from "../../lib/adminTabCache";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "../ToastProvider";
import DeepSeekQuotaCards from "./DeepSeekQuotaCards";
import ScraperSourcesTable from "./ScraperSourcesTable";
import SourceCenterDiscoveryPanel from "./SourceCenterDiscoveryPanel";
import SourceCenterReposPanel from "./SourceCenterReposPanel";
import SourceCenterTgPanel from "./SourceCenterTgPanel";
import { extractErrorMessage, formatAdminDate, formatDurationSec } from "./adminFormat";

type SubTabKey = "overview" | "sites" | "repos" | "tg" | "discovery";

const SCRAPER_CACHE_KEY = "scraper:overview";

interface ScraperCacheValue {
  health: ScraperHealthResponse;
  alerts: ScraperAlertsStatus;
  sources: ScraperSource[];
  runs: ScraperRun[];
  discovered: DiscoveredSummary;
  institutes: Institute[];
}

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
  const [subTab, setSubTab] = useState<SubTabKey>("overview");
  const [health, setHealth] = useState<ScraperHealthResponse | null>(null);
  const [alerts, setAlerts] = useState<ScraperAlertsStatus | null>(null);
  const [sources, setSources] = useState<ScraperSource[]>([]);
  const [runs, setRuns] = useState<ScraperRun[]>([]);
  const [discovered, setDiscovered] = useState<DiscoveredSummary | null>(null);
  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [confirmAction, setConfirmAction] = useState<{ sourceId: number; kind: "run" | "toggle" } | null>(null);
  const [busySourceId, setBusySourceId] = useState<number | null>(null);

  const load = useCallback(async (signal?: AbortSignal, force = false) => {
    if (!force) {
      const cached = getAdminCache<ScraperCacheValue>(SCRAPER_CACHE_KEY);
      if (cached) {
        setHealth(cached.health);
        setAlerts(cached.alerts);
        setSources(cached.sources);
        setRuns(cached.runs);
        setDiscovered(cached.discovered);
        setInstitutes(cached.institutes);
        setError(null);
        setLoading(false);
        return;
      }
    }

    setLoading(true);
    setError(null);
    try {
      const [h, a, s, r, d, insts] = await Promise.all([
        fetchScraperHealth(signal),
        fetchScraperAlertsStatus(signal),
        fetchScraperSources(signal),
        fetchScraperRuns(20, signal),
        fetchDiscoveredSummary(24, signal),
        getInstitutes(signal).catch(() => [] as Institute[]),
      ]);
      setAdminCache<ScraperCacheValue>(SCRAPER_CACHE_KEY, {
        health: h,
        alerts: a,
        sources: s,
        runs: r,
        discovered: d,
        institutes: insts,
      });
      setHealth(h);
      setAlerts(a);
      setSources(s);
      setRuns(r);
      setDiscovered(d);
      setInstitutes(insts);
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
  }, [onAuthError]);

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleChildChanged = useCallback(() => {
    invalidateAdminCache("scraper:");
    void load(undefined, true);
  }, [load]);

  const sourceNamesById = useMemo(
    () => new Map(sources.map((s) => [s.id, s.display_title || s.name])),
    [sources],
  );

  const handleSourceAction = async (source: ScraperSource, kind: "run" | "toggle") => {
    if (confirmAction?.sourceId !== source.id || confirmAction.kind !== kind) {
      setConfirmAction({ sourceId: source.id, kind });
      return;
    }
    setBusySourceId(source.id);
    try {
      if (kind === "run") {
        await triggerScraperSourceRun(source.id);
        toast.success(`Запрошен обход источника «${source.display_title || source.name}».`);
      } else {
        const updated = await toggleScraperSourceActive(source.id, !source.is_active);
        toast.success(`Источник «${updated.display_title || updated.name}» ${updated.is_active ? "включён" : "отключён"}.`);
      }
      setConfirmAction(null);
      invalidateAdminCache("scraper:");
      await load(undefined, true);
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Не удалось выполнить операцию с источником."));
    } finally {
      setBusySourceId(null);
    }
  };

  const details = health?.details;
  const scraperOk = alerts ? alerts.scraper_ok : health?.scraper === "ok";
  const pipeLock = alerts?.pipeline_lock_age_sec ?? details?.pipeline_lock_age_sec;
  const tgLock = alerts?.telegram_lock_age_sec ?? details?.telegram_lock_age_sec;

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="tech-kicker text-[#38BDF8]">SOURCES CENTER &amp; DEEPSEEK // {budget.date || "MSK"}</p>
          <h2 className="mt-0.5 text-sm font-semibold text-ink">Центр источников, квоты DeepSeek и статус скрапера</h2>
        </div>
        <button
          type="button"
          onClick={() => { setConfirmAction(null); invalidateAdminCache("scraper:"); onRefreshOverview(); void load(undefined, true); }}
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

      <Tabs value={subTab} onValueChange={(next) => setSubTab(next as SubTabKey)} className="space-y-4">
        <TabsList aria-label="Подвкладки центра источников" className="no-scrollbar flex w-full min-w-0 flex-nowrap items-center justify-start gap-1 overflow-x-auto">
          <TabsTrigger value="overview" className="shrink-0">Обзор</TabsTrigger>
          <TabsTrigger value="sites" className="shrink-0">Сайты</TabsTrigger>
          <TabsTrigger value="repos" className="shrink-0">GitHub и GitLab</TabsTrigger>
          <TabsTrigger value="tg" className="shrink-0">Telegram-каналы и группы</TabsTrigger>
          <TabsTrigger value="discovery" className="shrink-0">Журнал Discovery ({discovered?.total_candidates ?? 0})</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="mt-0 space-y-4">
          <DeepSeekQuotaCards budget={budget} />
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="tech-panel space-y-2.5 p-4">
              <div className="flex items-center justify-between">
                <span className="flex items-center gap-2 font-mono text-xs uppercase text-ink">
                  <Activity size={15} className="text-[#38BDF8]" /> Здоровье скрапера
                </span>
                <span className={`tech-badge ${scraperOk ? "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald" : "border-signal-red/40 bg-signal-red/10 text-signal-red"}`}>
                  {scraperOk ? "HEALTHY" : health?.scraper || "ERROR"}
                </span>
              </div>
              <dl className="grid grid-cols-2 gap-2 text-xs">
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Последний тик</dt><dd className="font-mono text-ink">{formatAdminDate(details?.last_tick)}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Активных источников</dt><dd className="font-mono text-ink">{details?.sources_active ?? sources.filter((s) => s.is_active).length}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">pipeline.lock</dt><dd className="font-mono text-ink">{pipeLock !== null && pipeLock !== undefined ? formatDurationSec(pipeLock) : "свободен"}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">telegram.lock</dt><dd className="font-mono text-ink">{tgLock !== null && tgLock !== undefined ? formatDurationSec(tgLock) : "свободен"}</dd></div>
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
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Новые кандидаты</dt><dd className="font-mono text-lg font-bold text-[#38BDF8]">{discovered?.new_candidates ?? 0}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Всего кандидатов</dt><dd className="font-mono text-lg font-bold text-ink">{discovered?.total_candidates ?? 0}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Авто-одобрено</dt><dd className="font-mono text-signal-emerald">{discovered?.auto_approved ?? 0}</dd></div>
                <div><dt className="font-mono text-[10px] uppercase text-ink-dim">Авто-отклонено</dt><dd className="font-mono text-ink-muted">{discovered?.auto_rejected ?? 0}</dd></div>
              </dl>
            </div>
          </div>

          {runs.length > 0 && (
            <div className="tech-panel overflow-hidden">
              <div className="border-b border-line px-4 py-2.5"><h3 className="font-mono text-xs uppercase tracking-[0.08em] text-ink">Последние запуски ({runs.length})</h3></div>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] border-collapse text-left text-xs">
                  <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase text-ink-dim">
                    <tr><th className="px-3 py-2">Run</th><th className="px-3 py-2">Источник</th><th className="px-3 py-2">Статус</th><th className="px-3 py-2">Старт</th><th className="px-3 py-2">Стр. / созд.</th></tr>
                  </thead>
                  <tbody className="divide-y divide-line/70">
                    {runs.map((run) => (
                      <tr key={run.id} className="hover:bg-surface-2/60">
                        <td className="px-3 py-2 font-mono text-[#38BDF8]">#{run.id}</td>
                        <td className="px-3 py-2">
                          <div className="max-w-[220px] truncate text-ink">{sourceNamesById.get(run.source_id) ?? `#${run.source_id}`}</div>
                          {run.error_summary && <div className="max-w-[260px] truncate font-mono text-[10px] text-signal-red" title={run.error_summary}>{run.error_summary}</div>}
                        </td>
                        <td className="px-3 py-2 font-mono text-ink">{run.status}</td>
                        <td className="px-3 py-2 font-mono text-ink-muted">{formatAdminDate(run.started_at)}</td>
                        <td className="px-3 py-2 font-mono text-ink-muted">{run.pages_scanned} / +{run.items_created}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </TabsContent>

        <TabsContent value="sites" className="mt-0">
          <ScraperSourcesTable sources={sources} busySourceId={busySourceId} confirmAction={confirmAction} onTriggerRun={(src) => void handleSourceAction(src, "run")} onToggleActive={(src) => void handleSourceAction(src, "toggle")} onCancelConfirm={() => setConfirmAction(null)} onSourceAdded={handleChildChanged} onAuthError={onAuthError} />
        </TabsContent>
        <TabsContent value="repos" className="mt-0">
          <SourceCenterReposPanel onAuthError={onAuthError} />
        </TabsContent>
        <TabsContent value="tg" className="mt-0">
          <SourceCenterTgPanel sources={sources} institutes={institutes} busySourceId={busySourceId} confirmAction={confirmAction} onTriggerRun={(src) => void handleSourceAction(src, "run")} onToggleActive={(src) => void handleSourceAction(src, "toggle")} onCancelConfirm={() => setConfirmAction(null)} onChanged={handleChildChanged} onAuthError={onAuthError} />
        </TabsContent>
        <TabsContent value="discovery" className="mt-0">
          <SourceCenterDiscoveryPanel summary={discovered} onAuthError={onAuthError} onChanged={handleChildChanged} />
        </TabsContent>
      </Tabs>
    </section>
  );
}
