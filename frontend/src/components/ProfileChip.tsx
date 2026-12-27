import { Link } from "react-router-dom";
import { GraduationCap, LayoutDashboard, Star } from "lucide-react";
import { useProfile } from "../context/ProfileContext";

/**
 * Чип профиля в шапке: «М8О-202БВ-25 · 2 курс», «И8 · 2 курс» или «Выбрать группу».
 * На `lg+` оставляем достаточную ширину, чтобы «Выбрать группу» не обрезалось.
 */
export default function ProfileChip() {
  const { profileLabel, hasProfile, openOnboarding, favoritesCount } = useProfile();

  return (
    <div className="flex min-w-0 items-center gap-1.5">
      <button
        type="button"
        onClick={openOnboarding}
        title={
          hasProfile
            ? `${profileLabel} · изменить группу или институт`
            : "Выбрать группу или институт"
        }
        className={`inline-flex min-h-[36px] min-w-0 max-w-[8rem] items-center gap-1.5 border px-2 py-1.5 font-mono text-[10px] uppercase tracking-[0.06em] transition-colors sm:max-w-[13rem] sm:text-[11px] lg:max-w-[12rem] lg:px-2 xl:max-w-[13rem] min-[1400px]:max-w-[14.5rem] ${
          hasProfile
            ? "border-cyan/40 bg-cyan/5 text-cyan hover:border-cyan/70"
            : "border-line text-ink-dim hover:border-line-strong hover:text-ink"
        }`}
      >
        <GraduationCap size={14} className="shrink-0" />
        <span className="min-w-0 truncate sm:hidden">{hasProfile ? profileLabel : "Группа"}</span>
        <span className="hidden min-w-0 truncate sm:inline">{profileLabel}</span>
      </button>

      <Link
        to="/profile"
        title="Моя учёба и избранное"
        className="inline-flex min-h-[36px] shrink-0 items-center gap-1.5 border border-line px-2 py-1.5 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink sm:text-[11px] lg:px-1.5 xl:px-2"
      >
        <LayoutDashboard size={14} className="shrink-0" />
        {/* Показываем подпись «Кабинет» только там, где хватает ширины без наезда на навигацию. */}
        <span className="hidden sm:inline lg:hidden min-[1400px]:inline">Кабинет</span>
        <span
          className={`inline-flex items-center gap-0.5 ${favoritesCount > 0 ? "text-signal-amber" : "text-ink-dim"}`}
        >
          <Star size={11} fill={favoritesCount > 0 ? "currentColor" : "none"} />
          {favoritesCount}
        </span>
      </Link>
    </div>
  );
}
