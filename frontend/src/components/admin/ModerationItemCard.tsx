import {
  CheckCircle2,
  Download,
  ExternalLink,
  FileText,
  ShieldBan,
  XCircle,
} from "lucide-react";
import type { ModerationFile, ModerationQueueItem, ModerationStatus } from "../../api/admin";
import { formatAdminDate, formatBytes } from "./adminFormat";

export type ModerationActionMode = "reject" | "takedown" | null;

interface ModerationItemCardProps {
  item: ModerationQueueItem;
  tabStatus: ModerationStatus;
  isBusy: boolean;
  openingFileId: number | null;
  actionMode: ModerationActionMode;
  reasonText: string;
  confirmTakedown: boolean;
  onOpenFile: (file: ModerationFile) => void;
  onApprove: (item: ModerationQueueItem) => void;
  onToggleMode: (itemId: number, mode: Exclude<ModerationActionMode, null>) => void;
  onReasonChange: (value: string) => void;
  onReject: (item: ModerationQueueItem) => void;
  onTakedown: (item: ModerationQueueItem) => void;
  onCancelAction: () => void;
}

export default function ModerationItemCard({
  item,
  tabStatus,
  isBusy,
  openingFileId,
  actionMode,
  reasonText,
  confirmTakedown,
  onOpenFile,
  onApprove,
  onToggleMode,
  onReasonChange,
  onReject,
  onTakedown,
  onCancelAction,
}: ModerationItemCardProps) {
  const isRejectOpen = actionMode === "reject";
  const isTakedownOpen = actionMode === "takedown";

  return (
    <article className="tech-panel p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs text-[#38BDF8]">#{item.id}</span>
            <span className="tech-badge border-line bg-surface-2 text-ink-muted">{item.type}</span>
            {item.uploader_kind && (
              <span className="tech-badge border-cyan/30 bg-cyan/5 text-[#38BDF8]">
                {item.uploader_kind}
              </span>
            )}
            <span className="font-mono text-[11px] text-ink-dim">
              {formatAdminDate(item.created_at)}
            </span>
          </div>
          <h3 className="mt-1.5 break-words text-sm font-semibold text-ink sm:text-base">
            {item.title}
          </h3>
        </div>

        <a
          href={item.url || `/m/${item.id}`}
          target="_blank"
          rel="noopener noreferrer"
          title={
            item.moderation_status === "approved"
              ? "Открыть публичную карточку материала"
              : "Материал в карантине: публичная страница /m/{id} скрыта (404) до одобрения; для просмотра откройте файл ниже."
          }
          className={`inline-flex shrink-0 items-center gap-1.5 rounded-[3px] border px-2.5 py-1.5 font-mono text-[11px] transition-colors ${
            item.moderation_status === "approved"
              ? "border-line text-[#38BDF8] hover:border-[#0EA5E9] hover:bg-[#0EA5E9]/10"
              : "border-line/70 text-ink-dim hover:border-line-strong hover:text-ink-muted"
          }`}
        >
          <span>
            /m/{item.id}
            {item.moderation_status === "approved" ? "" : " (карантин)"}
          </span>
          <ExternalLink size={12} />
        </a>
      </div>

      <dl className="mt-3 grid grid-cols-1 gap-2 border-y border-line/70 py-2.5 text-xs sm:grid-cols-2 lg:grid-cols-4">
        <div className="min-w-0">
          <dt className="font-mono text-[10px] uppercase text-ink-dim">Дисциплина</dt>
          <dd className="truncate text-ink">{item.discipline || "—"}</dd>
        </div>
        <div className="min-w-0">
          <dt className="font-mono text-[10px] uppercase text-ink-dim">Институт</dt>
          <dd className="truncate text-ink">{item.institute || "—"}</dd>
        </div>
        <div className="min-w-0">
          <dt className="font-mono text-[10px] uppercase text-ink-dim">Преподаватель</dt>
          <dd className="truncate text-ink">{item.teacher || "—"}</dd>
        </div>
        <div className="min-w-0">
          <dt className="font-mono text-[10px] uppercase text-ink-dim">Курс / объём</dt>
          <dd className="font-mono text-ink">
            {item.course ? `${item.course} курс` : "—"} · {formatBytes(item.size)}
          </dd>
        </div>
      </dl>

      {item.description && (
        <p className="mt-2.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink-muted">
          {item.description}
        </p>
      )}

      {item.moderation_note && (
        <p className="mt-2 border-l-2 border-signal-amber/60 bg-signal-amber/5 px-2.5 py-1.5 text-xs text-signal-amber">
          Заметка: {item.moderation_note}
        </p>
      )}

      {item.files.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {item.files.map((file) => (
            <button
              key={file.id}
              type="button"
              disabled={openingFileId === file.id}
              onClick={() => onOpenFile(file)}
              title="Открыть / скачать файл по X-Admin-Token (работает и в карантине)"
              className="inline-flex max-w-full items-center gap-1.5 rounded-[2px] border border-line bg-[#060C16] px-2.5 py-1 font-mono text-[11px] text-ink-muted transition-colors hover:border-[#0EA5E9]/60 hover:text-[#38BDF8] disabled:opacity-50"
            >
              <FileText size={12} className="shrink-0 text-[#38BDF8]" />
              <span className="truncate">{file.filename}</span>
              <span className="shrink-0 text-ink-dim">({formatBytes(file.size)})</span>
              <Download size={11} className="shrink-0 opacity-75" />
            </button>
          ))}
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        {tabStatus !== "approved" && (
          <button
            type="button"
            disabled={isBusy}
            onClick={() => onApprove(item)}
            className="inline-flex items-center gap-1.5 rounded-[3px] border border-signal-emerald/40 bg-signal-emerald/10 px-3 py-1.5 text-xs font-semibold text-signal-emerald transition-colors hover:bg-signal-emerald/20 disabled:opacity-50"
          >
            <CheckCircle2 size={14} />
            Одобрить
          </button>
        )}

        {tabStatus !== "rejected" && (
          <button
            type="button"
            disabled={isBusy}
            onClick={() => onToggleMode(item.id, "reject")}
            className="inline-flex items-center gap-1.5 rounded-[3px] border border-signal-amber/40 bg-signal-amber/10 px-3 py-1.5 text-xs font-semibold text-signal-amber transition-colors hover:bg-signal-amber/20 disabled:opacity-50"
          >
            <XCircle size={14} />
            Отклонить
          </button>
        )}

        <button
          type="button"
          disabled={isBusy}
          onClick={() => onToggleMode(item.id, "takedown")}
          className="inline-flex items-center gap-1.5 rounded-[3px] border border-signal-red/40 bg-signal-red/10 px-3 py-1.5 text-xs font-semibold text-signal-red transition-colors hover:bg-signal-red/20 disabled:opacity-50"
        >
          <ShieldBan size={14} />
          Takedown правообладателя
        </button>
      </div>

      {(isRejectOpen || isTakedownOpen) && (
        <div className="mt-3 space-y-2.5 border border-line-strong bg-[#060C16] p-3">
          <label className="block font-mono text-[11px] uppercase text-ink-muted">
            {isTakedownOpen
              ? "Причина takedown (хеши попадут в takedown_hashes, файлы удалятся из MinIO)"
              : "Причина отклонения"}
          </label>
          <input
            type="text"
            value={reasonText}
            onChange={(e) => onReasonChange(e.target.value)}
            placeholder={
              isTakedownOpen
                ? "Например: Обращение правообладателя / 152-ФЗ"
                : "Например: Дубликат / нечитаемый скан / спам"
            }
            className="tech-input py-2 text-xs"
          />
          <div className="flex flex-wrap items-center gap-2">
            {isRejectOpen ? (
              <button
                type="button"
                disabled={isBusy || !reasonText.trim()}
                onClick={() => onReject(item)}
                className="rounded-[3px] bg-signal-amber px-3 py-1.5 text-xs font-semibold text-[#05080E] transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                Подтвердить отклонение
              </button>
            ) : (
              <button
                type="button"
                disabled={isBusy || !reasonText.trim()}
                onClick={() => onTakedown(item)}
                className="rounded-[3px] bg-signal-red px-3 py-1.5 text-xs font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                {confirmTakedown
                  ? "Точно выполнить Takedown и удалить из MinIO?"
                  : "Выполнить Takedown"}
              </button>
            )}
            <button
              type="button"
              disabled={isBusy}
              onClick={onCancelAction}
              className="tech-btn-ghost px-3 py-1.5 text-xs"
            >
              Отмена
            </button>
          </div>
        </div>
      )}
    </article>
  );
}
