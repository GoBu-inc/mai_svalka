import { useEffect, useRef, useState } from "react";
import { Bug, Image as ImageIcon, X } from "lucide-react";
import { isAbortError, submitReport } from "../api";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { sanitizePublicPageUrl } from "../lib/urlSafety";
import { useToast } from "./ToastProvider";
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

/** Модалка «Сообщить о баге»: адрес страницы, размер экрана и UA подхватываются безопасно. */
export default function BugReportModal({ open, onClose }: BugReportModalProps) {
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const errorsRef = useRef<string[]>([]);
  const submitAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const [category, setCategory] = useState<AreaValue>("ui_bug");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      submitAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (open) return;
    submitAbortRef.current?.abort();
    submitAbortRef.current = null;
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

    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;

    setSubmitting(true);
    const data = new FormData();
    data.append("kind", "bug_report");
    data.append("category", category);
    data.append("description", description.trim());
    data.append("page_url", sanitizePublicPageUrl(window.location.href));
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
      const result = await submitReport(data, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      toast.success(result.message);
      onClose();
    } catch (requestError) {
      if (isAbortError(requestError) || controller.signal.aborted || !mountedRef.current) return;
      const message = toRussianErrorMessage(requestError, "generic");
      setError(message);
      toast.error(message);
    } finally {
      if (submitAbortRef.current === controller) {
        submitAbortRef.current = null;
      }
      if (mountedRef.current) {
        setSubmitting(false);
      }
    }
  };

  const viewportText =
    typeof window !== "undefined" ? `${window.innerWidth}×${window.innerHeight}` : "";
  const currentPath = typeof window !== "undefined" ? window.location.pathname || "/" : "/";

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen && !submitting) onClose();
      }}
    >
      <DialogContent
        className="max-w-[520px]"
        closeLabel="Закрыть окно баг-репорта"
        onEscapeKeyDown={(event) => {
          if (submitting) event.preventDefault();
        }}
        onPointerDownOutside={(event) => {
          if (submitting) event.preventDefault();
        }}
      >
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <p className="tech-kicker inline-flex items-center gap-1.5">
              <Bug size={12} /> Баг-репорт
            </p>
            <DialogTitle>Сообщить о баге</DialogTitle>
            <DialogDescription className="font-mono text-[10px]">
              Прикрепим адрес страницы и размер экрана · {viewportText} ·{" "}
              <span className="text-slate-300">{currentPath}</span>
            </DialogDescription>
          </DialogHeader>

          <div className="mt-4">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
              Область
            </span>
            <DarkSelect
              value={category}
              onValueChange={(next) => setCategory(next as AreaValue)}
              options={AREAS}
              ariaLabel="Область баг-репорта"
            />
          </div>

          <label className="mt-3 block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
              Что пошло не так *
            </span>
            <textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="tech-input min-h-[96px] resize-y placeholder:text-ink-dim"
              placeholder="Опишите шаги: что нажали и что получилось"
              maxLength={2000}
              required
            />
          </label>

          <div className="mt-3">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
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
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => inputRef.current?.click()}
              >
                <ImageIcon size={13} /> Прикрепить скриншот
              </Button>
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
            <div
              role="alert"
              className="mt-3 border border-signal-red/40 bg-signal-red/5 px-3 py-2 text-xs text-signal-red"
            >
              {error}
            </div>
          )}

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onClose}
              disabled={submitting}
            >
              Отмена
            </Button>
            <Button type="submit" size="sm" disabled={submitting}>
              {submitting ? "Отправляем…" : "Отправить отчёт"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
