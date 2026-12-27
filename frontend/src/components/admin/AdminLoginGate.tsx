import { useEffect, useState, type FormEvent } from "react";
import { AlertTriangle, Eye, EyeOff, KeyRound, Lock, ShieldCheck } from "lucide-react";
import {
  AdminAuthError,
  clearAdminToken,
  fetchAdminOverview,
  setAdminToken,
  type AdminOverview,
} from "../../api/admin";
import { extractErrorMessage } from "./adminFormat";

interface AdminLoginGateProps {
  initialError: string | null;
  onAuthenticated: (overview: AdminOverview) => void;
}

export default function AdminLoginGate({
  initialError,
  onAuthenticated,
}: AdminLoginGateProps) {
  const [tokenInput, setTokenInput] = useState("");
  const [showToken, setShowToken] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(initialError);

  useEffect(() => {
    setError(initialError);
  }, [initialError]);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleaned = tokenInput.trim();
    if (!cleaned) {
      setError("Введите токен администратора.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const overview = await fetchAdminOverview(cleaned);
      setAdminToken(cleaned);
      setTokenInput("");
      onAuthenticated(overview);
    } catch (err) {
      clearAdminToken();
      if (err instanceof AdminAuthError) {
        setError("Неверный токен администратора (доступ запрещён).");
      } else {
        setError(extractErrorMessage(err, "Не удалось проверить токен."));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-[480px] items-center px-4 py-12">
      <div className="tech-panel w-full border-cyan/30 p-6 sm:p-8">
        <div className="flex items-center gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center border border-[#0EA5E9]/50 bg-[#0EA5E9]/10 text-[#38BDF8]">
            <Lock size={18} />
          </span>
          <div className="min-w-0">
            <p className="tech-kicker text-[#38BDF8]">CONTROL PANEL // RESTRICTED</p>
            <h1 className="mt-0.5 text-lg font-bold text-ink">Вход в админ-панель</h1>
          </div>
        </div>

        <p className="mt-4 text-xs leading-relaxed text-ink-muted">
          Доступ по <code className="font-mono text-[#38BDF8]">ADMIN_API_TOKEN</code>. Токен
          сохраняется только в <code className="font-mono text-ink">sessionStorage</code> текущей
          вкладки и передаётся исключительно в заголовке{" "}
          <code className="font-mono text-ink">X-Admin-Token</code>.
        </p>

        {error && (
          <div
            role="alert"
            className="mt-4 flex items-start gap-2.5 border border-signal-red/40 bg-signal-red/10 px-3.5 py-2.5 text-xs text-signal-red"
          >
            <AlertTriangle size={15} className="mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} className="mt-5 space-y-4" autoComplete="off">
          <div>
            <label
              htmlFor="admin-token-input"
              className="mb-1.5 block font-mono text-[11px] uppercase tracking-[0.1em] text-ink-muted"
            >
              Токен администратора
            </label>
            <div className="relative">
              <KeyRound
                size={15}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-dim"
              />
              <input
                id="admin-token-input"
                name="admin_token"
                type={showToken ? "text" : "password"}
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="Введите ADMIN_API_TOKEN"
                autoComplete="off"
                spellCheck={false}
                disabled={submitting}
                className="tech-input pl-9 pr-12 font-mono text-xs"
              />
              <button
                type="button"
                onClick={() => setShowToken((prev) => !prev)}
                aria-label={showToken ? "Скрыть токен" : "Показать токен"}
                className="absolute right-1.5 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-[2px] text-ink-dim transition-colors hover:text-[#38BDF8]"
              >
                {showToken ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
          </div>

          <button
            type="submit"
            disabled={submitting || !tokenInput.trim()}
            className="inline-flex w-full items-center justify-center gap-2 rounded-[3px] bg-[#0EA5E9] px-4 py-2.5 text-sm font-semibold text-[#05080E] transition-colors hover:bg-[#38BDF8] disabled:cursor-not-allowed disabled:opacity-50"
          >
            <ShieldCheck size={16} />
            {submitting ? "Проверка токена..." : "Войти в панель"}
          </button>
        </form>
      </div>
    </div>
  );
}
