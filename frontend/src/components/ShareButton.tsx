import { useEffect, useRef, useState } from "react";
import { Check, Link2 } from "lucide-react";
import { copyTextWithFallback } from "../lib/clipboard";
import { sanitizePublicPageUrl } from "../lib/urlSafety";
import { useToast } from "./ToastProvider";

const DEFAULT_CLASS =
  "inline-flex min-h-[36px] items-center justify-center gap-1.5 rounded-[2px] border border-line bg-transparent px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink";

interface ShareButtonProps {
  /** Подпись кнопки (по умолчанию «Поделиться»). */
  label?: string;
  /** Дополнительные/переопределяющие классы (например, chip в карточке). */
  className?: string;
}

/** «Поделиться» — копирует очищенный от TMA-параметров URL и показывает toast. */
export default function ShareButton({ label = "Поделиться", className }: ShareButtonProps) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  const handleCopy = async () => {
    const url = sanitizePublicPageUrl(window.location.href);
    const ok = await copyTextWithFallback(url);
    if (!mountedRef.current) return;
    if (!ok) {
      toast.error("Не удалось скопировать ссылку — скопируйте её из адресной строки.");
      return;
    }
    setCopied(true);
    toast.success("Ссылка скопирована");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      if (mountedRef.current) setCopied(false);
    }, 2200);
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      aria-label="Скопировать ссылку на страницу"
      title="Скопировать ссылку"
      className={className ? `min-h-[36px] ${className}` : DEFAULT_CLASS}
    >
      {copied ? <Check size={12} /> : <Link2 size={12} />}
      {copied ? "Ссылка скопирована" : label}
    </button>
  );
}
