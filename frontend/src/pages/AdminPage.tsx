import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Flag,
  Inbox,
  LogOut,
  RefreshCw,
  ShieldAlert,
  ShieldBan,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";
import {
  AdminAuthError,
  clearAdminToken,
  fetchAdminOverview,
  getAdminToken,
  type AdminOverview,
} from "../api/admin";
import { isAbortError } from "../api/client";
import { invalidateAdminCache } from "../lib/adminTabCache";
import { useProfile } from "../context/ProfileContext";
import { useToast } from "../components/ToastProvider";
import AdminLoginGate from "../components/admin/AdminLoginGate";
import ModerationTab from "../components/admin/ModerationTab";
import OutboxDlqTab from "../components/admin/OutboxDlqTab";
import ReportsTab from "../components/admin/ReportsTab";
import ScraperQuotasTab from "../components/admin/ScraperQuotasTab";
import TakedownsTab from "../components/admin/TakedownsTab";
import { extractErrorMessage } from "../components/admin/adminFormat";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

type AdminTabKey = "moderation" | "reports" | "outbox" | "takedowns" | "scraper";

interface TabDef {
  key: AdminTabKey;
  label: string;
  icon: LucideIcon;
  badge: (overview: AdminOverview) => number | null;
  alert?: (overview: AdminOverview) => boolean;
}

const TABS: TabDef[] = [
  { key: "moderation", label: "Модерация", icon: ShieldCheck, badge: (o) => o.pending_moderation },
  { key: "reports", label: "Жалобы", icon: Flag, badge: (o) => o.open_reports },
  { key: "outbox", label: "Outbox DLQ", icon: Inbox, badge: (o) => o.outbox_dead, alert: (o) => o.outbox_dead > 0 },
  { key: "takedowns", label: "Правообладатели", icon: ShieldBan, badge: (o) => o.takedown_hashes_total },
  {
    key: "scraper",
    label: "Скрапер и квоты DeepSeek",
    icon: Activity,
    badge: (o) => (o.llm_budget.blocked ? 1 : null),
    alert: (o) => o.llm_budget.blocked,
  },
];

function formatAuthLostMessage(raw: string): string {
  const cleaned = raw.trim();
  if (!cleaned || /^admin token\b/i.test(cleaned) || /^forbidden$/i.test(cleaned)) {
    return "Сессия истекла или токен администратора недействителен. Войдите снова.";
  }
  return cleaned;
}

export default function AdminPage() {
  const toast = useToast();
  const { onboardingOpen, closeOnboarding } = useProfile();
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [checkingToken, setCheckingToken] = useState<boolean>(() => Boolean(getAdminToken()));
  const [authError, setAuthError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<AdminTabKey>("moderation");
  const [refreshingOverview, setRefreshingOverview] = useState(false);
  const hasOverviewRef = useRef(false);
  const sessionEpochRef = useRef(0);
  const overviewAbortRef = useRef<AbortController | null>(null);

  hasOverviewRef.current = overview !== null;

  // На `/admin` не показываем студенческую шторку выбора группы поверх панели.
  useEffect(() => {
    if (onboardingOpen) {
      closeOnboarding(false);
    }
  }, [onboardingOpen, closeOnboarding]);

  // Запрещаем индексацию `/admin` поисковыми роботами и восстанавливаем исходный meta при уходе.
  useEffect(() => {
    const prevTitle = document.title;
    document.title = "Админ-панель — STUDENT DUMP";

    const existing = document.querySelector<HTMLMetaElement>('meta[name="robots"]');
    const prevContent = existing?.getAttribute("content") ?? null;
    let created = false;
    let meta = existing;
    if (!meta) {
      meta = document.createElement("meta");
      meta.setAttribute("name", "robots");
      document.head.appendChild(meta);
      created = true;
    }
    meta.setAttribute("content", "noindex, nofollow");

    return () => {
      document.title = prevTitle;
      if (created && meta) {
        meta.remove();
      } else if (meta) {
        if (prevContent !== null) {
          meta.setAttribute("content", prevContent);
        } else {
          meta.removeAttribute("content");
        }
      }
    };
  }, []);

  const handleAuthLost = useCallback((message: string) => {
    sessionEpochRef.current += 1;
    overviewAbortRef.current?.abort();
    overviewAbortRef.current = null;
    invalidateAdminCache();
    clearAdminToken();
    hasOverviewRef.current = false;
    setOverview(null);
    setActiveTab("moderation");
    setAuthError(formatAuthLostMessage(message));
  }, []);

  const loadOverview = useCallback(
    async () => {
      overviewAbortRef.current?.abort();
      const ctrl = new AbortController();
      overviewAbortRef.current = ctrl;
      const epoch = sessionEpochRef.current;

      setRefreshingOverview(true);
      try {
        const data = await fetchAdminOverview(undefined, ctrl.signal);
        if (sessionEpochRef.current !== epoch || !getAdminToken()) return;
        hasOverviewRef.current = true;
        setOverview(data);
        setAuthError(null);
      } catch (err) {
        if (isAbortError(err) || sessionEpochRef.current !== epoch) return;
        if (err instanceof AdminAuthError) {
          handleAuthLost("Сессия истекла или токен недействителен. Войдите снова.");
          return;
        }
        const msg = extractErrorMessage(err, "Не удалось загрузить сводку админки.");
        if (hasOverviewRef.current) {
          toast.error(msg);
        } else {
          setAuthError(msg);
          setOverview(null);
        }
      } finally {
        if (overviewAbortRef.current === ctrl) {
          overviewAbortRef.current = null;
          setRefreshingOverview(false);
        }
        setCheckingToken(false);
      }
    },
    [handleAuthLost, toast],
  );

  useEffect(() => {
    if (!getAdminToken()) {
      setCheckingToken(false);
      return;
    }
    void loadOverview();
    return () => {
      overviewAbortRef.current?.abort();
      overviewAbortRef.current = null;
    };
  }, [loadOverview]);

  const handleLogout = () => {
    sessionEpochRef.current += 1;
    overviewAbortRef.current?.abort();
    overviewAbortRef.current = null;
    invalidateAdminCache();
    clearAdminToken();
    hasOverviewRef.current = false;
    setOverview(null);
    setActiveTab("moderation");
    setAuthError(null);
  };

  const handleDataChanged = useCallback(() => {
    invalidateAdminCache();
    void loadOverview();
  }, [loadOverview]);

  if (checkingToken) {
    return (
      <div className="mx-auto max-w-[1320px] px-4 py-12 sm:px-8">
        <div className="tech-panel p-6 text-sm text-ink-muted">
          Проверка токена администратора...
        </div>
      </div>
    );
  }

  if (!overview) {
    return (
      <AdminLoginGate
        initialError={authError}
        onAuthenticated={(data) => {
          sessionEpochRef.current += 1;
          hasOverviewRef.current = true;
          setOverview(data);
          setAuthError(null);
        }}
      />
    );
  }

  const summaryTiles: { label: string; value: string | number; tone: string; alert?: boolean }[] = [
    { label: "Модерация", value: overview.pending_moderation, tone: "text-ink" },
    { label: "Жалобы", value: overview.open_reports, tone: "text-ink" },
    { label: "Outbox pending", value: overview.outbox_pending + overview.outbox_claimed, tone: "text-ink" },
    {
      label: "Outbox dead",
      value: overview.outbox_dead,
      tone: overview.outbox_dead > 0 ? "text-signal-red" : "text-signal-emerald",
    },
    { label: "Takedown hashes", value: overview.takedown_hashes_total, tone: "text-ink" },
    {
      label: "DeepSeek сегодня",
      value: `${overview.llm_budget.yuan.toFixed(3)}¥`,
      tone: "text-[#38BDF8]",
      alert: overview.llm_budget.blocked,
    },
  ];

  return (
    <div className="mx-auto max-w-[1380px] space-y-5 px-3 py-6 sm:px-8 sm:py-8">
      <header className="tech-panel border-[#0EA5E9]/30 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="tech-kicker text-[#38BDF8]">STUDENT DUMP // ADMIN CONSOLE</p>
            <h1 className="mt-1 text-lg font-bold text-ink sm:text-xl">
              Панель операционного управления
            </h1>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void loadOverview()}
              disabled={refreshingOverview}
              className="tech-btn-ghost px-3 py-1.5 text-xs"
            >
              <RefreshCw size={14} className={refreshingOverview ? "animate-spin" : ""} />
              Сводка
            </button>
            <button
              type="button"
              onClick={handleLogout}
              className="inline-flex items-center gap-1.5 rounded-[3px] border border-signal-red/40 bg-signal-red/10 px-3 py-1.5 text-xs font-semibold text-signal-red transition-colors hover:bg-signal-red/20"
            >
              <LogOut size={14} />
              Выйти
            </button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
          {summaryTiles.map((tile) => (
            <div key={tile.label} className="rounded-[2px] border border-line bg-[#060C16] px-3 py-2">
              <div className="font-mono text-[10px] uppercase text-ink-dim">{tile.label}</div>
              <div className={`mt-0.5 flex items-center gap-1 font-mono text-base font-bold ${tile.tone}`}>
                <span>{tile.value}</span>
                {tile.alert && <ShieldAlert size={14} className="text-signal-red" />}
              </div>
            </div>
          ))}
        </div>
      </header>

      <Tabs
        value={activeTab}
        onValueChange={(next) => setActiveTab(next as AdminTabKey)}
        className="space-y-4"
      >
        <div className="relative">
          <TabsList
            aria-label="Разделы админ-панели"
            className="no-scrollbar flex w-full min-w-0 flex-nowrap items-center justify-start gap-1.5 overflow-x-auto rounded-none border-0 border-b border-line bg-transparent p-0 pb-2 pr-8 md:pr-0"
          >
            {TABS.map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.key;
              const badgeVal = tab.badge(overview);
              const isAlert = tab.alert ? tab.alert(overview) : false;

              return (
                <TabsTrigger
                  key={tab.key}
                  value={tab.key}
                  className="shrink-0 rounded-[3px] border border-line bg-surface px-3 py-2 font-sans text-xs font-medium normal-case tracking-normal text-ink-muted hover:border-line-strong hover:text-ink data-[state=active]:border-mai data-[state=active]:bg-mai/15 data-[state=active]:text-cyan"
                >
                  <Icon size={14} />
                  <span>{tab.label}</span>
                  {badgeVal !== null && (
                    <span
                      className={`rounded-[2px] px-1.5 py-0.5 font-mono text-[10px] ${
                        isAlert
                          ? "bg-signal-red/20 text-signal-red"
                          : active
                            ? "bg-mai/25 text-cyan"
                            : "bg-surface-2 text-ink-muted"
                      }`}
                    >
                      {badgeVal}
                    </span>
                  )}
                </TabsTrigger>
              );
            })}
          </TabsList>
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-canvas to-transparent md:hidden"
          />
        </div>

        <TabsContent value="moderation" className="mt-0 min-w-0">
          <ModerationTab onAuthError={handleAuthLost} onDataChanged={handleDataChanged} />
        </TabsContent>
        <TabsContent value="reports" className="mt-0 min-w-0">
          <ReportsTab onAuthError={handleAuthLost} onDataChanged={handleDataChanged} />
        </TabsContent>
        <TabsContent value="outbox" className="mt-0 min-w-0">
          <OutboxDlqTab onAuthError={handleAuthLost} onDataChanged={handleDataChanged} />
        </TabsContent>
        <TabsContent value="takedowns" className="mt-0 min-w-0">
          <TakedownsTab onAuthError={handleAuthLost} onDataChanged={handleDataChanged} />
        </TabsContent>
        <TabsContent value="scraper" className="mt-0 min-w-0">
          <ScraperQuotasTab
            budget={overview.llm_budget}
            onAuthError={handleAuthLost}
            onRefreshOverview={handleDataChanged}
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}
