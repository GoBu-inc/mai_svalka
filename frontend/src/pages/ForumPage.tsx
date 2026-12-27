import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowRight, MessageSquare, Plus, RefreshCw, Sparkles, UserRound } from "lucide-react";
import { getStats, getThreads, isAbortError, type Thread } from "../api";
import { FORUM_CATEGORIES, formatCount, formatDate, pluralRu } from "../lib/labels";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { ThreadListSkeleton } from "../components/Skeleton";
import { usePageTitle } from "../lib/usePageTitle";

const EMPTY_TEMPLATES = [
  { key: "exam", label: "Как проходит зачёт/экзамен?" },
  { key: "materials", label: "Поиск конспектов и лаб" },
  { key: "task", label: "Разбор сложной задачи" },
];

export default function ForumPage() {
  usePageTitle("Форум");
  const [searchParams, setSearchParams] = useSearchParams();
  const urlCategory = searchParams.get("category") ?? "";
  const activeCategory = FORUM_CATEGORIES.some((cat) => cat.id === urlCategory)
    ? urlCategory
    : FORUM_CATEGORIES[0].id;
  const setActiveCategory = (nextCat: string) => {
    setSearchParams({ category: nextCat }, { replace: false });
  };
  const [threads, setThreads] = useState<Thread[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [teacherCount, setTeacherCount] = useState<number | null>(null);

  // Живой счётчик для баннера «В базе уже N преподавателей МАИ» (из GET /stats).
  useEffect(() => {
    const controller = new AbortController();
    getStats(controller.signal)
      .then((stats) => {
        if (!controller.signal.aborted) setTeacherCount(stats.teachers);
      })
      .catch(() => {
        // Оставляем null — покажем текст без устаревшего числа.
      });
    return () => controller.abort();
  }, []);

  // Мягкая загрузка: список не сносится в «Загрузка…», а гаснет через opacity.
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    getThreads(activeCategory, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setThreads(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setThreads([]);
        setError(toRussianErrorMessage(requestError, "forum"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [activeCategory, reloadKey]);

  const active =
    FORUM_CATEGORIES.find((category) => category.id === activeCategory) ?? FORUM_CATEGORIES[0];
  const showSkeleton = loading && threads.length === 0;

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="tech-kicker flex items-center gap-2">
            <span className="h-1.5 w-1.5 rounded-full bg-cyan shadow-[0_0_10px_#38bdf8]" />
            05 / ФОРУМ
          </p>
          <h1 className="mt-3 text-3xl font-bold tracking-tight text-ink sm:text-4xl">
            Форум <span className="text-cyan">сообщества</span>
          </h1>
          <p className="mt-2 text-sm text-ink-muted">
            Выбирай направление и подключайся к обсуждению.
          </p>
        </div>
        <Link to={`/forum/new?category=${encodeURIComponent(activeCategory)}`} className="tech-btn-primary min-h-[40px]">
          <Plus size={15} />
          Создать тему
        </Link>
      </div>

      <section
        className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-4"
        aria-label="Разделы форума"
      >
        {FORUM_CATEGORIES.map((category) => {
          const Icon = category.icon;
          const isActive = category.id === activeCategory;
          return (
            <button
              key={category.id}
              type="button"
              onClick={() => setActiveCategory(category.id)}
              aria-pressed={isActive}
              className={`forum-category-tile ${category.tile}${isActive ? " is-active" : ""}`}
            >
              <span className="relative z-[1] flex w-full items-center justify-between font-mono text-[9px] uppercase tracking-[0.13em] text-ink-dim">
                <span>РАЗДЕЛ / {category.code}</span>
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{
                    background: "var(--tile)",
                    boxShadow: "0 0 10px var(--tile)",
                    opacity: isActive ? 1 : 0.55,
                  }}
                />
              </span>

              <span
                className="relative z-[1] mt-4 grid h-11 w-11 place-items-center border"
                style={{
                  color: "var(--tile)",
                  borderColor: "rgba(var(--tile-rgb), 0.45)",
                  background: "rgba(var(--tile-rgb), 0.09)",
                }}
              >
                <Icon size={20} />
              </span>

              <span className="relative z-[1] mt-3 text-sm font-bold text-ink">
                {category.label}
              </span>
              <span className="relative z-[1] mt-1 text-[11px] text-ink-muted">
                {category.description}
              </span>

              <ArrowRight
                size={16}
                className="absolute bottom-3.5 right-4 z-[1] opacity-80"
                style={{ color: "var(--tile)" }}
              />
            </button>
          );
        })}
      </section>

      <section className="mt-10">
        {active.id === "teachers" && (
          <Link
            to="/teachers"
            className="tech-card group mb-4 flex flex-wrap items-center gap-3 border-ai/30 bg-ai/5 p-4 transition-colors hover:border-ai/60"
          >
            <span className="grid h-9 w-9 shrink-0 place-items-center border border-ai/40 bg-ai/10 text-ai">
              <UserRound size={16} />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-semibold text-ink">
                Ищете досье и отзывы?
              </span>
              <span className="mt-0.5 block text-xs text-ink-muted">
                {teacherCount !== null
                  ? `В базе уже ${teacherCount} ${pluralRu(teacherCount, "преподаватель", "преподавателя", "преподавателей")} МАИ — требования, стиль и советы к экзамену.`
                  : "Требования, стиль и советы к экзамену по преподавателям МАИ."}
              </span>
            </span>
            <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-semibold text-ai transition-transform group-hover:translate-x-0.5">
              Открыть каталог
              <ArrowRight size={13} />
            </span>
          </Link>
        )}

        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-3">
          <div>
            <p className="tech-kicker">АКТИВНЫЙ РАЗДЕЛ / {active.code}</p>
            <h2 className="mt-2 text-xl font-bold text-ink">{active.label}</h2>
          </div>
          <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
            {showSkeleton ? "Загрузка…" : formatCount(threads.length, "тема", "темы", "тем")}
          </span>
        </div>

        <div className="mt-4">
          {showSkeleton && <ThreadListSkeleton count={3} />}

          {error && (
            <div className="tech-panel border-signal-red/40 p-4">
              <p className="text-sm text-signal-red">{error}</p>
              <button
                type="button"
                onClick={() => setReloadKey((value) => value + 1)}
                className="tech-btn-ghost mt-3 text-xs"
              >
                <RefreshCw size={13} />
                Повторить
              </button>
            </div>
          )}

          {!showSkeleton && !error && threads.length === 0 && (
            <div className="tech-panel border-dashed px-6 py-12 text-center">
              <span className="mx-auto grid h-11 w-11 place-items-center border border-cyan/35 text-cyan">
                <Plus size={20} />
              </span>
              <p className="mt-4 text-sm font-semibold text-ink">Пока здесь тихо</p>
              <p className="mx-auto mt-2 max-w-sm text-xs leading-relaxed text-ink-muted">
                В этом разделе ещё нет тем. Создай первую — и обсуждение появится здесь.
              </p>
              {/* Пакет G + UX-017: быстрые шаблоны тем и переходы из пустого состояния. */}
              <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
                <Link to={`/forum/new?category=${encodeURIComponent(activeCategory)}`} className="tech-btn-primary min-h-[40px] text-xs">
                  Создать первую тему
                  <ArrowRight size={13} />
                </Link>
                <Link to="/ai" className="tech-btn-ghost min-h-[40px] text-xs">
                  <Sparkles size={13} />
                  Спросить ИИ-поиск
                </Link>
              </div>
              <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                {EMPTY_TEMPLATES.map((tpl) => (
                  <Link
                    key={tpl.key}
                    to={`/forum/new?category=${encodeURIComponent(activeCategory)}&template=${tpl.key}`}
                    className="inline-flex min-h-[36px] items-center gap-1.5 border border-line bg-surface-2 px-3 py-1.5 text-xs text-ink-muted transition-colors hover:border-cyan/50 hover:text-ink"
                  >
                    <Plus size={12} className="text-cyan" />
                    {tpl.label}
                  </Link>
                ))}
              </div>
            </div>
          )}

          {threads.length > 0 && (
            <div
              aria-busy={loading}
              className={`grid gap-2.5 transition-opacity duration-150 ${
                loading ? "pointer-events-none opacity-60" : "opacity-100"
              }`}
            >
              {threads.map((thread) => (
                <Link
                  key={thread.id}
                  to={`/forum/${thread.id}`}
                  className="tech-card group flex flex-wrap items-center gap-4 p-4"
                >
                  <span className="grid h-9 w-9 shrink-0 place-items-center border border-cyan/30 bg-[#0B172B] text-cyan">
                    <MessageSquare size={15} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold text-ink">
                      {thread.title}
                    </span>
                    <span className="mt-1 block font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                      {formatCount(thread.posts_count ?? 0, "сообщение", "сообщения", "сообщений")} · обновлено {formatDate(thread.last_post_at || thread.updated_at || thread.created_at)}
                    </span>
                  </span>
                  <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-medium text-cyan">
                    Открыть обсуждение
                    <ArrowRight
                      size={13}
                      className="transition-transform group-hover:translate-x-0.5"
                    />
                  </span>
                </Link>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
