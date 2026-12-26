import { useState } from "react";
import { CheckCircle2, ShieldBan, XCircle } from "lucide-react";

export type MaterialActionKind = "none" | "restore" | "quarantine" | "delete";

export interface ReportResolveDraft {
  resolutionNote: string;
  materialAction: MaterialActionKind;
  addToTakedownHashes: boolean;
}

export const EMPTY_RESOLVE_DRAFT: ReportResolveDraft = {
  resolutionNote: "",
  materialAction: "none",
  addToTakedownHashes: false,
};

interface ReportResolvePanelProps {
  hasMaterial: boolean;
  isBusy: boolean;
  draft: ReportResolveDraft;
  onChange: (next: ReportResolveDraft) => void;
  onSubmit: (nextStatus: "resolved" | "dismissed") => void;
  onCancel: () => void;
}

export default function ReportResolvePanel({
  hasMaterial,
  isBusy,
  draft,
  onChange,
  onSubmit,
  onCancel,
}: ReportResolvePanelProps) {
  const [confirmStatus, setConfirmStatus] = useState<"resolved" | "dismissed" | null>(null);
  const needsConfirm = hasMaterial && (draft.materialAction === "delete" || draft.addToTakedownHashes);

  const toggleAction = (target: Exclude<MaterialActionKind, "none">) => {
    const nextAction: MaterialActionKind = draft.materialAction === target ? "none" : target;
    setConfirmStatus(null);
    onChange({
      ...draft,
      materialAction: nextAction,
      addToTakedownHashes: nextAction === "restore" ? false : draft.addToTakedownHashes,
    });
  };

  const handleClick = (targetStatus: "resolved" | "dismissed") => {
    if (needsConfirm && confirmStatus !== targetStatus) {
      setConfirmStatus(targetStatus);
      return;
    }
    setConfirmStatus(null);
    onSubmit(targetStatus);
  };

  return (
    <div className="mt-3 space-y-3 border border-line-strong bg-[#060C16] p-3.5">
      <div>
        <label className="mb-1 block font-mono text-[11px] uppercase text-ink-muted">
          Заметка к решению
        </label>
        <input
          type="text"
          value={draft.resolutionNote}
          onChange={(e) => {
            setConfirmStatus(null);
            onChange({ ...draft, resolutionNote: e.target.value });
          }}
          placeholder="Комментарий администратора (и причина для takedown_hashes)"
          className="tech-input py-2 text-xs"
        />
      </div>

      {hasMaterial && (
        <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
          <label className="flex cursor-pointer items-center gap-2 rounded-[2px] border border-line px-2.5 py-2 text-ink-muted hover:border-line-strong">
            <input
              type="checkbox"
              checked={draft.materialAction === "restore"}
              onChange={() => toggleAction("restore")}
              className="accent-[#0EA5E9]"
            />
            <span>Вернуть материал из карантина</span>
          </label>

          <label className="flex cursor-pointer items-center gap-2 rounded-[2px] border border-line px-2.5 py-2 text-ink-muted hover:border-line-strong">
            <input
              type="checkbox"
              checked={draft.materialAction === "quarantine"}
              onChange={() => toggleAction("quarantine")}
              className="accent-[#0EA5E9]"
            />
            <span>Скрыть материал в карантин</span>
          </label>

          <label className="flex cursor-pointer items-center gap-2 rounded-[2px] border border-signal-red/30 px-2.5 py-2 text-signal-red/90 hover:border-signal-red/60">
            <input
              type="checkbox"
              checked={draft.materialAction === "delete"}
              onChange={() => toggleAction("delete")}
              className="accent-[#FF4B55]"
            />
            <span>Отклонить материал и удалить из MinIO</span>
          </label>

          <label className="flex cursor-pointer items-center gap-2 rounded-[2px] border border-[#0EA5E9]/40 bg-[#0EA5E9]/5 px-2.5 py-2 font-medium text-[#38BDF8] hover:border-[#38BDF8]">
            <input
              type="checkbox"
              checked={draft.addToTakedownHashes}
              onChange={(e) => {
                const checked = e.target.checked;
                setConfirmStatus(null);
                onChange({
                  ...draft,
                  addToTakedownHashes: checked,
                  materialAction:
                    checked && draft.materialAction === "restore" ? "none" : draft.materialAction,
                });
              }}
              className="accent-[#0EA5E9]"
            />
            <ShieldBan size={13} className="shrink-0" />
            <span>Добавить файлы материала в takedown_hashes</span>
          </label>
        </div>
      )}

      {confirmStatus !== null && (
        <p className="rounded-[2px] border border-signal-red/40 bg-signal-red/10 px-3 py-2 text-xs text-signal-red">
          Подтвердите необратимое действие (
          {draft.materialAction === "delete" ? "удаление материала из MinIO" : ""}
          {draft.materialAction === "delete" && draft.addToTakedownHashes ? " + " : ""}
          {draft.addToTakedownHashes ? "запись в takedown_hashes" : ""}), нажав кнопку повторно.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={isBusy}
          onClick={() => handleClick("resolved")}
          className={`inline-flex items-center gap-1.5 rounded-[3px] px-3 py-1.5 text-xs font-semibold transition-colors disabled:opacity-50 ${
            confirmStatus === "resolved"
              ? "bg-signal-red text-white hover:opacity-90"
              : "bg-[#0EA5E9] text-[#05080E] hover:bg-[#38BDF8]"
          }`}
        >
          <CheckCircle2 size={14} />
          {confirmStatus === "resolved" ? "Подтвердить: Закрыть (resolved)" : "Закрыть (resolved)"}
        </button>
        <button
          type="button"
          disabled={isBusy}
          onClick={() => handleClick("dismissed")}
          className={`inline-flex items-center gap-1.5 rounded-[3px] border px-3 py-1.5 text-xs font-medium transition-colors disabled:opacity-50 ${
            confirmStatus === "dismissed"
              ? "border-signal-red bg-signal-red text-white"
              : "border-line-strong bg-surface-2 text-ink hover:bg-surface-hover"
          }`}
        >
          <XCircle size={14} />
          {confirmStatus === "dismissed"
            ? "Подтвердить: Отклонить (dismissed)"
            : "Отклонить жалобу (dismissed)"}
        </button>
        <button
          type="button"
          disabled={isBusy}
          onClick={() => {
            setConfirmStatus(null);
            onCancel();
          }}
          className="tech-btn-ghost px-3 py-1.5 text-xs"
        >
          Отмена
        </button>
      </div>
    </div>
  );
}
