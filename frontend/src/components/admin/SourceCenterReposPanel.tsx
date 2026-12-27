import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, ExternalLink, GitBranch, Play, Power, RefreshCw, Search } from "lucide-react";
import {
  AdminAuthError,
  fetchRepositories,
  runRepository,
  updateRepository,
  type TrackedRepository,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import { Badge } from "@/components/ui/badge";
import { useToast } from "../ToastProvider";
import SourceCenterAddForms from "./SourceCenterAddForms";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

type ProviderFilter = "all" | "github" | "gitlab";
type StatusFilter = "all" | "active" | "paused" | "error";

interface SourceCenterReposPanelProps {
  onAuthError: (message: string) => void;
}

const PAGE_SIZE = 30;

export default function SourceCenterReposPanel({ onAuthError }: SourceCenterReposPanelProps) {
  const toast = useToast();
  const [items, setItems] = useState<TrackedRepository[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [provider, setProvider] = useState<ProviderFilter>("all");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchRepositories({ provider, status, q: query.trim(), limit: PAGE_SIZE, offset }, signal);
      setItems(res.items);
      setTotal(res.total);
      setCounts(res.counts);
    } catch (err) {
      if (isAbortError(err)) return;
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      setError(extractErrorMessage(err, "Не удалось загрузить репозитории."));
    } finally {
      setLoading(false);
    }
  }, [provider, status, query, offset, onAuthError]);

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const handleRun = async (repo: TrackedRepository) => {
    setBusyId(repo.id);
    try {
      const res = await runRepository(repo.id);
      toast.success(res.queued ? `Репозиторий ${repo.full_name} поставлен в очередь обхода.` : `Очередь Redis недоступна для ${repo.full_name}.`);
    } catch (err) {
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      toast.error(extractErrorMessage(err, "Не удалось запустить обход репозитория."));
    } finally {
      setBusyId(null);
    }
  };

  const handleToggle = async (repo: TrackedRepository) => {
    setBusyId(repo.id);
    try {
      const updated = await updateRepository(repo.id, { is_active: !repo.is_active });
      toast.success(`Репозиторий ${updated.full_name} ${updated.is_active ? "включён" : "поставлен на паузу"}.`);
      await load();
    } catch (err) {
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      toast.error(extractErrorMessage(err, "Не удалось изменить статус репозитория."));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-4">
      <SourceCenterAddForms mode="repo" onAdded={() => void load()} onAuthError={onAuthError} />

      <div className="tech-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { key: "all", label: `Все (${counts.all ?? total})` },
                { key: "github", label: `GitHub (${counts.github ?? 0})` },
                { key: "gitlab", label: `GitLab (${counts.gitlab ?? 0})` },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => { setProvider(opt.key); setOffset(0); }}
                className={`rounded-[3px] border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  provider === opt.key ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]" : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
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
                placeholder="Поиск owner/repo"
                aria-label="Поиск репозиториев"
                className="tech-input w-44 py-1 pl-7 text-xs sm:w-52"
              />
            </div>
            {(
              [
                { key: "all", label: "Любой" },
                { key: "active", label: `Активные (${counts.active ?? 0})` },
                { key: "paused", label: `Пауза (${counts.paused ?? 0})` },
                { key: "error", label: `Ошибки (${counts.error ?? 0})` },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => { setStatus(opt.key); setOffset(0); }}
                className={`rounded-[3px] border px-2 py-1 text-[11px] font-medium transition-colors ${
                  status === opt.key ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]" : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
                }`}
              >
                {opt.label}
              </button>
            ))}
            <button type="button" onClick={() => void load()} disabled={loading} className="tech-btn-ghost px-2.5 py-1 text-xs" aria-label="Обновить список репозиториев">
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
            </button>
          </div>
        </div>

        {error && (
          <div className="flex items-center gap-2 border-b border-signal-red/40 bg-signal-red/10 px-4 py-2.5 text-xs text-signal-red">
            <AlertTriangle size={14} /><span>{error}</span>
          </div>
        )}

        {items.length === 0 && !loading ? (
          <div className="p-6 text-center text-xs text-ink-muted">Репозитории по заданным фильтрам не найдены.</div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[780px] border-collapse text-left text-xs">
              <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase text-ink-dim">
                <tr>
                  <th className="px-3 py-2.5">Репозиторий</th>
                  <th className="px-3 py-2.5">Ветка / SHA</th>
                  <th className="px-3 py-2.5">Скачано / Осталось / В каталоге</th>
                  <th className="px-3 py-2.5">Статус</th>
                  <th className="px-3 py-2.5 text-right">Управление</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {items.map((repo) => {
                  const isBusy = busyId === repo.id;
                  const shortSha = repo.last_commit_sha ? repo.last_commit_sha.slice(0, 7) : "—";
                  return (
                    <tr key={repo.id} className="hover:bg-surface-2/60">
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant={repo.provider === "gitlab" ? "warning" : "default"}>{repo.provider}</Badge>
                          <a href={repo.html_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-medium text-[#38BDF8] hover:underline">
                            <span>{repo.full_name}</span><ExternalLink size={11} />
                          </a>
                          {repo.is_seed && <Badge variant="secondary">seed</Badge>}
                          {repo.institute_number && <Badge variant="outline">И{repo.institute_number}</Badge>}
                        </div>
                        {repo.last_error && (
                          <div className="mt-1 max-w-[340px] truncate font-mono text-[10px] text-signal-red" title={repo.last_error}>{repo.last_error}</div>
                        )}
                      </td>
                      <td className="px-3 py-2 font-mono text-ink-muted">
                        <div className="inline-flex items-center gap-1"><GitBranch size={11} className="text-ink-dim" /><span>{repo.default_branch || "main"}</span></div>
                        <div className="text-[10px] text-ink-dim">{shortSha}</div>
                      </td>
                      <td className="px-3 py-2 font-mono text-ink">
                        <span>{repo.files_ingested}</span><span className="mx-1 text-ink-dim">/</span>
                        <span className={repo.pending_files_count > 0 ? "text-signal-amber" : "text-ink-muted"}>{repo.pending_files_count}</span>
                        <span className="mx-1 text-ink-dim">/</span>
                        <span className="text-signal-emerald">{repo.materials_published}</span>
                        {repo.files_total > 0 && <span className="ml-1.5 text-[10px] text-ink-dim">(всего {repo.files_total})</span>}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-1.5">
                          <Badge variant={repo.is_active ? "success" : "secondary"}>{repo.is_active ? "active" : "paused"}</Badge>
                          {repo.last_status && <span className="font-mono text-[10px] text-ink-dim">{repo.last_status}</span>}
                        </div>
                        <div className="mt-0.5 font-mono text-[10px] text-ink-dim">{formatAdminDate(repo.last_crawled_at)}</div>
                      </td>
                      <td className="px-3 py-2 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button type="button" disabled={isBusy} onClick={() => void handleRun(repo)} className="inline-flex items-center gap-1 rounded-[2px] border border-[#0EA5E9]/40 bg-[#0EA5E9]/10 px-2 py-1 text-[11px] font-medium text-[#38BDF8] hover:bg-[#0EA5E9]/20 disabled:opacity-50">
                            <Play size={11} /> Запустить
                          </button>
                          <button type="button" disabled={isBusy} onClick={() => void handleToggle(repo)} className="inline-flex items-center gap-1 rounded-[2px] border border-line px-2 py-1 text-[11px] font-medium text-ink-muted hover:border-line-strong hover:text-ink disabled:opacity-50">
                            <Power size={11} /> {repo.is_active ? "Пауза" : "Включить"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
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
