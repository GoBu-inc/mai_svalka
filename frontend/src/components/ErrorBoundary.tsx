import { Component, type ErrorInfo, type ReactNode } from "react";
import { RotateCcw, ShieldAlert } from "lucide-react";

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/**
 * Ловит любые рендер-краши (раньше React размонтировал всё приложение —
 * «белый экран» при `m.files.map` на ответе `{detail: ...}`).
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // UI восстановления уже отображается пользователю; без спама в консоль (W4-03 P3-07).
  }

  private handleReset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;

    return (
      <div className="min-h-screen bg-canvas px-4 py-16 text-ink">
        <div className="mx-auto max-w-2xl tech-panel p-8">
          <div className="flex items-center gap-3">
            <span className="grid h-11 w-11 place-items-center border border-signal-red/40 bg-signal-red/10 text-signal-red">
              <ShieldAlert size={20} />
            </span>
            <div>
              <p className="font-mono text-[11px] uppercase tracking-[0.14em] text-signal-red">
                System / error
              </p>
              <h1 className="text-xl font-bold">Интерфейс остановлен</h1>
            </div>
          </div>

          <p className="mt-6 text-sm leading-relaxed text-ink-muted">
            Экран упал из-за непредвиденной ошибки. Данные не потеряны — просто вернитесь
            на главную или перезагрузите страницу.
          </p>

          <pre className="mt-4 max-h-40 overflow-auto border border-line bg-[#060C16] p-3 font-mono text-[11px] leading-relaxed text-ink-dim">
            {error.message}
          </pre>

          <div className="mt-6 flex flex-wrap gap-3">
            <a href="/" className="tech-btn-primary">
              На главную
            </a>
            <button type="button" onClick={() => window.location.reload()} className="tech-btn-ghost">
              <RotateCcw size={15} />
              Перезагрузить
            </button>
            <button type="button" onClick={this.handleReset} className="tech-btn-ghost">
              Попробовать снова
            </button>
          </div>
        </div>
      </div>
    );
  }
}
