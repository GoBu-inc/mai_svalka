import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AlertTriangle, CheckCircle2, Info, X } from "lucide-react";

type ToastKind = "success" | "error" | "info";

interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
}

export interface ToastApi {
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
}

const TOAST_TTL_MS = 4000;
const MAX_TOASTS = 3;

const noop = (): void => undefined;

const ToastContext = createContext<ToastApi>({ success: noop, error: noop, info: noop });

/** `const toast = useToast(); toast.error("…")` — без провайдера не падает. */
export function useToast(): ToastApi {
  return useContext(ToastContext);
}

const KIND_STYLES: Record<ToastKind, { border: string; icon: typeof Info; iconClass: string }> = {
  success: { border: "border-l-signal-emerald", icon: CheckCircle2, iconClass: "text-signal-emerald" },
  error: { border: "border-l-signal-red", icon: AlertTriangle, iconClass: "text-signal-red" },
  info: { border: "border-l-cyan", icon: Info, iconClass: "text-cyan" },
};

export default function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const counter = useRef(0);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());

  useEffect(() => {
    const pending = timers.current;
    return () => {
      pending.forEach((timer) => clearTimeout(timer));
      pending.clear();
    };
  }, []);

  const remove = useCallback((id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id));
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  const push = useCallback(
    (kind: ToastKind, message: string) => {
      const text = message.trim();
      if (!text) return;
      counter.current += 1;
      const id = counter.current;
      setItems((prev) => [...prev.slice(-(MAX_TOASTS - 1)), { id, kind, message: text }]);
      timers.current.set(
        id,
        setTimeout(() => remove(id), TOAST_TTL_MS),
      );
    },
    [remove],
  );

  const api = useMemo<ToastApi>(
    () => ({
      success: (message: string) => push("success", message),
      error: (message: string) => push("error", message),
      info: (message: string) => push("info", message),
    }),
    [push],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="pointer-events-none fixed bottom-[var(--toast-bottom-offset,1.25rem)] right-5 z-50 flex w-[min(92vw,24rem)] flex-col gap-2">
        {items.map((item) => {
          const style = KIND_STYLES[item.kind];
          const Icon = style.icon;
          return (
            <div
              key={item.id}
              role="status"
              className={`pointer-events-auto flex items-start gap-3 border border-line border-l-2 bg-surface px-4 py-3 shadow-[0_18px_40px_rgba(0,0,0,0.45)] ${style.border}`}
            >
              <Icon size={17} className={`mt-0.5 shrink-0 ${style.iconClass}`} />
              <p className="flex-1 text-sm leading-relaxed text-ink">{item.message}</p>
              <button
                type="button"
                onClick={() => remove(item.id)}
                aria-label="Закрыть уведомление"
                className="shrink-0 text-ink-dim transition-colors hover:text-ink"
              >
                <X size={15} />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}
