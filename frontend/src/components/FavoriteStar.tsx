import { Star } from "lucide-react";
import type { FavoriteEntityType } from "../api";
import { useProfile } from "../context/ProfileContext";

interface FavoriteStarProps {
  entityType: FavoriteEntityType;
  entityId: number;
  /** Что именно добавляем — только для подсказки `title`/`aria-label`. */
  label?: string;
  size?: number;
  /** `icon` — компактная кнопка в карточке, `chip` — подпись «В избранное». */
  variant?: "icon" | "chip";
  className?: string;
}

/**
 * Звезда «в избранное» (Фаза 7B). Работает от `ProfileContext`:
 * оптимистичное переключение, откат при ошибке (см. `toggleFavorite`).
 * Вызов обёрнут в `preventDefault`/`stopPropagation`, поэтому звезду можно
 * ставить даже внутри кликабельной карточки.
 */
export default function FavoriteStar({
  entityType,
  entityId,
  label,
  size = 15,
  variant = "icon",
  className = "",
}: FavoriteStarProps) {
  const { isFavorite, toggleFavorite } = useProfile();
  const active = isFavorite(entityType, entityId);
  const title = active ? "Убрать из избранного" : "Добавить в избранное";

  const handleClick = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    void toggleFavorite(entityType, entityId);
  };

  const base =
    "inline-flex shrink-0 items-center justify-center gap-1.5 rounded-[2px] border transition-colors";
  const tone = active
    ? "border-signal-amber/50 bg-signal-amber/10 text-signal-amber hover:border-signal-amber"
    : "border-line bg-transparent text-ink-dim hover:border-line-strong hover:text-ink";

  if (variant === "chip") {
    return (
      <button
        type="button"
        onClick={handleClick}
        aria-pressed={active}
        title={label ? `${title}: ${label}` : title}
        className={`${base} ${tone} min-h-[40px] px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] ${className}`}
      >
        <Star size={size - 2} fill={active ? "currentColor" : "none"} />
        {active ? "В избранном" : "В избранное"}
      </button>
    );
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      aria-pressed={active}
      title={label ? `${title}: ${label}` : title}
      aria-label={label ? `${title}: ${label}` : title}
      className={`${base} ${tone} h-10 w-10 sm:h-8 sm:w-8 ${className}`}
    >
      <Star size={size} fill={active ? "currentColor" : "none"} />
    </button>
  );
}
