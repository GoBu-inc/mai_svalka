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
import { useToast } from "../ToastProvider";
import ReportResolvePanel, {
  EMPTY_RESOLVE_DRAFT,
  type ReportResolveDraft,
} from "./ReportResolvePanel";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

interface ReportsTabProps {
  onAuthError: (message: string) => void;
  onDataChanged: () => void;
}

const STATUS_OPTIONS: { value: ReportStatus | ""; label: string }[] = [
  { value: "", label: "Все статусы" },
  { value: "open", label: "open" },
  { value: "auto_quarantined", label: "auto_quarantined" },
  { value: "auto_fixed", label: "auto_fixed" },
  { value: "resolved", label: "resolved" },
  { value: "dismissed", label: "dismissed" },
];

const KIND_OPTIONS: { value: ReportKind | ""; label: string }[] = [
  { value: "", label: "Все типы" },
  { value: "material_report", label: "Жалобы на материалы" },
  { value: "bug_report", label: "Баг-репорты" },
];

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
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const rows = await fetchAdminReports(
          { status: statusFilter, kind: kindFilter, limit: 100 },
          signal,
        );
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
      await load();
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
          <select
            aria-label="Фильтр статуса жалоб"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as ReportStatus | "")}
            className="tech-input w-auto py-1.5 text-xs"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.value || "all"} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <select
            aria-label="Фильтр типа обращений"
            value={kindFilter}
            onChange={(e) => setKindFilter(e.target.value as ReportKind | "")}
            className="tech-input w-auto py-1.5 text-xs"
          >
            {KIND_OPTIONS.map((opt) => (
              <option key={opt.value || "all"} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>

          <span className="font-mono text-xs text-ink-dim">Найдено: {items.length}</span>
        </div>

        <button
          type="button"
          onClick={() => void load()}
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
