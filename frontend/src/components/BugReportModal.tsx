import { useEffect, useRef, useState } from "react";
import { Bug, Image as ImageIcon, X } from "lucide-react";
import { submitReport } from "../api";
import { useToast } from "./ToastProvider";

const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;

const AREAS = [
  { value: "ui_bug", label: "Интерфейс / вёрстка" },
  { value: "search_bug", label: "Поиск и фильтры" },
  { value: "upload_bug", label: "Загрузка материала" },
  { value: "other", label: "Другое" },
] as const;

type AreaValue = (typeof AREAS)[number]["value"];

interface BugReportModalProps {
  open: boolean;
  onClose: () => void;
}

/** Модалка «Сообщить о баге»: адрес страницы, размер экрана и UA подхватываются сами. */
export default function BugReportModal({ open, onClose }: BugReportModalProps) {
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const errorsRef = useRef<string[]>([]);
  const [category, setCategory] = useState<AreaValue>("ui_bug");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (open) return;
    setCategory("ui_bug");
    setDescription("");
    setFile(null);
    setError("");
    setSubmitting(false);
    errorsRef.current = [];
  }, [open]);

  // Пока модалка открыта — копим ошибки консоли/необработанные исключения (до 10 штук).
  useEffect(() => {
    if (!open) return;
    const pushError = (message: string) => {
      const text = message.trim();
      if (!text || errorsRef.current.includes(text)) return;
      errorsRef.current = [...errorsRef.current.slice(-9), text];
    };
    const onError = (event: ErrorEvent) => pushError(event.message || "window.error");
    const onRejection = (event: PromiseRejectionEvent) =>
      pushError(String(event.reason ?? "unhandledrejection"));
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
    };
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
    if (description.trim().length < 5) {
      setError("Опишите, что пошло не так (минимум 5 символов).");
      return;
    }
    setSubmitting(true);
    const data = new FormData();
    data.append("kind", "bug_report");
    data.append("category", category);
    data.append("description", description.trim());
    data.append("page_url", window.location.href);
    data.append(
      "client_meta",
      JSON.stringify({
        viewport: { width: window.innerWidth, height: window.innerHeight },
        user_agent: navigator.userAgent,
        console_errors: errorsRef.current,
      }),
    );
    if (file) data.append("attachment", file, file.name);
    try {
      const result = await submitReport(data);
      toast.success(result.message);
      onClose();
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Не удалось отправить баг-репорт";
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
      aria-label="Сообщить о баге"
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
          <div>
            <p className="tech-kicker inline-flex items-center gap-1.5">
              <Bug size={12} /> Баг-репорт
            </p>
            <h2 className="mt-1.5 text-lg font-bold leading-snug text-ink">Сообщить о баге</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть окно баг-репорта"
            className="grid h-8 w-8 shrink-0 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
          >
            <X size={14} />
          </button>
        </div>

        <p className="mt-2 font-mono text-[10px] leading-relaxed text-slate-400">
          Прикрепим адрес страницы и размер экрана · {window.innerWidth}×{window.innerHeight}
          <br />
          <span className="text-slate-300">{window.location.pathname || "/"}</span>
        </p>

        <label className="mt-4 block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Область
          </span>
          <select
            value={category}
            onChange={(event) => setCategory(event.target.value as AreaValue)}
            className="tech-input"
          >
            {AREAS.map((area) => (
              <option key={area.value} value={area.value}>
                {area.label}
              </option>
            ))}
          </select>
        </label>

        <label className="mt-3 block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Что пошло не так *
          </span>
          <textarea
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            className="tech-input min-h-[96px] resize-y placeholder:text-slate-500"
            placeholder="Опишите шаги: что нажали и что получилось"
            maxLength={2000}
            required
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
            {submitting ? "Отправляем…" : "Отправить отчёт"}
          </button>
        </div>
      </form>
    </div>
  );
}
