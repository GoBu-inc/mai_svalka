import { useMemo, useState } from "react";
import { Play, Power, Search } from "lucide-react";
import type { ScraperSource } from "../../api/admin";
import { formatAdminDate } from "./adminFormat";

type SourceFilter = "all" | "active" | "paused";

interface ScraperSourcesTableProps {
  sources: ScraperSource[];
  busySourceId: number | null;
  confirmAction: { sourceId: number; kind: "run" | "toggle" } | null;
  onTriggerRun: (source: ScraperSource) => void;
  onToggleActive: (source: ScraperSource) => void;
  onCancelConfirm: () => void;
}

const PAGE_SIZE = 20;

export default function ScraperSourcesTable({
  sources,
  busySourceId,
  confirmAction,
  onTriggerRun,
  onToggleActive,
  onCancelConfirm,
}: ScraperSourcesTableProps) {
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<SourceFilter>("all");
  const [page, setPage] = useState(0);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return sources.filter((src) => {
      if (statusFilter === "active" && !src.is_active) return false;
      if (statusFilter === "paused" && src.is_active) return false;
      if (!q) return true;
      return (
        src.name.toLowerCase().includes(q) ||
        src.base_url.toLowerCase().includes(q) ||
        src.source_type.toLowerCase().includes(q)
      );
    });
  }, [sources, query, statusFilter]);

  const maxPage = Math.max(0, Math.ceil(filtered.length / PAGE_SIZE) - 1);
  const safePage = Math.min(page, maxPage);
  const pageItems = filtered.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);
  const activeCount = useMemo(() => sources.filter((s) => s.is_active).length, [sources]);

  return (
    <div className="tech-panel overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
        <h3 className="font-mono text-xs uppercase tracking-[0.08em] text-ink">
          Источники скрапера ({filtered.length} из {sources.length})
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
                setPage(0);
                onCancelConfirm();
              }}
              placeholder="Фильтр по имени, URL, типу"
              aria-label="Поиск источников скрапера"
              className="tech-input w-48 py-1 pl-7 text-xs sm:w-56"
            />
          </div>
          {(
            [
              { key: "all", label: `Все (${sources.length})` },
              { key: "active", label: `Активные (${activeCount})` },
              { key: "paused", label: `Пауза (${sources.length - activeCount})` },
            ] as const
          ).map((opt) => (
            <button
              key={opt.key}
              type="button"
              onClick={() => {
                setStatusFilter(opt.key);
                setPage(0);
                onCancelConfirm();
              }}
              className={`rounded-[3px] border px-2 py-1 text-[11px] font-medium transition-colors ${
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

      {pageItems.length === 0 ? (
        <div className="p-6 text-center text-xs text-ink-muted">
          Источники по заданному фильтру не найдены.
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[740px] border-collapse text-left text-xs">
            <thead className="border-b border-line bg-surface-2 font-mono text-[10px] uppercase text-ink-dim">
              <tr>
                <th className="px-3 py-2.5">Источник</th>
                <th className="px-3 py-2.5">Тип</th>
                <th className="px-3 py-2.5">Статус</th>
                <th className="px-3 py-2.5">Последний обход</th>
                <th className="px-3 py-2.5 text-right">Управление</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line/70">
              {pageItems.map((src) => {
                const isBusy = busySourceId === src.id;
                const isConfirmRun =
                  confirmAction?.sourceId === src.id && confirmAction.kind === "run";
                const isConfirmToggle =
                  confirmAction?.sourceId === src.id && confirmAction.kind === "toggle";
                return (
                  <tr key={src.id} className="hover:bg-surface-2/60">
                    <td className="px-3 py-2">
                      <div className="font-medium text-ink">{src.name}</div>
                      <div className="max-w-[260px] truncate font-mono text-[10px] text-ink-dim">
                        {src.base_url}
                      </div>
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">{src.source_type}</td>
                    <td className="px-3 py-2">
                      <span
                        className={`tech-badge ${
                          src.is_active
                            ? "border-signal-emerald/40 bg-signal-emerald/10 text-signal-emerald"
                            : "border-line bg-surface-2 text-ink-dim"
                        }`}
                      >
                        {src.is_active ? "active" : "paused"}
                      </span>
                      {src.last_status && (
                        <span className="ml-1.5 font-mono text-[10px] text-ink-dim">
                          {src.last_status}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 font-mono text-ink-muted">
                      {formatAdminDate(src.last_crawled_at)}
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
                          {isConfirmRun ? "Точно запустить?" : "Запустить"}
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

      {filtered.length > PAGE_SIZE && (
        <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-ink-muted">
          <span className="font-mono">
            {safePage * PAGE_SIZE + 1}–{Math.min((safePage + 1) * PAGE_SIZE, filtered.length)} из{" "}
            {filtered.length}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={safePage === 0}
              onClick={() => {
                setPage((p) => Math.max(0, p - 1));
                onCancelConfirm();
              }}
              className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
            >
              Назад
            </button>
            <button
              type="button"
              disabled={safePage >= maxPage}
              onClick={() => {
                setPage((p) => Math.min(maxPage, p + 1));
                onCancelConfirm();
              }}
              className="tech-btn-ghost px-2.5 py-1 text-xs disabled:opacity-40"
            >
              Вперёд
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
