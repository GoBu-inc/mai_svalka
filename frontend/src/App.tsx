import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigationType,
} from "react-router-dom";
import { Bug, Radar, Scale, Send } from "lucide-react";
import ErrorBoundary from "./components/ErrorBoundary";
import ToastProvider from "./components/ToastProvider";
import AppHeader from "./components/AppHeader";
import OnboardingBanner from "./components/OnboardingBanner";
import BugReportModal from "./components/BugReportModal";
import LegalModal from "./components/LegalModal";
import ProfileProvider from "./context/ProfileContext";
import ProfileModal from "./components/ProfileModal";
import { TooltipProvider } from "@/components/ui/tooltip";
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

/** При переходе вперёд скроллим к началу; при Back/Forward (`POP`) сохраняем позицию браузера. */
function ScrollToTop() {
  const { pathname } = useLocation();
  const navigationType = useNavigationType();

  useEffect(() => {
    if (navigationType !== "POP") {
      window.scrollTo({ top: 0, behavior: "auto" });
    }
  }, [pathname, navigationType]);

  return null;
}

/** ErrorBoundary, сбрасывающий ошибку при смене маршрута/query. */
function RouteAwareErrorBoundary({ children }: { children: ReactNode }) {
  const location = useLocation();
  return <ErrorBoundary resetKey={location.pathname + location.search}>{children}</ErrorBoundary>;
}

/** Редирект со старого `/search?q=...` на `/library?q=...`. */
function SearchRedirect() {
  const { search } = useLocation();
  return <Navigate to={`/library${search}`} replace />;
}

export default function App() {
  const [bugOpen, setBugOpen] = useState(false);
  const [legalOpen, setLegalOpen] = useState(false);
  const inTma = isTelegramMiniApp();

  return (
    <ErrorBoundary>
      <ToastProvider>
        <TooltipProvider delayDuration={300}>
          <BrowserRouter>
            <ProfileProvider>
              <ScrollToTop />
              <div className="app-shell flex flex-col">
                <AppHeader
                  onOpenLegal={() => setLegalOpen(true)}
                  onOpenBug={() => setBugOpen(true)}
                />
                <OnboardingBanner />

                <main className="flex-1">
                  <RouteAwareErrorBoundary>
                    <Suspense fallback={<PageSkeleton />}>
                      <Routes>
                        <Route path="/" element={<HomePage />} />
                        <Route path="/tree" element={<TreePage />} />
                        <Route path="/teachers" element={<TeachersPage />} />
                        <Route path="/teachers/:id" element={<TeacherDetailPage />} />
                        <Route path="/ai" element={<AiAssistantPage />} />
                        <Route path="/library" element={<LibraryPage />} />
                        <Route path="/search" element={<SearchRedirect />} />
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
                  </RouteAwareErrorBoundary>
                </main>

                {/* Футер с юридическим дисклеймером (UGC) и кнопками «Правила» / «Сообщить о баге». */}
                <footer className="border-t border-line">
                  <div className="mx-auto max-w-[1440px] px-5 py-6 sm:px-8">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <span className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                        <Radar size={12} className="text-cyan" />
                        STUDENT DUMP
                        <span className="text-ink-dim">МАИ · студенческая библиотека</span>
                      </span>
                      <div className="flex flex-wrap items-center gap-2">
                        {TG_BOT_URL && !inTma && (
                          <a
                            href={TG_BOT_URL}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex min-h-[36px] items-center gap-1.5 rounded-[2px] border border-mai/50 bg-mai/10 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan transition-colors hover:border-cyan hover:text-ink"
                          >
                            <Send size={12} />
                            Telegram-бот
                          </a>
                        )}
                        <button
                          type="button"
                          onClick={() => setLegalOpen(true)}
                          className="inline-flex min-h-[36px] items-center gap-1.5 rounded-[2px] border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                        >
                          <Scale size={12} />
                          Правила и правообладателям
                        </button>
                        <button
                          type="button"
                          onClick={() => setBugOpen(true)}
                          className="inline-flex min-h-[36px] items-center gap-1.5 rounded-[2px] border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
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

              <ProfileModal />
              <BugReportModal open={bugOpen} onClose={() => setBugOpen(false)} />
              <LegalModal open={legalOpen} onClose={() => setLegalOpen(false)} />
            </ProfileProvider>
          </BrowserRouter>
        </TooltipProvider>
      </ToastProvider>
    </ErrorBoundary>
  );
}
