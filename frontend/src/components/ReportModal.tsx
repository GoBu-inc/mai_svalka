import { useEffect, useRef, useState } from "react";
import { Flag, Image as ImageIcon, X } from "lucide-react";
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
  const submitAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const [category, setCategory] = useState<ReasonValue>("trash");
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
    setCategory("trash");
    setDescription("");
    setFile(null);
    setError("");
    setSubmitting(false);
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
    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;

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
    data.append("page_url", sanitizePublicPageUrl(window.location.href));
    data.append(
      "client_meta",
      JSON.stringify({
        viewport: { width: window.innerWidth, height: window.innerHeight },
        user_agent: navigator.userAgent,
      }),
    );
    if (file) data.append("attachment", file, file.name);

    try {
      const result = await submitReport(data, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      if (result.status === "auto_quarantined") {
        toast.info(result.message);
      } else {
        toast.success(result.message);
      }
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

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen && !submitting) onClose();
      }}
    >
      <DialogContent
        className="max-w-[520px]"
        closeLabel="Закрыть окно жалобы"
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
              <Flag size={12} /> {forumTarget ? "Жалоба на форум" : "Жалоба на материал"}
            </p>
            <DialogTitle className="truncate">
              {forumTarget ? forumTarget.title : materialTitle || `Материал #${materialId}`}
            </DialogTitle>
            <DialogDescription>
              Выберите причину обращения — жалоба уйдёт в автоматический триаж и администратору.
            </DialogDescription>
          </DialogHeader>

          <fieldset className="mt-4">
            <legend className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
              Причина
            </legend>
            <div className="space-y-1.5">
              {REASONS.map((reason) => (
                <label
                  key={reason.value}
                  className={`flex cursor-pointer items-center gap-2.5 rounded-[2px] border px-3 py-2 text-sm transition-colors ${
                    category === reason.value
                      ? "border-mai/60 bg-mai/10 text-ink"
                      : "border-line bg-surface-2 text-ink-muted hover:border-line-strong hover:text-ink"
                  }`}
                >
                  <input
                    type="radio"
                    name="report-reason"
                    value={reason.value}
                    checked={category === reason.value}
                    onChange={() => setCategory(reason.value)}
                    className="h-4 w-4 accent-[#0EA5E9]"
                  />
                  {reason.label}
                </label>
              ))}
            </div>
          </fieldset>

          <label className="mt-3 block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
              Комментарий
            </span>
            <textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="tech-input min-h-[84px] resize-y placeholder:text-ink-dim"
              placeholder="Что именно не так? (необязательно)"
              maxLength={2000}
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

          <p className="mt-3 text-[11px] leading-relaxed text-ink-dim">
            Система может автоматически замаскировать контакты или временно скрыть материал до
            проверки администратором. Файл при этом не удаляется.
          </p>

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
              {submitting ? "Отправляем…" : "Отправить жалобу"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
