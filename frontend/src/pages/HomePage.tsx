import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  Database,
  Library,
  MessagesSquare,
  Network,
  Search,
  Send,
  Sparkles,
  UserRound,
} from "lucide-react";
import AiSearchWidget, { type AiSearchWidgetHandle } from "../components/AiSearchWidget";
import { getStats, type Stats } from "../api";
import { TG_BOT_URL } from "../lib/env";
import { usePageTitle } from "../lib/usePageTitle";

const statValue = (value: number | null): string => (value === null ? "…" : String(value));

const ENTRIES = [
  {
    code: "01",
    title: "Дерево МАИ",
    description:
      "Институт → предмет → преподаватель. Весь учебный граф МАИ со счётчиками кафедр и материалов.",
    to: "/tree",
    action: "Открыть дерево",
    icon: Network,
    accent: "border-t-cyan",
  },
  {
    code: "02",
    title: "Преподаватели и досье",
    description:
      "Требования, стиль преподавания, советы к экзамену и студенческие прозвища — из отзывов и ИИ-досье.",
    to: "/teachers",
    action: "Открыть каталог",
    icon: UserRound,
    accent: "border-t-ai",
  },
  {
    code: "03",
    title: "Библиотека",
    description:
      "Методички, лабораторные и пособия кафедр МАИ — с фильтрами по институту и предмету.",
    to: "/library",
    action: "Открыть библиотеку",
    icon: Library,
    accent: "border-t-mai",
  },
  {
    code: "04",
    title: "Форум студентов",
    description:
      "Разборы решений, вопросы по преподавателям и обмен опытом в четырёх разделах.",
    to: "/forum",
    action: "Перейти на форум",
    icon: MessagesSquare,
    accent: "border-t-signal-emerald",
  },
];

export default function HomePage() {
  const widgetRef = useRef<AiSearchWidgetHandle | null>(null);
  const [stats, setStats] = useState<Stats | null>(null);

  usePageTitle("Главная");

  // P1-6: единственный источник цифр — `GET /stats` (реальные counts из PostgreSQL).
  useEffect(() => {
    const controller = new AbortController();
    getStats(controller.signal)
      .then(setStats)
      .catch(() => {
        // Оставляем null — UI покажет «…» вместо выдуманного числа.
      });
    return () => controller.abort();
  }, []);

  return (
    <div className="mx-auto max-w-[1440px] px-5 pb-20 sm:px-8">
      <section className="hero-section">
        <div className="hero-copy">
          <p className="tech-kicker flex items-center">
            <span className="status-dot" />
            ЦИФРОВАЯ СРЕДА СТУДЕНТОВ МАИ
          </p>
          <h1 className="hero-title">
            ТВОЯ УЧЁБА.
            <br />
            <span>ТВОЯ ТЕРРИТОРИЯ.</span>
          </h1>
          <p className="hero-description">
            Материалы, решения и знания — в одном месте. Находи нужное по методичкам МАИ,
            спрашивай ИИ по досье преподавателей и делись своим.
          </p>

          <div className="mt-8 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={() => widgetRef.current?.focus("files")}
              className="tech-btn-primary"
            >
              <Search size={15} />
              Найти материал
              <ArrowRight size={15} />
            </button>
            <button
              type="button"
              onClick={() => widgetRef.current?.focus("ai")}
              className="inline-flex items-center justify-center gap-2 rounded-[3px] border border-ai/40 bg-ai/5 px-4 py-2.5 text-sm font-semibold text-ai transition-colors hover:border-ai/70 hover:bg-ai/10"
            >
              <Sparkles size={15} />
              Спросить ИИ
            </button>
            {/* Пакет G: ссылка на Telegram-бота, если задана VITE_TG_BOT_URL. */}
            {TG_BOT_URL && (
              <a
                href={TG_BOT_URL}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center justify-center gap-2 rounded-[3px] border border-cyan/40 bg-cyan/5 px-4 py-2.5 text-sm font-semibold text-cyan transition-colors hover:border-cyan/70 hover:bg-cyan/10"
              >
                <Send size={15} />
                Telegram-бот
              </a>
            )}
          </div>

          <div className="hero-meta">
            <div>
              <strong>{statValue(stats?.institutes ?? null)}</strong>
              <span>ИНСТИТУТОВ</span>
            </div>
            <div>
              <strong>{statValue(stats?.teachers ?? null)}</strong>
              <span>ПРЕПОДАВАТЕЛЕЙ</span>
            </div>
            <div>
              <strong className="flex items-center gap-1.5">
                <Sparkles size={13} className="text-ai" />
                {statValue(stats?.teachers_with_profile ?? null)}
              </strong>
              <span>ИИ-ДОСЬЕ</span>
            </div>
            <div>
              <strong className="flex items-center gap-1.5">
                <Database size={14} className="text-cyan" />
                {statValue(stats?.materials ?? null)}
              </strong>
              <span>МАТЕРИАЛОВ В БАЗЕ</span>
            </div>
          </div>
        </div>

        <div className="hero-visual" aria-label="Неоновое изображение самолёта с гербом МАИ">
          <picture>
            <source
              type="image/webp"
              srcSet="/su57-hero-800.webp 800w, /su57-hero.webp 1400w"
              sizes="(max-width: 768px) 100vw, 720px"
            />
            <img
              src="/su57-hero.webp"
              alt="Су-57 в неоновой сине-красной цифровой визуализации с гербом МАИ"
              loading="eager"
              decoding="async"
            />
          </picture>
          <div className="visual-vignette" />
          <span className="visual-cross cross-one">＋</span>
          <span className="visual-cross cross-two">＋</span>
          <span className="visual-index">МАИ / 01</span>
          <span className="visual-caption">
            ENGINEERED FOR
            <br />
            THE NEXT GENERATION
          </span>
        </div>
      </section>

      <section className="mx-auto mt-14 w-full max-w-[1000px]">
        <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="tech-kicker">ПОИСК ПО БАЗЕ</p>
            <h2 className="mt-2 text-2xl font-bold tracking-tight text-ink sm:text-3xl">
              Найди то, что нужно
            </h2>
          </div>
          <p className="max-w-xs text-xs leading-relaxed text-ink-muted sm:text-right">
            Лекции, лабораторные, конспекты
            <br />
            и ответы по досье преподавателей.
          </p>
        </div>
        <AiSearchWidget ref={widgetRef} />
      </section>

      <section className="mt-14 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        {ENTRIES.map((entry) => {
          const Icon = entry.icon;
          return (
            <Link
              key={entry.to}
              to={entry.to}
              className={`tech-card group flex flex-col border-t-2 p-5 ${entry.accent}`}
            >
              <span className="flex items-center justify-between">
                <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-dim">
                  {entry.code} / РАЗДЕЛ
                </span>
                <Icon size={17} className="text-cyan" />
              </span>
              <span className="mt-4 text-base font-bold text-ink">{entry.title}</span>
              <span className="mt-2 flex-1 text-xs leading-relaxed text-ink-muted">
                {entry.description}
              </span>
              <span className="mt-4 inline-flex items-center gap-1.5 text-xs font-semibold text-cyan transition-transform group-hover:translate-x-0.5">
                {entry.action}
                <ArrowRight size={13} />
              </span>
            </Link>
          );
        })}
      </section>
    </div>
  );
}
