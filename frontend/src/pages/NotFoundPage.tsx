import { Link } from "react-router-dom";
import { Compass, Home } from "lucide-react";
import { usePageTitle } from "../lib/usePageTitle";

export default function NotFoundPage() {
  usePageTitle("Страница не найдена");
  return (
    <div className="mx-auto flex max-w-3xl flex-col items-start px-5 py-24 sm:px-8">
      <div className="tech-panel w-full p-8">
        <div className="flex items-center gap-3">
          <span className="grid h-11 w-11 place-items-center border border-cyan/40 bg-cyan/10 text-cyan">
            <Compass size={20} />
          </span>
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.14em] text-cyan">
              404 / Route not found
            </p>
            <h1 className="text-xl font-bold text-ink">Маршрут не найден</h1>
          </div>
        </div>

        <p className="mt-6 text-sm leading-relaxed text-ink-muted">
          Такой страницы нет в студенческой среде МАИ. Возможно, ссылка устарела или в адресе
          опечатка.
        </p>

        <div className="mt-6 flex flex-wrap gap-3">
          <Link to="/" className="tech-btn-primary">
            <Home size={15} />
            На главную
          </Link>
          <Link to="/library" className="tech-btn-ghost">
            В библиотеку
          </Link>
        </div>
      </div>
    </div>
  );
}
