import { Link } from "react-router-dom";
import { ChevronLeft, ChevronRight, FileText, Plus } from "lucide-react";
import type { MaterialCardItem, TeacherCard, TeacherMaterialItem } from "../../api";
import MaterialCard from "../MaterialCard";
import { MaterialListSkeleton } from "../Skeleton";

interface TeacherMaterialsSectionProps {
  card: TeacherCard;
  activeType: string;
  page: number;
  totalPages: number;
  materials: TeacherMaterialItem[];
  loading: boolean;
  error: string | null;
  onUpdateParams: (patch: Record<string, string | null>) => void;
  onRetry: () => void;
}

function asCardItem(item: TeacherMaterialItem): MaterialCardItem {
  return {
    id: item.id,
    title: item.title,
    type: item.type,
    discipline: item.discipline,
    course: item.course,
    created_at: item.created_at ?? undefined,
  };
}

export default function TeacherMaterialsSection({
  card,
  activeType,
  page,
  totalPages,
  materials,
  loading,
  error,
  onUpdateParams,
  onRetry,
}: TeacherMaterialsSectionProps) {
  const tabs = [{ type: "all", label: "Все", count: card.materials_total }, ...card.tabs];

  return (
    <section className="tech-panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="tech-kicker">МАТЕРИАЛЫ</p>
        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          всего: {card.materials_total}
        </span>
      </div>

      {tabs.length > 1 && (
        <div className="mt-3 flex flex-wrap gap-1" role="tablist" aria-label="Типы материалов">
          {tabs.map((tab) => (
            <button
              key={tab.type}
              type="button"
              role="tab"
              aria-selected={activeType === tab.type}
              onClick={() =>
                onUpdateParams({ type: tab.type === "all" ? null : tab.type, page: null })
              }
              className={`inline-flex items-center gap-1.5 border px-2.5 py-1.5 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors ${
                activeType === tab.type
                  ? "border-line-strong bg-surface-2 text-ink"
                  : "border-transparent text-ink-dim hover:text-ink"
              }`}
            >
              {tab.label}
              <span className="text-ink-dim">{tab.count}</span>
            </button>
          ))}
        </div>
      )}

      <div className="mt-3">
        {loading && materials.length === 0 && <MaterialListSkeleton count={3} />}

        {materials.length > 0 && (
          <div
            aria-busy={loading}
            className={`grid gap-2.5 transition-opacity duration-150 ${
              loading ? "pointer-events-none opacity-60" : "opacity-100"
            }`}
          >
            {materials.map((item) => (
              <MaterialCard key={item.id} item={asCardItem(item)} />
            ))}
          </div>
        )}

        {error && !loading && (
          <div
            role="alert"
            className="border border-signal-red/40 bg-signal-red/5 p-6 text-center"
          >
            <p className="text-sm font-semibold text-ink">Не удалось загрузить материалы</p>
            <p className="mt-1 text-xs text-ink-muted">{error}</p>
            <button
              type="button"
              onClick={onRetry}
              className="tech-btn-ghost mt-3 min-h-[40px] text-xs"
            >
              Повторить
            </button>
          </div>
        )}

        {!loading && !error && materials.length === 0 && (
          <div className="border border-dashed border-line px-4 py-6 text-center">
            <FileText size={18} className="mx-auto text-ink-dim" />
            <p className="mt-2 text-sm font-semibold text-ink">Материалов пока нет</p>
            <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-ink-muted">
              Загрузите конспект или методичку — материал появится в карточке и в ИИ-поиске.
            </p>
            <Link
              to={`/upload?teacher=${encodeURIComponent(card.full_name)}`}
              className="tech-btn-primary mt-3 text-xs"
            >
              <Plus size={13} />
              Загрузить материал для этого преподавателя
            </Link>
          </div>
        )}

        {totalPages > 1 && (
          <div className="mt-4 flex items-center justify-between gap-3 border-t border-line pt-3">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => onUpdateParams({ page: page - 1 > 1 ? String(page - 1) : null })}
              className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
            >
              <ChevronLeft size={14} />
              Назад
            </button>
            <span className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-muted">
              Стр. {page} из {totalPages}
            </span>
            <button
              type="button"
              disabled={page >= totalPages || loading}
              onClick={() => onUpdateParams({ page: String(page + 1) })}
              className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
            >
              Вперёд
              <ChevronRight size={14} />
            </button>
          </div>
        )}
      </div>
    </section>
  );
}
