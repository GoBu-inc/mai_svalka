import { GraduationCap, X } from "lucide-react";
import { useProfile } from "../context/ProfileContext";

/**
 * Неблокирующий баннер выбора группы вместо агрессивного автооткрытия модалки (`UX-001`).
 */
export default function OnboardingBanner() {
  const { onboardingBannerVisible, openOnboarding, dismissOnboardingBanner } = useProfile();

  if (!onboardingBannerVisible) return null;

  return (
    <section
      aria-label="Настройка учебной группы"
      className="border-b border-mai/30 bg-[#081526]"
    >
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-2.5 px-3 py-2 sm:px-6 lg:px-4 xl:px-6 2xl:px-8">
        <div className="flex min-w-0 items-center gap-2 text-xs text-ink-muted">
          <GraduationCap size={15} className="shrink-0 text-cyan" />
          <p className="min-w-0 leading-snug">
            Укажите свою группу или институт — подберём нужные предметы и материалы без лишнего поиска.
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <button
            type="button"
            onClick={openOnboarding}
            className="inline-flex min-h-[36px] items-center justify-center rounded-[2px] border border-mai/60 bg-mai/15 px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan transition-colors hover:border-cyan hover:text-ink"
          >
            Выбрать группу
          </button>
          <button
            type="button"
            onClick={dismissOnboardingBanner}
            aria-label="Скрыть подсказку выбора группы"
            className="inline-flex min-h-[36px] items-center justify-center gap-1 rounded-[2px] border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim transition-colors hover:border-line-strong hover:text-ink"
          >
            <X size={12} />
            <span>Скрыть</span>
          </button>
        </div>
      </div>
    </section>
  );
}
