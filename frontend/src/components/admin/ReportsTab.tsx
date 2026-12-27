import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  RefreshCw,
} from "lucide-react";
import {
  AdminAuthError,
  fetchAdminReports,
  resolveAdminReport,
  type AdminReport,
  type ReportKind,
  type ReportStatus,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import {
  getAdminCache,
  invalidateAdminCache,
  setAdminCache,
} from "../../lib/adminTabCache";
import { useToast } from "../ToastProvider";
import ReportResolvePanel, {
  EMPTY_RESOLVE_DRAFT,
  type ReportResolveDraft,
} from "./ReportResolvePanel";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";
import { DarkSelect } from "@/components/ui/select";

interface ReportsTabProps {
  onAuthError: (message: string) => void;
  onDataChanged: () => void;
}

const STATUS_OPTIONS: { value: ReportStatus; label: string }[] = [
  { value: "open", label: "open" },
  { value: "auto_quarantined", label: "auto_quarantined" },
  { value: "auto_fixed", label: "auto_fixed" },
  { value: "resolved", label: "resolved" },
  { value: "dismissed", label: "dismissed" },
];

const KIND_OPTIONS: { value: ReportKind; label: string }[] = [
  { value: "material_report", label: "Жалобы на материалы" },
  { value: "bug_report", label: "Баг-репорты" },
];

function reportsCacheKey(status: ReportStatus | "", kind: ReportKind | ""): string {
  return `reports:${status}:${kind}`;
}

function statusBadgeClass(status: ReportStatus): string {
  switch (status) {
    case "open":
      return "border-signal-amber/40 bg-signal-amber/10 text-signal-amber";
    case "auto_quarantined":
      return "border-signal-red/40 bg-signal-red/10 text-signal-red";
    case "auto_fixed":
    case "resolved":
      return "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald";
    default:
      return "border-line bg-surface-2 text-ink-muted";
  }
}

export default function ReportsTab({ onAuthError, onDataChanged }: ReportsTabProps) {
  const toast = useToast();
  const [statusFilter, setStatusFilter] = useState<ReportStatus | "">("");
  const [kindFilter, setKindFilter] = useState<ReportKind | "">("");
  const [items, setItems] = useState<AdminReport[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [resolvingId, setResolvingId] = useState<number | null>(null);
  const [draft, setDraft] = useState<ReportResolveDraft>(EMPTY_RESOLVE_DRAFT);
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal, force = false) => {
      const key = reportsCacheKey(statusFilter, kindFilter);
      if (!force) {
        const cached = getAdminCache<AdminReport[]>(key);
        if (cached) {
          setItems(cached);
          setError(null);
          setLoading(false);
          return;
        }
      }

      setLoading(true);
      setError(null);
      try {
        const rows = await fetchAdminReports(
          { status: statusFilter, kind: kindFilter, limit: 100 },
          signal,
        );
        setAdminCache(key, rows);
        setItems(rows);
      } catch (err) {
        if (isAbortError(err)) return;
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        setError(extractErrorMessage(err, "Не удалось загрузить обращения."));
      } finally {
        setLoading(false);
      }
    },
    [statusFilter, kindFilter, onAuthError],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const openResolve = (report: AdminReport) => {
    if (resolvingId === report.id) {
      setResolvingId(null);
      setDraft(EMPTY_RESOLVE_DRAFT);
      return;
    }
    setResolvingId(report.id);
    setDraft({
      resolutionNote: report.resolution_note ?? "",
      materialAction: "none",
      addToTakedownHashes: false,
    });
  };

  const submitResolve = async (report: AdminReport, nextStatus: "resolved" | "dismissed") => {
    setBusyId(report.id);
    try {
      const hasMaterial = report.material_id !== null;
      await resolveAdminReport(report.id, {
        status: nextStatus,
        resolution_note: draft.resolutionNote.trim(),
        restore_material: hasMaterial && draft.materialAction === "restore",
        quarantine_material: hasMaterial && draft.materialAction === "quarantine",
        delete_material: hasMaterial && draft.materialAction === "delete",
        add_to_takedown_hashes: hasMaterial && draft.addToTakedownHashes,
      });
      toast.success(
        nextStatus === "resolved"
          ? `Обращение #${report.id} закрыто (resolved).`
          : `Обращение #${report.id} отклонено (dismissed).`,
      );
      setResolvingId(null);
      setDraft(EMPTY_RESOLVE_DRAFT);
      invalidateAdminCache("reports:");
      await load(undefined, true);
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Не удалось обновить статус обращения."));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-[180px]">
            <DarkSelect
              ariaLabel="Фильтр статуса жалоб"
              value={statusFilter}
              onValueChange={(next) => setStatusFilter(next as ReportStatus | "")}
              options={STATUS_OPTIONS}
              emptyLabel="Все статусы"
              className="min-h-[34px] py-1 text-xs"
            />
          </div>

          <div className="w-[200px]">
            <DarkSelect
              ariaLabel="Фильтр типа обращений"
              value={kindFilter}
              onValueChange={(next) => setKindFilter(next as ReportKind | "")}
              options={KIND_OPTIONS}
              emptyLabel="Все типы"
              className="min-h-[34px] py-1 text-xs"
            />
          </div>

          <span className="font-mono text-xs text-ink-dim">Найдено: {items.length}</span>
        </div>

        <button
          type="button"
          onClick={() => {
            invalidateAdminCache("reports:");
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
        <div className="tech-panel p-6 text-sm text-ink-muted">Загрузка обращений...</div>
      ) : items.length === 0 ? (
        <div className="tech-panel p-8 text-center text-sm text-ink-muted">
          Обращений по выбранным фильтрам нет.
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((report) => {
            const isExpanded = expandedId === report.id;
            const isResolving = resolvingId === report.id;
            const hasMaterial = report.material_id !== null;
            return (
              <article key={report.id} className="tech-panel p-4 sm:p-5">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs text-[#38BDF8]">#{report.id}</span>
                      <span className={`tech-badge ${statusBadgeClass(report.status)}`}>
                        {report.status}
                      </span>
                      <span className="tech-badge border-line bg-surface-2 text-ink-muted">
                        {report.kind}
                      </span>
                      <span className="tech-badge border-cyan/30 bg-cyan/5 text-[#38BDF8]">
                        {report.category}
                      </span>
                      <span className="font-mono text-[11px] text-ink-dim">
                        {formatAdminDate(report.created_at)}
                      </span>
                    </div>
                    {hasMaterial && (
                      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                        <span className="text-ink-dim">Материал:</span>
                        <a
                          href={`/m/${report.material_id}`}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 font-medium text-[#38BDF8] hover:underline"
                        >
                          <span className="break-words">
                            #{report.material_id}
                            {report.material_title ? ` — ${report.material_title}` : ""}
                          </span>
                          <ExternalLink size={12} className="shrink-0" />
                        </a>
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => openResolve(report)}
                      className="rounded-[3px] border border-[#0EA5E9]/50 bg-[#0EA5E9]/10 px-2.5 py-1.5 text-xs font-medium text-[#38BDF8] transition-colors hover:bg-[#0EA5E9]/20"
                    >
                      {isResolving ? "Свернуть" : "Обработать"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setExpandedId(isExpanded ? null : report.id)}
                      className="tech-btn-ghost px-2.5 py-1.5 text-xs"
                    >
                      {isExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                      Детали
                    </button>
                  </div>
                </div>

                {report.description && (
                  <p className="mt-2.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink">
                    {report.description}
                  </p>
                )}

                {report.resolution_note && (
                  <p className="mt-2 border-l-2 border-signal-emerald/50 bg-signal-emerald/5 px-2.5 py-1.5 text-xs text-signal-emerald">
                    Решение: {report.resolution_note}
                  </p>
                )}

                {isExpanded && (
                  <div className="mt-3 space-y-2 border-t border-line pt-3 text-xs">
                    {report.page_url && (
                      <div className="break-all font-mono text-[11px] text-ink-muted">
                        URL: <span className="text-ink">{report.page_url}</span>
                      </div>
                    )}
                    {report.attachment_key && (
                      <div className="break-all font-mono text-[11px] text-ink-muted">
                        Вложение (MinIO): <span className="text-ink">{report.attachment_key}</span>
                      </div>
                    )}
                    {report.auto_action_log && (
                      <div>
                        <p className="mb-1 font-mono text-[10px] uppercase text-ink-dim">
                          auto_action_log
                        </p>
                        <pre className="max-h-48 overflow-auto rounded-[2px] border border-line bg-[#060C16] p-2.5 font-mono text-[11px] text-ink-muted">
                          {JSON.stringify(report.auto_action_log, null, 2)}
                        </pre>
                      </div>
                    )}
                    {report.client_meta && (
                      <div>
                        <p className="mb-1 font-mono text-[10px] uppercase text-ink-dim">
                          client_meta
                        </p>
                        <pre className="max-h-40 overflow-auto rounded-[2px] border border-line bg-[#060C16] p-2.5 font-mono text-[11px] text-ink-muted">
                          {JSON.stringify(report.client_meta, null, 2)}
                        </pre>
                      </div>
                    )}
                  </div>
                )}

                {isResolving && (
                  <ReportResolvePanel
                    hasMaterial={hasMaterial}
                    isBusy={busyId === report.id}
                    draft={draft}
                    onChange={setDraft}
                    onSubmit={(nextStatus) => void submitResolve(report, nextStatus)}
                    onCancel={() => {
                      setResolvingId(null);
                      setDraft(EMPTY_RESOLVE_DRAFT);
                    }}
                  />
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
