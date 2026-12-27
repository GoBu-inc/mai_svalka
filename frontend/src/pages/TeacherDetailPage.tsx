import { useCallback, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, ChevronRight, Sparkles } from "lucide-react";
import {
  ApiError,
  getTeacherCard,
  getTeacherMaterials,
  isAbortError,
  type TeacherCard,
  type TeacherMaterialItem,
  type TeacherReview,
} from "../api";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { SkeletonLine } from "../components/Skeleton";
import { useToast } from "../components/ToastProvider";
import TeacherDossierSection from "../components/teachers/TeacherDossierSection";
import TeacherHero from "../components/teachers/TeacherHero";
import TeacherMaterialsSection from "../components/teachers/TeacherMaterialsSection";
import TeacherReviewsSection from "../components/teachers/TeacherReviewsSection";
import { usePageTitle } from "../lib/usePageTitle";

const PAGE_SIZE = 12;

export default function TeacherDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();

  const activeType = searchParams.get("type") ?? "all";
  const page = Math.max(1, Number(searchParams.get("page") ?? "1") || 1);

  const [card, setCard] = useState<TeacherCard | null>(null);
  const [loadingCard, setLoadingCard] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [materials, setMaterials] = useState<TeacherMaterialItem[]>([]);
  const [materialsTotal, setMaterialsTotal] = useState(0);
  const [loadingMaterials, setLoadingMaterials] = useState(false);
  const [materialsError, setMaterialsError] = useState<string | null>(null);

  usePageTitle(card?.full_name ?? "Преподаватель");

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setCard(null);
    setError(null);
    setMaterials([]);
    setMaterialsTotal(0);
    setMaterialsError(null);
    setLoadingCard(true);

    getTeacherCard(id, {}, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setCard(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        if (requestError instanceof ApiError && requestError.status === 404) {
          setError(null);
          return;
        }
        const message = toRussianErrorMessage(requestError, "teacher");
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingCard(false);
      });

    return () => controller.abort();
  }, [id, reloadKey, toast]);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setLoadingMaterials(true);
    setMaterialsError(null);

    getTeacherMaterials(
      id,
      {
        type: activeType === "all" ? undefined : activeType,
        page,
        page_size: PAGE_SIZE,
      },
      controller.signal,
    )
      .then((data) => {
        if (controller.signal.aborted) return;
        setMaterials(data.items);
        setMaterialsTotal(data.total);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setMaterialsError(toRussianErrorMessage(requestError, "material"));
        setMaterials([]);
        setMaterialsTotal(0);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingMaterials(false);
      });

    return () => controller.abort();
  }, [id, activeType, page, reloadKey]);

  const updateParams = useCallback(
    (patch: Record<string, string | null>) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [key, value] of Object.entries(patch)) {
            if (value === null || value === "") next.delete(key);
            else next.set(key, value);
          }
          return next;
        },
        { replace: false },
      );
    },
    [setSearchParams],
  );

  const handleReviewAdded = useCallback((review: TeacherReview) => {
    setCard((prev) =>
      prev
        ? {
            ...prev,
            reviews: [review, ...prev.reviews],
            reviews_count: prev.reviews_count + 1,
          }
        : prev,
    );
  }, []);

  if (loadingCard && !card) {
    return (
      <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
        <div className="tech-panel space-y-3 p-6">
          <SkeletonLine className="w-40" />
          <SkeletonLine className="w-2/3" />
          <SkeletonLine className="w-1/2" />
        </div>
      </div>
    );
  }

  if (!card) {
    return (
      <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
        <div className="tech-panel border-dashed p-10 text-center">
          <p className="text-sm font-semibold text-ink">
            {error ? "Не удалось загрузить карточку преподавателя" : "Преподаватель не найден"}
          </p>
          <p className="mx-auto mt-2 max-w-md text-xs leading-relaxed text-ink-muted">
            {error ?? "Проверьте ссылку или откройте каталог преподавателей."}
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            {error && (
              <button
                type="button"
                onClick={() => setReloadKey((k) => k + 1)}
                className="tech-btn-ghost min-h-[40px] text-xs"
              >
                Повторить
              </button>
            )}
            <Link to="/teachers" className="tech-btn-primary min-h-[40px] text-xs">
              В каталог преподавателей
              <ArrowRight size={13} />
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const totalPages = Math.max(1, Math.ceil(materialsTotal / PAGE_SIZE));
  const cardSubjects = Array.from(
    new Map(
      card.subjects
        .map((subject) => subject.trim())
        .filter(Boolean)
        .map((subject) => [subject.toLowerCase(), subject] as const),
    ).values(),
  );
  const quickQuestions = [
    `Как лучше подготовиться к сдаче? (${card.full_name})`,
    `На что обращает внимание на экзамене? (${card.full_name})`,
    `Какие особенности и советы по предмету? (${card.full_name})`,
  ];

  return (
    <div className="mx-auto max-w-[1320px] px-5 py-12 sm:px-8">
      <nav className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim">
        <Link to="/teachers" className="transition-colors hover:text-cyan">
          Преподаватели
        </Link>
        {card.institute_number && (
          <>
            <ChevronRight size={11} />
            <Link
              to={`/tree${card.institute_id ? `?institute_id=${card.institute_id}` : ""}`}
              className="transition-colors hover:text-cyan"
            >
              Институт №{card.institute_number}
            </Link>
          </>
        )}
        {card.department_code && (
          <>
            <ChevronRight size={11} />
            <span>Кафедра {card.department_code}</span>
          </>
        )}
        <ChevronRight size={11} />
        <span className="text-ink-muted">{card.full_name}</span>
      </nav>

      <TeacherHero card={card} subjects={cardSubjects} />

      <div className="mt-4 grid gap-4 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-8">
          <TeacherDossierSection card={card} />
          <TeacherMaterialsSection
            card={card}
            activeType={activeType}
            page={page}
            totalPages={totalPages}
            materials={materials}
            loading={loadingMaterials}
            error={materialsError}
            onUpdateParams={updateParams}
            onRetry={() => setReloadKey((k) => k + 1)}
          />
          <TeacherReviewsSection
            key={card.id}
            card={card}
            onReviewAdded={handleReviewAdded}
          />
        </div>

        <aside className="space-y-4 lg:col-span-4">
          <section className="tech-panel p-5">
            <p className="tech-kicker">Быстрая сводка</p>
            <div className="mt-3 space-y-2 text-xs">
              {[
                { label: "Институт", value: card.institute_number ? `№${card.institute_number}` : "—" },
                { label: "Кафедра", value: card.department_code ?? "—" },
                ...(card.tabs.length > 0
                  ? [{ label: "Типов материалов", value: String(card.tabs.length) }]
                  : []),
                ...(card.reviews_count > 0
                  ? [{ label: "Отзывов", value: String(card.reviews_count) }]
                  : []),
                ...(card.materials_total > 0
                  ? [{ label: "Материалов", value: String(card.materials_total) }]
                  : []),
                { label: "ИИ-досье", value: card.profile_updated_at ? "готово" : "нет" },
              ].map((row) => (
                <div key={row.label} className="flex items-baseline justify-between gap-2">
                  <span className="text-ink-muted">{row.label}</span>
                  <span className="font-mono text-[11px] text-ink">{row.value}</span>
                </div>
              ))}
            </div>
            <Link
              to={`/tree${card.institute_id ? `?institute_id=${card.institute_id}` : ""}`}
              className="mt-4 inline-flex items-center gap-1.5 text-xs font-medium text-cyan transition-colors hover:text-ink"
            >
              Открыть в дереве МАИ
              <ArrowRight size={13} />
            </Link>
          </section>

          <section className="tech-panel p-5 lg:sticky lg:top-[88px]">
            <p className="tech-kicker">Быстрые вопросы к ИИ</p>
            <div className="mt-3 space-y-2">
              {quickQuestions.map((question) => (
                <Link
                  key={question}
                  to={`/ai?teacher_id=${card.id}&q=${encodeURIComponent(question)}`}
                  className="flex items-start gap-2 border border-line bg-surface-2 px-3 py-2 text-xs leading-relaxed text-ink-muted transition-colors hover:border-ai/50 hover:text-ink"
                >
                  <Sparkles size={12} className="mt-0.5 shrink-0 text-ai" />
                  {question}
                </Link>
              ))}
            </div>
          </section>
        </aside>
      </div>

      <Link
        to="/teachers"
        className="mt-6 inline-flex items-center gap-1.5 text-xs font-medium text-ink-muted transition-colors hover:text-cyan"
      >
        <ArrowLeft size={13} />
        Назад в каталог преподавателей
      </Link>
    </div>
  );
}
