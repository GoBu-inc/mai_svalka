import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import {
  AdminAuthError,
  approveModerationMaterial,
  fetchAdminFileBlob,
  fetchModerationCount,
  fetchModerationQueue,
  rejectModerationMaterial,
  takedownMaterial,
  type ModerationCount,
  type ModerationFile,
  type ModerationQueueItem,
  type ModerationStatus,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import { useToast } from "../ToastProvider";
import ModerationItemCard, { type ModerationActionMode } from "./ModerationItemCard";
import { extractErrorMessage } from "./adminFormat";

interface ModerationTabProps {
  onAuthError: (message: string) => void;
  onDataChanged: () => void;
}

const STATUS_TABS: { key: ModerationStatus; label: string }[] = [
  { key: "pending", label: "На проверке" },
  { key: "approved", label: "Одобренные" },
  { key: "rejected", label: "Отклонённые" },
];

const PAGE_SIZE = 25;

export default function ModerationTab({ onAuthError, onDataChanged }: ModerationTabProps) {
  const toast = useToast();
  const [status, setStatus] = useState<ModerationStatus>("pending");
  const [offset, setOffset] = useState(0);
  const [counts, setCounts] = useState<ModerationCount>({ pending: 0, approved: 0, rejected: 0 });
  const [items, setItems] = useState<ModerationQueueItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [openingFileId, setOpeningFileId] = useState<number | null>(null);
  const [activeAction, setActiveAction] = useState<{ id: number; mode: ModerationActionMode }>({
    id: 0,
    mode: null,
  });
  const [reasonText, setReasonText] = useState("");
  const [confirmTakedown, setConfirmTakedown] = useState(false);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const [queue, cnt] = await Promise.all([
          fetchModerationQueue(status, PAGE_SIZE, offset, signal),
          fetchModerationCount(signal),
        ]);
        const totalForStatus = cnt[status] ?? 0;
        if (offset > 0 && queue.length === 0 && totalForStatus > 0) {
          setCounts(cnt);
          setOffset(Math.max(0, Math.floor((totalForStatus - 1) / PAGE_SIZE) * PAGE_SIZE));
          return;
        }
        setItems(queue);
        setCounts(cnt);
      } catch (err) {
        if (isAbortError(err)) return;
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        setError(extractErrorMessage(err, "Не удалось загрузить очередь модерации."));
      } finally {
        setLoading(false);
      }
    },
    [status, offset, onAuthError],
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  const closeAction = () => {
    setActiveAction({ id: 0, mode: null });
    setReasonText("");
    setConfirmTakedown(false);
  };

  const handleOpenFile = async (file: ModerationFile) => {
    setOpeningFileId(file.id);
    try {
      const { blob, contentType } = await fetchAdminFileBlob(file.id, { inline: true });
      const url = URL.createObjectURL(blob);
      const isInlineable =
        contentType.includes("pdf") ||
        contentType.startsWith("image/") ||
        contentType.startsWith("text/");
      const opened = isInlineable ? window.open(url, "_blank", "noopener,noreferrer") : null;
      if (!opened) {
        const a = document.createElement("a");
        a.href = url;
        a.download = file.filename || `file-${file.id}`;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, `Не удалось открыть файл ${file.filename}.`));
    } finally {
      setOpeningFileId(null);
    }
  };

  const handleApprove = async (item: ModerationQueueItem) => {
    setBusyId(item.id);
    try {
      await approveModerationMaterial(item.id, "Одобрено через веб-админку");
      toast.success(`Материал #${item.id} одобрен.`);
      closeAction();
      await load();
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка одобрения материала."));
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async (item: ModerationQueueItem) => {
    const reason = reasonText.trim();
    if (!reason) {
      toast.error("Укажите причину отклонения.");
      return;
    }
    setBusyId(item.id);
    try {
      await rejectModerationMaterial(item.id, reason);
      toast.success(`Материал #${item.id} отклонён, файлы поставлены на удаление.`);
      closeAction();
      await load();
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка отклонения материала."));
    } finally {
      setBusyId(null);
    }
  };

  const handleTakedown = async (item: ModerationQueueItem) => {
    const reason = reasonText.trim();
    if (!reason) {
      toast.error("Укажите основание для takedown правообладателя.");
      return;
    }
    if (!confirmTakedown) {
      setConfirmTakedown(true);
      return;
    }
    setBusyId(item.id);
    try {
      const res = await takedownMaterial(item.id, { reason, added_by: "admin-web" });
      toast.success(
        `Takedown #${item.id}: добавлено хешей ${res.added_hashes}, удалений MinIO ${res.enqueued_deletes}.`,
      );
      closeAction();
      await load();
      onDataChanged();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка takedown материала."));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {STATUS_TABS.map((tab) => {
            const active = status === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                onClick={() => {
                  closeAction();
                  setOffset(0);
                  setStatus(tab.key);
                }}
                className={`inline-flex items-center gap-2 rounded-[3px] border px-3 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]"
                    : "border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
                }`}
              >
                <span>{tab.label}</span>
                <span className="font-mono text-[11px]">{counts[tab.key]}</span>
              </button>
            );
          })}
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
        <div className="tech-panel p-6 text-sm text-ink-muted">Загрузка очереди модерации...</div>
      ) : items.length === 0 ? (
        <div className="tech-panel p-8 text-center text-sm text-ink-muted">
          В статусе <span className="font-mono text-ink">{status}</span> материалов нет.
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((item) => (
            <ModerationItemCard
              key={item.id}
              item={item}
              tabStatus={status}
              isBusy={busyId === item.id}
              openingFileId={openingFileId}
              actionMode={activeAction.id === item.id ? activeAction.mode : null}
              reasonText={reasonText}
              confirmTakedown={confirmTakedown}
              onOpenFile={(f) => void handleOpenFile(f)}
              onApprove={(m) => void handleApprove(m)}
              onToggleMode={(id, mode) => {
                setReasonText("");
                setConfirmTakedown(false);
                setActiveAction(
                  activeAction.id === id && activeAction.mode === mode
                    ? { id: 0, mode: null }
                    : { id, mode },
                );
              }}
              onReasonChange={(val) => {
                setReasonText(val);
                setConfirmTakedown(false);
              }}
              onReject={(m) => void handleReject(m)}
              onTakedown={(m) => void handleTakedown(m)}
              onCancelAction={closeAction}
            />
          ))}
        </div>
      )}

      {counts[status] > PAGE_SIZE && (
        <div className="tech-panel flex items-center justify-between px-4 py-2.5 text-xs text-ink-muted">
          <span className="font-mono">
            Показано {offset + 1}–{Math.min(offset + items.length, counts[status])} из {counts[status]}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={offset === 0 || loading}
              onClick={() => {
                closeAction();
                setOffset((prev) => Math.max(0, prev - PAGE_SIZE));
              }}
              className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
            >
              Назад
            </button>
            <button
              type="button"
              disabled={offset + PAGE_SIZE >= counts[status] || loading}
              onClick={() => {
                closeAction();
                setOffset((prev) => prev + PAGE_SIZE);
              }}
              className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
            >
              Вперёд
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
