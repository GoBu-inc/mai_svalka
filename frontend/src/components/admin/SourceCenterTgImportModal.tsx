import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, RefreshCw, Search, Users } from "lucide-react";
import {
  AdminAuthError,
  enableTgDialogs,
  fetchTgDialogs,
  refreshTgDialogs,
  type TgDialogCandidate,
} from "../../api/admin";
import { isAbortError } from "../../api/client";
import type { Institute } from "../../api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DarkSelect } from "@/components/ui/select";
import { useToast } from "../ToastProvider";
import { extractErrorMessage, formatAdminDate } from "./adminFormat";

type DialogKindFilter = "all" | "channel" | "megagroup" | "group" | "forum";

interface SourceCenterTgImportModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  institutes: Institute[];
  onAuthError: (message: string) => void;
  onImported: () => void;
}

const KIND_LABELS: Record<string, string> = { channel: "Канал", megagroup: "Супергруппа", group: "Группа" };
const POLL_INTERVAL_MS = 3000;
const POLL_TIMEOUT_MS = 30_000;

export default function SourceCenterTgImportModal({
  open,
  onOpenChange,
  institutes,
  onAuthError,
  onImported,
}: SourceCenterTgImportModalProps) {
  const toast = useToast();
  const [items, setItems] = useState<TgDialogCandidate[]>([]);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [query, setQuery] = useState("");
  const [kindFilter, setKindFilter] = useState<DialogKindFilter>("all");
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [instituteId, setInstituteId] = useState("");
  const pollTimerRef = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const loadDialogs = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const res = await fetchTgDialogs({ limit: 400 }, signal);
      setItems(res.items);
      setLastSyncedAt(res.last_synced_at);
      return res;
    } catch (err) {
      if (isAbortError(err)) return null;
      if (err instanceof AdminAuthError) { onAuthError(err.message); return null; }
      toast.error(extractErrorMessage(err, "Не удалось загрузить список диалогов Telegram."));
      return null;
    } finally {
      setLoading(false);
    }
  }, [onAuthError, toast]);

  useEffect(() => {
    if (!open) {
      stopPolling();
      setRefreshing(false);
      return;
    }
    const ctrl = new AbortController();
    void loadDialogs(ctrl.signal);
    return () => { ctrl.abort(); stopPolling(); };
  }, [open, loadDialogs, stopPolling]);

  const handleRefreshFromTg = async () => {
    if (refreshing) return;
    stopPolling();
    const baseline = lastSyncedAt;
    setRefreshing(true);
    try {
      await refreshTgDialogs();
      toast.info("Запрос на обновление диалогов отправлен в Telegram-скрапер...");
    } catch (err) {
      setRefreshing(false);
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      toast.error(extractErrorMessage(err, "Не удалось поставить задачу обновления диалогов."));
      return;
    }
    const startedAt = Date.now();
    const poll = async () => {
      const res = await loadDialogs();
      if (res && res.last_synced_at && res.last_synced_at !== baseline) {
        setRefreshing(false);
        toast.success(`Список диалогов обновлён (${res.items.length}).`);
        return;
      }
      if (Date.now() - startedAt >= POLL_TIMEOUT_MS) {
        setRefreshing(false);
        toast.info("Скрапер ещё обрабатывает список. Нажмите «Обновить» чуть позже.");
        return;
      }
      pollTimerRef.current = window.setTimeout(() => void poll(), POLL_INTERVAL_MS);
    };
    pollTimerRef.current = window.setTimeout(() => void poll(), POLL_INTERVAL_MS);
  };

  const visibleItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((item) => {
      if (kindFilter === "forum" && !item.is_forum) return false;
      if (kindFilter !== "all" && kindFilter !== "forum" && item.kind !== kindFilter) return false;
      if (!q) return true;
      return (
        item.title.toLowerCase().includes(q) ||
        (item.topic_title ?? "").toLowerCase().includes(q) ||
        (item.tg_username ?? "").toLowerCase().includes(q)
      );
    });
  }, [items, query, kindFilter]);

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const handleEnable = async () => {
    if (selectedIds.length === 0 || submitting) return;
    setSubmitting(true);
    try {
      const res = await enableTgDialogs({
        dialog_ids: selectedIds,
        default_institute_id: instituteId ? Number(instituteId) : null,
        trigger_sync: true,
      });
      toast.success(`Подключено диалогов: ${res.enabled}, поставлено в синхронизацию: ${res.queued}.`);
      setSelectedIds([]);
      onImported();
      onOpenChange(false);
    } catch (err) {
      if (err instanceof AdminAuthError) { onAuthError(err.message); return; }
      toast.error(extractErrorMessage(err, "Не удалось подключить выбранные диалоги."));
    } finally {
      setSubmitting(false);
    }
  };

  const instituteOptions = useMemo(
    () => institutes.map((inst) => ({ value: String(inst.id), label: `И${inst.number} — ${inst.short_name || inst.name}` })),
    [institutes],
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-[780px]">
        <DialogHeader>
          <DialogTitle>Импорт каналов и групп из Telegram</DialogTitle>
          <DialogDescription>
            Экспортируются только каналы, группы и топики форумов (личные 1-на-1 переписки исключены). Снимок: {formatAdminDate(lastSyncedAt)}.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Button type="button" size="sm" variant="secondary" disabled={refreshing || loading} onClick={() => void handleRefreshFromTg()}>
              <RefreshCw size={13} className={refreshing ? "animate-spin" : ""} />
              {refreshing ? "Опрос Telegram (до 30 с)..." : "Обновить список из Telegram"}
            </Button>
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  { key: "all", label: "Все" },
                  { key: "channel", label: "Канал" },
                  { key: "megagroup", label: "Супергруппа" },
                  { key: "group", label: "Группа" },
                  { key: "forum", label: "Форум" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setKindFilter(opt.key)}
                  className={`rounded-[3px] border px-2 py-1 text-[11px] font-medium ${
                    kindFilter === opt.key ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]" : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div className="relative">
              <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-dim" />
              <input type="text" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Поиск по названию, топику, @username" className="tech-input w-full py-1.5 pl-7 text-xs" />
            </div>
            <DarkSelect value={instituteId} onValueChange={setInstituteId} options={instituteOptions} emptyLabel="Институт: определять автоматически" ariaLabel="Институт по умолчанию" className="min-h-[34px] py-1 text-xs" />
          </div>

          <div className="flex items-center justify-between text-[11px] text-ink-muted">
            <span>Показано {visibleItems.length} из {items.length} · выбрано {selectedIds.length}</span>
            <div className="flex items-center gap-2">
              <button type="button" onClick={() => setSelectedIds(visibleItems.filter((i) => !i.is_enabled).map((i) => i.id))} className="text-[#38BDF8] hover:underline">
                Выбрать доступные
              </button>
              {selectedIds.length > 0 && <button type="button" onClick={() => setSelectedIds([])} className="text-ink-dim hover:text-ink">Сбросить</button>}
            </div>
          </div>

          <div className="max-h-[320px] divide-y divide-line/70 overflow-y-auto rounded-[3px] border border-line bg-[#060C16]">
            {loading && items.length === 0 ? (
              <div className="p-6 text-center text-xs text-ink-muted">Загрузка списка...</div>
            ) : visibleItems.length === 0 ? (
              <div className="p-6 text-center text-xs text-ink-muted">Нет диалогов. Нажмите «Обновить список из Telegram».</div>
            ) : (
              visibleItems.map((cand) => (
                <label key={cand.id} className={`flex cursor-pointer items-start gap-3 px-3 py-2.5 text-xs transition-colors hover:bg-surface-2/60 ${cand.is_enabled ? "opacity-65" : ""}`}>
                  <input type="checkbox" checked={selectedIds.includes(cand.id)} disabled={cand.is_enabled} onChange={() => toggleSelect(cand.id)} className="mt-0.5 h-4 w-4 rounded border-line bg-surface accent-[#0EA5E9]" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-medium text-ink">{cand.topic_title ? `${cand.title} · ${cand.topic_title}` : cand.title}</span>
                      <Badge variant="outline">{KIND_LABELS[cand.kind] || cand.kind}</Badge>
                      {cand.is_forum && <Badge variant="default">Форум</Badge>}
                      {cand.is_enabled && <Badge variant="success"><Check size={10} /> Подключён</Badge>}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px] text-ink-dim">
                      <span>{cand.tg_username ? `@${cand.tg_username}` : `id:${cand.tg_chat_id}`}</span>
                      <span className="inline-flex items-center gap-1"><Users size={10} /> {cand.participants_count}</span>
                      {cand.topic_id > 0 && <span>topic #{cand.topic_id}</span>}
                    </div>
                  </div>
                </label>
              ))
            )}
          </div>
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>Закрыть</Button>
          <Button type="button" size="sm" disabled={selectedIds.length === 0 || submitting} onClick={() => void handleEnable()}>
            {submitting ? "Подключение..." : `Подключить выбранные и запустить сбор (${selectedIds.length})`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
