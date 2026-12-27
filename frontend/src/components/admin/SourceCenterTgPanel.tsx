import { useMemo, useState } from "react";
import { Download, ExternalLink, Play, Power, Search } from "lucide-react";
import type { ScraperSource } from "../../api/admin";
import type { Institute } from "../../api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import SourceCenterAddForms from "./SourceCenterAddForms";
import SourceCenterTgImportModal from "./SourceCenterTgImportModal";
import { formatAdminDate } from "./adminFormat";

type TgFilter = "all" | "active" | "paused";

interface SourceCenterTgPanelProps {
  sources: ScraperSource[];
  institutes: Institute[];
  busySourceId: number | null;
  confirmAction: { sourceId: number; kind: "run" | "toggle" } | null;
  onTriggerRun: (source: ScraperSource) => void;
  onToggleActive: (source: ScraperSource) => void;
  onCancelConfirm: () => void;
  onChanged: () => void;
  onAuthError: (message: string) => void;
}

export default function SourceCenterTgPanel({
  sources,
  institutes,
  busySourceId,
  confirmAction,
  onTriggerRun,
  onToggleActive,
  onCancelConfirm,
  onChanged,
  onAuthError,
}: SourceCenterTgPanelProps) {
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<TgFilter>("all");
  const [importOpen, setImportOpen] = useState(false);

  const tgSources = useMemo(
    () => sources.filter((src) => src.source_type === "telegram"),
    [sources],
  );

  const institutesById = useMemo(() => {
    const map = new Map<number, Institute>();
    for (const inst of institutes) {
      map.set(inst.id, inst);
    }
    return map;
  }, [institutes]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tgSources.filter((src) => {
      if (statusFilter === "active" && !src.is_active) return false;
      if (statusFilter === "paused" && src.is_active) return false;
      if (!q) return true;
      return (
        (src.display_title ?? "").toLowerCase().includes(q) ||
        src.name.toLowerCase().includes(q) ||
        (src.tg_username ?? "").toLowerCase().includes(q) ||
        (src.tg_link ?? "").toLowerCase().includes(q)
      );
    });
  }, [tgSources, query, statusFilter]);

  const activeCount = useMemo(
    () => tgSources.filter((s) => s.is_active).length,
    [tgSources],
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 tech-panel border-[#0EA5E9]/30 p-3 sm:p-4">
        <div className="min-w-0">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-[#38BDF8]">
            TELEGRAM HARVESTER // КАНАЛЫ И УЧЕБНЫЕ ГРУППЫ
          </p>
          <p className="mt-0.5 text-xs text-ink-muted">
            Импорт групповых чатов из подключённого аккаунта или ручное добавление по @username / -100...
          </p>
        </div>
        <Button type="button" size="sm" onClick={() => setImportOpen(true)}>
          <Download size={14} />
          Импорт из аккаунта Telegram
        </Button>
      </div>

      <SourceCenterAddForms mode="tg" onAdded={onChanged} onAuthError={onAuthError} />

      <div className="tech-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
          <h3 className="font-mono text-xs uppercase tracking-[0.08em] text-ink">
            Telegram-источники ({filtered.length} из {tgSources.length})
          </h3>
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search
                size={13}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-dim"
              />
              <input
                type="text"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  onCancelConfirm();
                }}
                placeholder="Поиск по названию или @username"
                aria-label="Поиск Telegram-источников"
                className="tech-input w-48 py-1 pl-7 text-xs sm:w-56"
              />
            </div>

            {(
              [
                { key: "all", label: `Все (${tgSources.length})` },
                { key: "active", label: `Активные (${activeCount})` },
                { key: "paused", label: `Пауза (${tgSources.length - activeCount})` },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => {
                  setStatusFilter(opt.key);
                  onCancelConfirm();
                }}
                className={`rounded-[3px] border px-2 py-1 text-[11px] font-medium ${
                  statusFilter === opt.key
                    ? "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]"
                    : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {filtered.length === 0 ? (
          <div className="p-6 text-center text-xs text-ink-muted">
            Telegram-источники не найдены.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] border-collapse text-left text-xs">
              <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase text-ink-dim">
                <tr>
                  <th className="px-3 py-2.5">Канал / группа</th>
                  <th className="px-3 py-2.5">Институт</th>
                  <th className="px-3 py-2.5">Собрано / В каталоге</th>
                  <th className="px-3 py-2.5">Статус / Синхронизация</th>
                  <th className="px-3 py-2.5 text-right">Управление</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line/70">
                {filtered.map((src) => {
                  const isBusy = busySourceId === src.id;
                  const isConfirmRun =
                    confirmAction?.sourceId === src.id && confirmAction.kind === "run";
                  const isConfirmToggle =
                    confirmAction?.sourceId === src.id && confirmAction.kind === "toggle";
                  const inst = src.default_institute_id
                    ? institutesById.get(src.default_institute_id)
                    : undefined;
                  const link = src.tg_link || (src.base_url.startsWith("http") ? src.base_url : null);
                  return (
                    <tr key={src.id} className="hover:bg-surface-2/60">
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-ink">
                            {src.display_title || src.name}
                          </span>
                          {src.tg_topic_id && (
                            <Badge variant="outline">topic #{src.tg_topic_id}</Badge>
                          )}
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px]">
                          {link ? (
                            <a
                              href={link}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 text-[#38BDF8] hover:underline"
                            >
                              <span>{link}</span>
                              <ExternalLink size={10} />
                            </a>
                          ) : (
                            <span className="text-ink-dim">{src.chat_ref || src.base_url}</span>
                          )}
                        </div>
                      </td>
                      <td className="px-3 py-2 text-ink-muted">
                        {inst ? `И${inst.number} (${inst.short_name || inst.name})` : "Авто"}
                      </td>
                      <td className="px-3 py-2 font-mono text-ink">
                        <span>{src.items_collected ?? 0}</span>
                        <span className="mx-1 text-ink-dim">/</span>
                        <span className="text-signal-emerald">
                          {src.materials_published ?? 0}
                        </span>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-1.5">
                          <Badge variant={src.is_active ? "success" : "secondary"}>
                            {src.is_active ? "active" : "paused"}
                          </Badge>
                          {src.last_status && (
                            <span className="font-mono text-[10px] text-ink-dim">
                              {src.last_status}
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 font-mono text-[10px] text-ink-dim">
                          {formatAdminDate(src.last_sync_at || src.last_crawled_at)}
                        </div>
                      </td>
                      <td className="px-3 py-2 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => onTriggerRun(src)}
                            className={`inline-flex items-center gap-1 rounded-[2px] border px-2 py-1 text-[11px] font-medium disabled:opacity-50 ${
                              isConfirmRun
                                ? "border-[#0EA5E9] bg-[#0EA5E9] text-[#05080E]"
                                : "border-[#0EA5E9]/40 bg-[#0EA5E9]/10 text-[#38BDF8] hover:bg-[#0EA5E9]/20"
                            }`}
                          >
                            <Play size={11} />
                            {isConfirmRun ? "Точно?" : "Синхронизировать"}
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => onToggleActive(src)}
                            className={`inline-flex items-center gap-1 rounded-[2px] border px-2 py-1 text-[11px] font-medium disabled:opacity-50 ${
                              isConfirmToggle
                                ? "border-signal-amber bg-signal-amber text-[#05080E]"
                                : "border-line text-ink-muted hover:border-line-strong hover:text-ink"
                            }`}
                          >
                            <Power size={11} />
                            {isConfirmToggle
                              ? "Подтвердить?"
                              : src.is_active
                                ? "Пауза"
                                : "Включить"}
                          </button>
                          {(isConfirmRun || isConfirmToggle) && (
                            <button
                              type="button"
                              onClick={onCancelConfirm}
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
        )}
      </div>

      <SourceCenterTgImportModal
        open={importOpen}
        onOpenChange={setImportOpen}
        institutes={institutes}
        onAuthError={onAuthError}
        onImported={onChanged}
      />
    </div>
  );
}
