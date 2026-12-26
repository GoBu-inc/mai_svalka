import { useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  Bug,
  GraduationCap,
  LayoutDashboard,
  Menu,
  Plus,
  Scale,
  Star,
} from "lucide-react";
import HeaderSearch from "./HeaderSearch";
import ProfileChip from "./ProfileChip";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useProfile } from "@/context/ProfileContext";
import { isTelegramMiniApp } from "@/lib/telegramWebApp";

export const NAV_ITEMS = [
  { to: "/", label: "Главная", end: true },
  { to: "/tree", label: "Дерево МАИ", end: false },
  { to: "/teachers", label: "Преподаватели", end: false },
  { to: "/library", label: "Библиотека", end: false },
  { to: "/ai", label: "ИИ-поиск", end: false },
  { to: "/forum", label: "Форум", end: false },
] as const;

/** Фирменный бейдж SD с дельта-крылом в светлом авиационном голубом акценте. */
function BrandMark() {
  return (
    <span className="relative grid h-9 w-9 shrink-0 -rotate-3 place-items-center overflow-hidden rounded-[3px] border border-mai/70 bg-[#071324] shadow-[0_0_20px_rgba(14,165,233,0.34)] transition-transform duration-150 group-hover:rotate-0">
      <svg
        viewBox="0 0 36 36"
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 h-full w-full"
      >
        <path d="M18 3 L31 13 H22.5 L18 9.5 L13.5 13 H5 Z" fill="#38BDF8" fillOpacity="0.28" />
        <path d="M5 13 H31" stroke="#38BDF8" strokeWidth="0.9" strokeOpacity="0.55" />
      </svg>
      <span className="relative mt-2.5 font-mono text-[11px] font-bold leading-none tracking-[0.04em] text-ink">
        SD
      </span>
    </span>
  );
}

function DesktopNavItem({ to, label, end }: { to: string; label: string; end: boolean }) {
  const { pathname } = useLocation();
  const isActive = end ? pathname === to : pathname === to || pathname.startsWith(`${to}/`);

  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive: active }) =>
        `relative shrink-0 whitespace-nowrap rounded-[2px] px-2 py-2 text-[12px] font-medium transition-colors xl:px-2.5 xl:text-[13px] ${
          active ? "text-cyan" : "text-ink-muted hover:text-ink"
        }`
      }
    >
      {label}
      <span
        className={`absolute inset-x-2 -bottom-[1px] h-[2px] rounded-full transition-opacity ${
          isActive ? "bg-mai opacity-100 shadow-[0_0_12px_#38BDF8]" : "opacity-0"
        }`}
      />
    </NavLink>
  );
}

interface AppHeaderProps {
  onOpenLegal: () => void;
  onOpenBug: () => void;
}

export default function AppHeader({ onOpenLegal, onOpenBug }: AppHeaderProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const { profileLabel, hasProfile, openOnboarding, favoritesCount } = useProfile();
  const inTma = isTelegramMiniApp();

  return (
    <header className="sticky top-0 z-30 border-b border-line bg-canvas/85 backdrop-blur-md">
      <nav
        aria-label="Основная навигация"
        className={`mx-auto flex max-w-[1440px] items-center justify-between gap-2 px-3 sm:px-6 lg:gap-2 lg:px-4 xl:gap-3 xl:px-6 2xl:px-8 ${
          inTma ? "h-14" : "h-14 lg:h-[70px]"
        }`}
      >
        <Link to="/" className="group flex min-w-0 shrink-0 items-center gap-2.5">
          <BrandMark />
          <span className="truncate font-mono text-[11px] font-semibold tracking-[0.14em] text-ink sm:text-[12px] lg:hidden xl:inline">
            STUDENT <span className="text-cyan">DUMP</span>
          </span>
        </Link>

        {/* Десктопная навигация (lg+): чистый горизонтальный ряд без переноса */}
        <div className="hidden min-w-0 flex-1 items-center justify-center gap-0.5 lg:flex xl:gap-1">
          {NAV_ITEMS.map((item) => (
            <DesktopNavItem key={item.to} to={item.to} label={item.label} end={item.end} />
          ))}
        </div>

        {/* Правый блок: поиск + профиль (lg+) + Загрузить + мобильное меню (< lg) */}
        <div className="flex shrink-0 items-center gap-1.5 sm:gap-2 lg:gap-1.5 xl:gap-2">
          <HeaderSearch />

          <div className="hidden lg:flex">
            <ProfileChip />
          </div>

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                asChild
                size="sm"
                className="min-h-[40px] px-2.5 sm:px-3.5 lg:px-2.5 xl:px-3.5"
              >
                <Link to="/upload" aria-label="Загрузить материал">
                  <Plus size={16} />
                  <span className="hidden sm:inline">Загрузить</span>
                </Link>
              </Button>
            </TooltipTrigger>
            <TooltipContent>Загрузить конспект, методичку или фото</TooltipContent>
          </Tooltip>

          {/* Мобильная выездная шторка навигации и профиля (shadcn/ui Sheet) */}
          <div className="lg:hidden">
            <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
              <SheetTrigger asChild>
                <Button
                  type="button"
                  variant="outline"
                  size="icon"
                  aria-label="Открыть меню навигации"
                  className="border-line bg-surface text-ink hover:border-mai/60 hover:text-cyan"
                >
                  <Menu size={18} />
                </Button>
              </SheetTrigger>
              <SheetContent side="right" className="overflow-y-auto">
                <SheetHeader>
                  <div className="flex items-center gap-2.5">
                    <BrandMark />
                    <div>
                      <SheetTitle className="font-mono text-xs uppercase tracking-[0.14em]">
                        STUDENT <span className="text-cyan">DUMP</span>
                      </SheetTitle>
                      <SheetDescription className="text-[11px]">
                        Навигация и профиль студента
                      </SheetDescription>
                    </div>
                  </div>
                </SheetHeader>

                <div className="flex flex-col gap-1 border-y border-line py-3">
                  <p className="px-2 pb-1 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                    Разделы
                  </p>
                  {NAV_ITEMS.map((item) => (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      end={item.end}
                      onClick={() => setMenuOpen(false)}
                      className={({ isActive }) =>
                        `flex min-h-[44px] items-center justify-between rounded-[3px] border px-3 text-sm font-medium transition-colors ${
                          isActive
                            ? "border-mai/60 bg-mai/15 text-cyan"
                            : "border-transparent text-ink-muted hover:border-line hover:bg-surface-2 hover:text-ink"
                        }`
                      }
                    >
                      <span>{item.label}</span>
                    </NavLink>
                  ))}
                </div>

                <div className="space-y-2">
                  <p className="px-2 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
                    Профиль студента
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      setMenuOpen(false);
                      openOnboarding();
                    }}
                    className={`flex min-h-[44px] w-full items-center justify-between gap-2 rounded-[3px] border px-3 py-2 text-left text-xs transition-colors ${
                      hasProfile
                        ? "border-mai/50 bg-mai/10 text-cyan"
                        : "border-line bg-surface-2 text-ink-muted hover:border-line-strong hover:text-ink"
                    }`}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <GraduationCap size={15} className="shrink-0" />
                      <span className="truncate font-mono uppercase tracking-[0.06em]">
                        {profileLabel}
                      </span>
                    </span>
                    <Badge variant={hasProfile ? "default" : "outline"}>
                      {hasProfile ? "Сменить" : "Выбрать"}
                    </Badge>
                  </button>

                  <Link
                    to="/profile"
                    onClick={() => setMenuOpen(false)}
                    className="flex min-h-[44px] w-full items-center justify-between gap-2 rounded-[3px] border border-line bg-surface-2 px-3 py-2 text-xs text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                  >
                    <span className="flex items-center gap-2 font-mono uppercase tracking-[0.06em]">
                      <LayoutDashboard size={15} className="shrink-0 text-cyan" />
                      Кабинет и избранное
                    </span>
                    <span
                      className={`inline-flex items-center gap-1 font-mono text-[11px] ${
                        favoritesCount > 0 ? "text-signal-amber" : "text-ink-dim"
                      }`}
                    >
                      <Star size={12} fill={favoritesCount > 0 ? "currentColor" : "none"} />
                      {favoritesCount}
                    </span>
                  </Link>
                </div>

                <SheetFooter>
                  <Button asChild className="w-full">
                    <Link to="/upload" onClick={() => setMenuOpen(false)}>
                      <Plus size={15} />
                      Загрузить материал
                    </Link>
                  </Button>
                  <div className="grid grid-cols-2 gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setMenuOpen(false);
                        onOpenLegal();
                      }}
                      className="text-[11px]"
                    >
                      <Scale size={13} />
                      Правила
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setMenuOpen(false);
                        onOpenBug();
                      }}
                      className="text-[11px]"
                    >
                      <Bug size={13} />
                      Баг-репорт
                    </Button>
                  </div>
                </SheetFooter>
              </SheetContent>
            </Sheet>
          </div>
        </div>
      </nav>
    </header>
  );
}
