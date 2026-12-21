import { useEffect, useRef, useState } from "react";
import { Flag, Image as ImageIcon, X } from "lucide-react";
import { submitReport } from "../api";
import { useToast } from "./ToastProvider";

const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;

const REASONS = [
  { value: "trash", label: "Мусор / не по теме" },
  { value: "wrong_meta", label: "Неверный предмет или препод" },
  { value: "pii", label: "Личные данные / контакты" },
  { value: "duplicate", label: "Дубль" },
  { value: "broken_file", label: "Битый файл" },
] as const;

type ReasonValue = (typeof REASONS)[number]["value"];

interface ReportModalProps {
  open: boolean;
  onClose: () => void;
  materialId?: number;
  materialTitle?: string;
  /** Режим жалобы на ветку/пост форума (отправляется как `bug_report` / `other` с контекстом). */
  forumTarget?: { threadId: number; postId?: number; title: string };
}

/** Модалка «Пожаловаться» на странице материала или форума. */
export default function ReportModal({
  open,
  onClose,
  materialId,
  materialTitle,
  forumTarget,
}: ReportModalProps) {
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [category, setCategory] = useState<ReasonValue>("trash");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (open) return;
    setCategory("trash");
    setDescription("");
    setFile(null);
    setError("");
    setSubmitting(false);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting) {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = prevOverflow;
    };
  }, [open, onClose, submitting]);

  if (!open) return null;

  const pickFile = (incoming: File | null) => {
    setError("");
    if (!incoming) {
      setFile(null);
      return;
    }
    if (incoming.size > MAX_ATTACHMENT_BYTES) {
      setError("Скриншот больше 10 МБ.");
      setFile(null);
      return;
    }
    if (!incoming.type.startsWith("image/")) {
      setError("Прикрепить можно только изображение (JPG, PNG, WebP).");
      setFile(null);
      return;
    }
    setFile(incoming);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    const data = new FormData();
    if (forumTarget) {
      const prefix = forumTarget.postId
        ? `[Форум #${forumTarget.threadId} / пост #${forumTarget.postId}] `
        : `[Форум #${forumTarget.threadId}] `;
      data.append("kind", "bug_report");
      data.append("category", "other");
      data.append("description", `${prefix}(${category}) ${description.trim()}`.trim());
    } else {
      data.append("kind", "material_report");
      data.append("category", category);
      data.append("description", description.trim());
      if (materialId !== undefined) {
        data.append("material_id", String(materialId));
      }
    }
    data.append("page_url", window.location.href);
    data.append(
      "client_meta",
      JSON.stringify({
        viewport: { width: window.innerWidth, height: window.innerHeight },
        user_agent: navigator.userAgent,
      }),
    );
    if (file) data.append("attachment", file, file.name);
    try {
      const result = await submitReport(data);
      if (result.status === "auto_quarantined") {
        toast.info(result.message);
      } else {
        toast.success(result.message);
      }
      onClose();
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Не удалось отправить жалобу";
      setError(message);
      toast.error(message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={forumTarget ? "Пожаловаться на сообщение форума" : "Пожаловаться на материал"}
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-canvas/80 px-4 py-8 backdrop-blur-sm sm:items-center"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) onClose();
      }}
    >
      <form
        onSubmit={handleSubmit}
        className="w-full max-w-[520px] border border-line-strong bg-surface p-5 shadow-[0_24px_80px_rgba(0,0,0,0.6)] sm:p-6"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="tech-kicker inline-flex items-center gap-1.5">
              <Flag size={12} /> {forumTarget ? "Жалоба на форум" : "Жалоба на материал"}
            </p>
            <h2 className="mt-1.5 truncate text-lg font-bold leading-snug text-ink">
              {forumTarget ? forumTarget.title : materialTitle || `Материал #${materialId}`}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть окно жалобы"
            className="grid h-10 w-10 shrink-0 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
          >
            <X size={14} />
          </button>
        </div>

        <fieldset className="mt-4">
          <legend className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Причина
          </legend>
          <div className="space-y-1.5">
            {REASONS.map((reason) => (
              <label
                key={reason.value}
                className={`flex cursor-pointer items-center gap-2.5 border px-3 py-2 text-sm transition-colors ${
                  category === reason.value
                    ? "border-cyan/50 bg-cyan/10 text-ink"
                    : "border-line bg-surface-2 text-ink-muted hover:border-line-strong hover:text-ink"
                }`}
              >
                <input
                  type="radio"
                  name="report-reason"
                  value={reason.value}
                  checked={category === reason.value}
                  onChange={() => setCategory(reason.value)}
                  className="h-4 w-4 accent-[#075CFF]"
                />
                {reason.label}
              </label>
            ))}
          </div>
        </fieldset>

        <label className="mt-3 block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Комментарий
          </span>
          <textarea
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            className="tech-input min-h-[84px] resize-y placeholder:text-slate-500"
            placeholder="Что именно не так? (необязательно)"
            maxLength={2000}
          />
        </label>

        <div className="mt-3">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Скриншот (до 10 МБ)
          </span>
          <input
            ref={inputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            className="hidden"
            onChange={(event) => {
              pickFile(event.target.files?.[0] ?? null);
              event.target.value = "";
            }}
          />
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              className="tech-btn-ghost min-h-[38px] px-3 py-1.5 text-xs"
            >
              <ImageIcon size={13} /> Прикрепить скриншот
            </button>
            {file && (
              <span className="flex min-w-0 items-center gap-1.5 font-mono text-[10px] text-slate-300">
                <span className="truncate">{file.name}</span>
                <button
                  type="button"
                  onClick={() => pickFile(null)}
                  aria-label="Убрать скриншот"
                  className="text-ink-dim transition-colors hover:text-signal-red"
                >
                  <X size={12} />
                </button>
              </span>
            )}
          </div>
        </div>

        <p className="mt-3 text-[11px] leading-relaxed text-ink-dim">
          Система может автоматически замаскировать контакты или временно скрыть материал до
          проверки администратором. Файл при этом не удаляется.
        </p>

        {error && (
          <div className="mt-3 border border-signal-red/40 bg-signal-red/5 px-3 py-2 text-xs text-signal-red">
            {error}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-line pt-4">
          <button
            type="button"
            onClick={onClose}
            disabled={submitting}
            className="tech-btn-ghost text-xs"
          >
            Отмена
          </button>
          <button type="submit" disabled={submitting} className="tech-btn-primary text-xs">
            {submitting ? "Отправляем…" : "Отправить жалобу"}
          </button>
        </div>
      </form>
    </div>
  );
}
