import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { Bug, Plus, Radar, Scale, Send } from "lucide-react";
import ErrorBoundary from "./components/ErrorBoundary";
import ToastProvider from "./components/ToastProvider";
import HeaderSearch from "./components/HeaderSearch";
import BugReportModal from "./components/BugReportModal";
import LegalModal from "./components/LegalModal";
import ProfileProvider from "./context/ProfileContext";
import ProfileChip from "./components/ProfileChip";
import ProfileModal from "./components/ProfileModal";
import { TG_BOT_URL } from "./lib/env";
import { isTelegramMiniApp } from "./lib/telegramWebApp";

const HomePage = lazy(() => import("./pages/HomePage"));
const LibraryPage = lazy(() => import("./pages/LibraryPage"));
const MaterialPage = lazy(() => import("./pages/MaterialPage"));
const UploadPage = lazy(() => import("./pages/UploadPage"));
const ForumPage = lazy(() => import("./pages/ForumPage"));
const CreateThreadPage = lazy(() => import("./pages/CreateThreadPage"));
const ThreadPage = lazy(() => import("./pages/ThreadPage"));
const NotFoundPage = lazy(() => import("./pages/NotFoundPage"));
const TreePage = lazy(() => import("./pages/TreePage"));
const TeachersPage = lazy(() => import("./pages/TeachersPage"));
const TeacherDetailPage = lazy(() => import("./pages/TeacherDetailPage"));
const AiAssistantPage = lazy(() => import("./pages/AiAssistantPage"));
const ProfilePage = lazy(() => import("./pages/ProfilePage"));
const AdminPage = lazy(() => import("./pages/AdminPage"));

function PageSkeleton() {
  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8" aria-busy="true" aria-live="polite">
      <div className="tech-panel space-y-3 p-6">
        <div className="h-3 w-32 animate-pulse rounded-[2px] bg-surface-2" />
        <div className="h-7 w-2/3 animate-pulse rounded-[2px] bg-surface-2" />
        <div className="h-4 w-1/2 animate-pulse rounded-[2px] bg-surface-2" />
      </div>
    </div>
  );
}

const NAV_ITEMS = [
  { to: "/", label: "Главная", end: true },
  { to: "/tree", label: "Дерево МАИ", end: false },
  { to: "/teachers", label: "Преподаватели", end: false },
  { to: "/library", label: "Библиотека", end: false },
  { to: "/ai", label: "ИИ-поиск", end: false },
  { to: "/forum", label: "Форум", end: false },
  // «Кабинет» живёт только в ProfileChip справа (чип «Кабинет ★ N»):
  // дубль пункта в меню убран в Фазе 7D-1.
];


/** При смене маршрута возвращаемся к началу страницы (без «залипшего» скролла). */
function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: "auto" });
  }, [pathname]);
  return null;
}

/** Пункт мобильной навигации: активная вкладка сама подъезжает к центру (не под fade-градиентом). */
function NavItem({ to, label, end }: { to: string; label: string; end: boolean }) {
  const ref = useRef<HTMLAnchorElement | null>(null);
  const { pathname } = useLocation();
  const isActive = end ? pathname === to : pathname === to || pathname.startsWith(`${to}/`);

  useEffect(() => {
    if (!isActive) return;
    if (typeof window === "undefined" || !window.matchMedia("(max-width: 639px)").matches) return;
    ref.current?.scrollIntoView({ inline: "center", block: "nearest" });
  }, [isActive, pathname]);

  return (
    <NavLink
      ref={ref}
      to={to}
      end={end}
      className={({ isActive: active }) =>
        `relative shrink-0 whitespace-nowrap px-2 py-2 text-xs font-medium transition-colors sm:px-3 sm:text-[13px] lg:px-1.5 lg:text-[12px] xl:px-2.5 xl:text-[13px] ${
          active ? "text-ink" : "text-ink-muted hover:text-ink"
        }`
      }
    >
      {label}
      <span
        className={`absolute inset-x-2 -bottom-[1px] h-[2px] transition-opacity ${
          isActive ? "bg-cyan opacity-100 shadow-[0_0_10px_#38bdf8]" : "opacity-0"
        }`}
      />
    </NavLink>
  );
}

export default function App() {
  const [bugOpen, setBugOpen] = useState(false);
  const [legalOpen, setLegalOpen] = useState(false);
  const inTma = isTelegramMiniApp();

  return (
    <ErrorBoundary>
      <ToastProvider>
        <BrowserRouter>
          <ProfileProvider>
            <ScrollToTop />
            <div className="app-shell flex min-h-screen flex-col">
              <header className="sticky top-0 z-30 border-b border-line bg-canvas/85 backdrop-blur-md">
                <nav
                  className={`mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-x-2 gap-y-1 px-3 sm:px-8 lg:flex-nowrap lg:gap-x-1 xl:gap-x-3 ${
                    inTma ? "min-h-[56px] py-1.5" : "min-h-[72px] py-2"
                  }`}
                >
                  <Link to="/" className="group flex shrink-0 items-center gap-3">
                    <span className="grid h-9 w-9 -rotate-6 place-items-center border border-mai/60 font-mono text-[11px] font-semibold text-cyan shadow-[0_0_18px_rgba(7,92,255,0.27)] transition-transform group-hover:rotate-0">
                      SD
                    </span>
                    {/* L-16: на 1024–1279 словесный логотип скрыт — он иначе выталкивал
                        «Форум» и правый блок за край экрана (горизонтальный overflow). */}
                    <span className="hidden font-mono text-[12px] font-semibold tracking-[0.16em] text-ink sm:block lg:hidden xl:block">
                      STUDENT <span className="text-cyan">DUMP</span>
                    </span>
                  </Link>

                  {/* Мобилка: меню уезжает на вторую строку (order-3 + w-full) и скроллится.
                      Десктоп (lg+): flex-nowrap у шапки, меню сжимается и не переносит строку. */}
                  <div className="no-scrollbar nav-fade order-3 -mx-1 flex w-full min-w-0 items-center gap-0.5 overflow-x-auto overflow-y-hidden px-1 pr-6 sm:order-none sm:mx-0 sm:w-auto sm:gap-2 sm:px-0 sm:pr-0 lg:flex-1 lg:justify-center lg:gap-0.5 lg:px-1 xl:gap-1">
                    {NAV_ITEMS.map((item) => (
                      <NavItem key={item.to} to={item.to} label={item.label} end={item.end} />
                    ))}
                  </div>

                  {/* Правый блок не переносится: чип группы ужимается (truncate), кнопка — shrink-0. */}
                  <div className="flex min-w-0 items-center gap-1 sm:gap-1.5 lg:shrink-0 xl:gap-2">
                    {/* Глобальный поиск: Ctrl/Cmd+K и мобильная кнопка открывают Command Palette */}
                    <HeaderSearch />
                    <ProfileChip />
                    <Link
                      to="/upload"
                      className="tech-btn-primary shrink-0 px-2.5 py-2 text-xs sm:px-3 sm:text-sm"
                    >
                      <Plus size={15} />
                      {/* Короткая подпись: «+ Загрузить» (на совсем узких экранах — только «+»). */}
                      <span className="hidden sm:inline">Загрузить</span>
                    </Link>
                  </div>
                </nav>
              </header>


              <main className="flex-1">
                <Suspense fallback={<PageSkeleton />}>
                  <Routes>
                    <Route path="/" element={<HomePage />} />
                    <Route path="/tree" element={<TreePage />} />
                    <Route path="/teachers" element={<TeachersPage />} />
                    <Route path="/teachers/:id" element={<TeacherDetailPage />} />
                    <Route path="/ai" element={<AiAssistantPage />} />
                    <Route path="/library" element={<LibraryPage />} />
                    <Route path="/m/:id" element={<MaterialPage />} />
                    <Route path="/upload" element={<UploadPage />} />
                    <Route path="/forum" element={<ForumPage />} />
                    <Route path="/forum/new" element={<CreateThreadPage />} />
                    <Route path="/forum/:id" element={<ThreadPage />} />
                    <Route path="/profile" element={<ProfilePage />} />
                    <Route path="/admin" element={<AdminPage />} />
                    <Route path="*" element={<NotFoundPage />} />
                  </Routes>
                </Suspense>
              </main>

              {/* Пакет G: аккуратный футер с юридическим дисклеймером (UGC) и
                  ссылками «Правила и правообладателям» / Telegram-бот. */}
              <footer className="border-t border-line">
                <div className="mx-auto max-w-[1440px] px-5 py-6 sm:px-8">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <span className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                      <Radar size={12} className="text-cyan" />
                      STUDENT DUMP
                      <span className="text-ink-dim/70">МАИ · студенческая библиотека</span>
                    </span>
                    <div className="flex flex-wrap items-center gap-2">
                      {TG_BOT_URL && !inTma && (
                        <a
                          href={TG_BOT_URL}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1.5 border border-cyan/40 bg-cyan/5 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan transition-colors hover:border-cyan/70 hover:text-ink"
                        >
                          <Send size={12} />
                          Telegram-бот
                        </a>
                      )}
                      <button
                        type="button"
                        onClick={() => setLegalOpen(true)}
                        className="inline-flex items-center gap-1.5 border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                      >
                        <Scale size={12} />
                        Правила и правообладателям
                      </button>
                      <button
                        type="button"
                        onClick={() => setBugOpen(true)}
                        className="inline-flex items-center gap-1.5 border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                      >
                        <Bug size={12} />
                        Сообщить о баге
                      </button>
                    </div>
                  </div>
                  <p className="mt-4 max-w-[1100px] text-[11px] leading-relaxed text-ink-dim">
                    STUDENT DUMP — неофициальная площадка с пользовательскими учебными материалами
                    студентов (UGC); не является официальным ресурсом МАИ. Материалы размещают
                    студенты; контакты и личные данные маскируются, жалобы и обращения
                    правообладателей обрабатываются через кнопку «Пожаловаться» на карточке
                    материала.
                  </p>
                </div>
              </footer>
            </div>


            {/* Шторка выбора группы: одна на всё приложение (Фаза 7B). */}
            <ProfileModal />
            <BugReportModal open={bugOpen} onClose={() => setBugOpen(false)} />
            <LegalModal open={legalOpen} onClose={() => setLegalOpen(false)} />
          </ProfileProvider>
        </BrowserRouter>
      </ToastProvider>
    </ErrorBoundary>
  );
}

