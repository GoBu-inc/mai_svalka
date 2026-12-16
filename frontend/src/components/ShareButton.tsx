import { useEffect, useRef, useState } from "react";
import { Check, Link2 } from "lucide-react";
import { useToast } from "./ToastProvider";

const DEFAULT_CLASS =
  "inline-flex items-center justify-center gap-1.5 rounded-[2px] border border-line bg-transparent px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink";

/**
 * Копирование текста в буфер: Clipboard API (только HTTPS/secure context) +
 * fallback через скрытый `textarea` и `execCommand("copy")` для HTTP.
 */
async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Упало разрешение/не secure context — пробуем fallback ниже.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.left = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    area.setSelectionRange(0, area.value.length);
    const copied = document.execCommand("copy");
    document.body.removeChild(area);
    return copied;
  } catch {
    return false;
  }
}

interface ShareButtonProps {
  /** Подпись кнопки (по умолчанию «Поделиться»). */
  label?: string;
  /** Дополнительные/переопределяющие классы (например, chip в карточке). */
  className?: string;
}

/** Пакет G: «Поделиться» — копирует `window.location.href` и показывает toast. */
export default function ShareButton({ label = "Поделиться", className }: ShareButtonProps) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  const handleCopy = async () => {
    const url = window.location.href;
    const ok = await copyText(url);
    if (!ok) {
      toast.error("Не удалось скопировать ссылку — скопируйте её из адресной строки.");
      return;
    }
    setCopied(true);
    toast.success("Ссылка скопирована");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 2200);
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      aria-label="Скопировать ссылку на страницу"
      title="Скопировать ссылку"
      className={className ?? DEFAULT_CLASS}
    >
      {copied ? <Check size={12} /> : <Link2 size={12} />}
      {copied ? "Ссылка скопирована" : label}
    </button>
  );
}
