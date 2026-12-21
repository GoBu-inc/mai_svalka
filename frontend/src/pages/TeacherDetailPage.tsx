import { useCallback, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  FileText,
  MessageSquare,
  Plus,
  Send,
  Sparkles,
  Target,
  Wand2,
} from "lucide-react";
import {
  ApiError,
  createTeacherReview,
  getTeacherCard,
  getTeacherMaterials,
  isAbortError,
  type MaterialCardItem,
  type TeacherCard,
  type TeacherMaterialItem,
} from "../api";
import MaterialCard from "../components/MaterialCard";
import FavoriteStar from "../components/FavoriteStar";
import ShareButton from "../components/ShareButton";
import { MaterialListSkeleton, SkeletonLine } from "../components/Skeleton";
import {
  formatDate,
  initials,
  reviewSourceMeta,
  strictnessMeta,
  textParagraphs,
} from "../lib/labels";
import { usePageTitle } from "../lib/usePageTitle";
import { useToast } from "../components/ToastProvider";

const PAGE_SIZE = 12;
const REVIEWS_STEP = 5;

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

  const [reviewsLimit, setReviewsLimit] = useState(REVIEWS_STEP);

  // Пакет G: форма нового отзыва — тот же контракт, что у Telegram-бота (F2).
  const [reviewRating, setReviewRating] = useState(5);
  const [reviewText, setReviewText] = useState("");
  const [reviewSubmitting, setReviewSubmitting] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  usePageTitle(card?.full_name ?? "Преподаватель");

  // Досье преподавателя: при смене id немедленно сбрасываем предыдущее состояние (W4-01 P1-31).
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setCard(null);
    setError(null);
    setMaterials([]);
    setMaterialsTotal(0);
    setMaterialsError(null);
    setReviewsLimit(REVIEWS_STEP);
    setLoadingCard(true);

    getTeacherCard(id, {}, controller.signal)
      .then(setCard)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить карточку";
        setError(message);
        toast.error(message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingCard(false);
      });

    return () => controller.abort();
  }, [id, reloadKey, toast]);

  // Материалы выбранной вкладки.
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
        setMaterials(data.items);
        setMaterialsTotal(data.total);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const message =
          requestError instanceof Error ? requestError.message : "Не удалось загрузить материалы";
        setMaterialsError(message);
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
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const asCardItem = (item: TeacherMaterialItem): MaterialCardItem => ({
    id: item.id,
    title: item.title,
    type: item.type,
    discipline: item.discipline,
    course: item.course,
    created_at: item.created_at ?? undefined,
  });

  const tabs = card
    ? [
        { type: "all", label: "Все", count: card.materials_total },
        ...card.tabs,
      ]
    : [];
  const totalPages = Math.max(1, Math.ceil(materialsTotal / PAGE_SIZE));
  const strictness = strictnessMeta(card?.strictness_score ?? null);
  const visibleReviews = card ? card.reviews.slice(0, reviewsLimit) : [];
  // L-3: дисциплины дедуплицируются без учёта регистра («Физика» ≡ «физика»).
  const cardSubjects = card
    ? Array.from(
        new Map(
          card.subjects
            .map((subject) => subject.trim())
            .filter(Boolean)
            .map((subject) => [subject.toLowerCase(), subject] as const),
        ).values(),
      )
    : [];
  // L-4: дата отзыва вида `01.01.2017` → только год.
  const reviewYear = (value?: string | null): string => {
    if (!value) return "—";
    const dotted = /^(\d{2})\.(\d{2})\.(\d{4})/.exec(value.trim());
    if (dotted) return dotted[3];
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "—" : String(parsed.getFullYear());
  };
  const quickQuestions = card
    ? [
        `Как лучше подготовиться к сдаче? (${card.full_name})`,
        `На что обращает внимание на экзамене? (${card.full_name})`,
        `Какие особенности и советы по предмету? (${card.full_name})`,
      ]
    : [];

  const handleReviewSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!card) return;
    const text = reviewText.trim();
    if (text.length < 5) {
      setReviewError("Отзыв слишком короткий — опишите опыт подробнее (минимум 5 символов).");
      return;
    }
    setReviewError(null);
    setReviewSubmitting(true);
    try {
      const review = await createTeacherReview(card.id, { rating: reviewRating, text });
      // Сразу обновляем список: новый отзыв вверху, счётчик +1.
      setCard((prev) =>
        prev
          ? {
              ...prev,
              reviews: [review, ...prev.reviews],
              reviews_count: prev.reviews_count + 1,
            }
          : prev,
      );
      setReviewText("");
      setReviewRating(5);
      toast.success("Отзыв опубликован");
    } catch (requestError) {
      if (requestError instanceof ApiError) {
        if (requestError.status === 409) {
          setReviewError("Вы уже оставляли отзыв этому преподавателю");
        } else if (requestError.status === 429) {
          setReviewError("Слишком много запросов, попробуйте позже");
        } else if (requestError.status === 422) {
          setReviewError(
            requestError.message ||
              "Отзыв не прошёл проверку: уберите оскорбления и личные данные и попробуйте снова.",
          );
        } else {
          setReviewError(requestError.message || "Не удалось отправить отзыв");
        }
      } else {
        setReviewError("Не удалось отправить отзыв — проверьте соединение и попробуйте позже.");
      }
    } finally {
      setReviewSubmitting(false);
    }
  };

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

      <section className="tech-panel mt-4 p-5 sm:p-6">
        <div className="flex flex-wrap items-start gap-4">
          <span className="grid h-16 w-16 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] font-mono text-lg font-semibold text-cyan">
            {initials(card.full_name)}
          </span>

          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl">
              {card.full_name}
            </h1>
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {card.academic_degree && (
                <span className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted">
                  <span className="min-w-0 truncate">{card.academic_degree}</span>
                </span>
              )}
              {card.department_code && (
                <span className="tech-badge border-line text-ink-dim">
                  Каф. {card.department_code}
                </span>
              )}
              {card.institute_number && (
                <span className="tech-badge border-line text-ink-dim">
                  Институт №{card.institute_number}
                </span>
              )}
            </div>

            {card.aliases.length > 0 && (
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                {card.aliases.map((alias) => (
                  <span key={alias} className="tech-badge min-w-0 max-w-full border-ai/40 bg-ai/10 text-ai">
                    <Sparkles size={10} className="shrink-0" />
                    <span className="min-w-0 truncate normal-case">{alias}</span>
                  </span>
                ))}
              </div>
            )}

            {(card.department_name || card.subjects.length > 0) && (
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                {card.department_name && (
                  <span
                    className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted"
                    title={card.department_name}
                  >
                    <BookOpen size={10} className="shrink-0" />
                    <span className="min-w-0 truncate normal-case">
                      {card.department_name}
                    </span>
                  </span>
                )}
                {cardSubjects.map((subject) => (
                  <span
                    key={subject}
                    className="tech-badge min-w-0 max-w-full border-cyan/30 bg-cyan/5 text-cyan"
                    title={`Предмет: ${subject}`}
                  >
                    <span className="min-w-0 truncate normal-case">{subject}</span>
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <FavoriteStar
              entityType="teacher"
              entityId={card.id}
              label={card.full_name}
              variant="chip"
            />
            <ShareButton />
            <Link to={`/ai?teacher_id=${card.id}`} className="tech-btn-primary text-xs sm:text-sm">
              <Sparkles size={15} />
              Спросить ИИ о преподавателе
            </Link>

            {card.official_url && (
              <a
                href={card.official_url}
                target="_blank"
                rel="noopener noreferrer"
                className="tech-btn-ghost text-xs sm:text-sm"
              >
                Профиль на mai.ru
                <ExternalLink size={13} />
              </a>
            )}
          </div>
        </div>
      </section>

      <div className="mt-4 grid gap-4 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-8">
          {/* ИИ-ДОСЬЕ: скрываем пустой блок, если досье ещё не сформировано (W4-03 P3-08). */}
          {(card.profile_updated_at ||
            strictness ||
            card.teaching_style ||
            card.requirements_summary ||
            card.exam_tips) && (
          <section className="tech-panel border-t-2 border-t-ai p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              {/* P3-2: внутренние имена провайдеров (DEEPSEEK/GIGACHAT) в UI не светим. */}
              <p className="tech-kicker">AI DOSSIER</p>
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                {card.profile_updated_at
                  ? `обновлено ${formatDate(card.profile_updated_at)}`
                  : "досье в процессе"}
              </span>
            </div>

            {(strictness || card.teaching_style) && (
              <div className="mt-3 flex flex-wrap items-center gap-3">
                {card.teaching_style && (
                  <span className="tech-badge border-ai/40 bg-ai/10 text-ai">
                    <span className="normal-case">стиль: {card.teaching_style}</span>
                  </span>
                )}
                {strictness && (
                  <span className="flex items-center gap-2">
                    <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                      Строгость
                    </span>
                    <span className="h-1.5 w-24 overflow-hidden rounded-full bg-surface-2">
                      <span
                        className={`block h-full ${strictness.bar}`}
                        style={{ width: `${strictness.percent}%` }}
                      />
                    </span>
                    <span className={`font-mono text-[11px] ${strictness.text}`}>
                      {strictness.label}
                    </span>
                  </span>
                )}
              </div>
            )}

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              {card.requirements_summary && (
                <div className="border border-line bg-surface-2 p-3.5">
                  <p className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan">
                    <Target size={12} className="shrink-0" />
                    Требования и стиль
                  </p>
                  <div className="mt-2 space-y-2 text-xs leading-relaxed text-ink-muted">
                    {textParagraphs(card.requirements_summary).map((paragraph, index) => (
                      <p key={index}>{paragraph}</p>
                    ))}
                  </div>
                </div>
              )}

              {card.exam_tips && (
                <div className="border border-line bg-surface-2 p-3.5">
                  <p className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-cyan">
                    <Wand2 size={12} className="shrink-0" />
                    Советы к зачёту и экзамену
                  </p>
                  <div className="mt-2 space-y-2 text-xs leading-relaxed text-ink-muted">
                    {textParagraphs(card.exam_tips).map((paragraph, index) => (
                      <p key={index}>{paragraph}</p>
                    ))}
                  </div>
                </div>
              )}
            </div>

          </section>
          )}

          {/* Материалы преподавателя: вкладки + пагинация */}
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
                      updateParams({ type: tab.type === "all" ? null : tab.type, page: null })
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
              {loadingMaterials && materials.length === 0 && <MaterialListSkeleton count={3} />}

              {materials.length > 0 && (
                <div
                  aria-busy={loadingMaterials}
                  className={`grid gap-2.5 transition-opacity duration-150 ${
                    loadingMaterials ? "pointer-events-none opacity-60" : "opacity-100"
                  }`}
                >
                  {materials.map((item) => (
                    <MaterialCard key={item.id} item={asCardItem(item)} />
                  ))}
                </div>
              )}

              {materialsError && !loadingMaterials && (
                <div
                  role="alert"
                  className="border border-signal-red/40 bg-signal-red/5 p-6 text-center"
                >
                  <p className="text-sm font-semibold text-ink">Не удалось загрузить материалы</p>
                  <p className="mt-1 text-xs text-ink-muted">{materialsError}</p>
                  <button
                    type="button"
                    onClick={() => setReloadKey((k) => k + 1)}
                    className="tech-btn-ghost mt-3 min-h-[40px] text-xs"
                  >
                    Повторить
                  </button>
                </div>
              )}

              {!loadingMaterials && !materialsError && materials.length === 0 && (
                <div className="border border-dashed border-line px-4 py-6 text-center">
                  <FileText size={18} className="mx-auto text-ink-dim" />
                  <p className="mt-2 text-sm font-semibold text-ink">Материалов пока нет</p>
                  <p className="mx-auto mt-1 max-w-sm text-xs leading-relaxed text-ink-muted">
                    Загрузите конспект или методичку — материал появится в карточке и в
                    ИИ-поиске.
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
                    disabled={page <= 1 || loadingMaterials}
                    onClick={() =>
                      updateParams({ page: page - 1 > 1 ? String(page - 1) : null })
                    }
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
                    disabled={page >= totalPages || loadingMaterials}
                    onClick={() => updateParams({ page: String(page + 1) })}
                    className="tech-btn-ghost text-xs disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Вперёд
                    <ChevronRight size={14} />
                  </button>
                </div>
              )}
            </div>
          </section>

          {/* Отзывы студентов */}
          <section className="tech-panel p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="tech-kicker">ОТЗЫВЫ СТУДЕНТОВ</p>
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                всего: {card.reviews_count}
              </span>
            </div>

            {/* Пакет G: форма отзыва на сайте (POST /teachers/{id}/reviews, как в боте F2). */}
            <form
              onSubmit={handleReviewSubmit}
              className="mt-4 border border-line bg-surface-2 p-4"
              aria-label="Оставить отзыв о преподавателе"
            >
              <p className="flex items-center gap-1.5 text-sm font-semibold text-ink">
                <Send size={13} className="text-cyan" />
                Оставить отзыв
              </p>
              <div className="mt-3 flex flex-wrap items-center gap-1.5">
                <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                  Оценка
                </span>
                {[1, 2, 3, 4, 5].map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => setReviewRating(value)}
                    aria-pressed={reviewRating === value}
                    aria-label={`Оценка ${value} из 5`}
                    className={`grid h-10 w-10 place-items-center border font-mono text-xs transition-colors ${
                      value <= reviewRating
                        ? "border-signal-amber/60 bg-signal-amber/10 text-signal-amber"
                        : "border-line text-ink-dim hover:border-line-strong hover:text-ink"
                    }`}
                  >
                    {value}
                  </button>
                ))}
                <span className="font-mono text-[11px] text-ink-muted">{reviewRating}/5</span>
              </div>
              <textarea
                value={reviewText}
                onChange={(event) => setReviewText(event.target.value)}
                maxLength={2000}
                className="tech-input mt-3 min-h-[96px] resize-y"
                placeholder="Как проходят пары, что спрашивают на экзамене… Без оскорблений и личных данных."
                aria-label="Текст отзыва"
              />
              {reviewError && (
                <p role="alert" className="mt-2 text-xs leading-relaxed text-signal-red">
                  {reviewError}
                </p>
              )}
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                  {reviewText.trim().length}/2000 · публикуется сразу
                </span>
                <button
                  type="submit"
                  disabled={reviewSubmitting || reviewText.trim().length < 5}
                  className="tech-btn-primary text-xs disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Send size={13} />
                  {reviewSubmitting ? "Отправляем…" : "Отправить"}
                </button>
              </div>
            </form>

            {card.reviews.length === 0 && (
              <p className="mt-3 text-xs leading-relaxed text-ink-muted">
                Пока нет отзывов — досье обновится автоматически, когда они появятся.
              </p>
            )}

            {visibleReviews.length > 0 && (
              <ul className="mt-3 space-y-2.5">
                {visibleReviews.map((review) => {
                  const source = reviewSourceMeta(review.source_url);
                  return (
                    <li key={review.id} className="border border-line bg-surface-2 p-3.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`tech-badge ${source.badge}`}>{source.label}</span>
                        <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                          {reviewYear(review.review_date ?? review.created_at)}
                        </span>
                        {review.rating !== null && (
                          <span className="tech-badge border-line text-ink-dim">
                            ★ {Number(review.rating).toFixed(1)}
                          </span>
                        )}
                        {/^https?:\/\//i.test(review.source_url) && (
                          <a
                            href={review.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="ml-auto inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim transition-colors hover:text-cyan"
                          >
                            открыть
                            <ExternalLink size={10} />
                          </a>
                        )}
                      </div>
                      <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-ink-muted">
                        {review.raw_text}
                      </p>
                    </li>
                  );
                })}
              </ul>
            )}

            {card.reviews.length > reviewsLimit && (
              <button
                type="button"
                onClick={() => setReviewsLimit((value) => value + REVIEWS_STEP)}
                className="tech-btn-ghost mt-3 text-xs"
              >
                <MessageSquare size={13} />
                Показать ещё
              </button>
            )}
          </section>
        </div>

        {/* Правый сайдбар */}
        <aside className="space-y-4 lg:col-span-4">
          <section className="tech-panel p-5">
            <p className="tech-kicker">Быстрая сводка</p>
            <div className="mt-3 space-y-2 text-xs">
              {[
                { label: "Институт", value: card.institute_number ? `№${card.institute_number}` : "—" },
                { label: "Кафедра", value: card.department_code ?? "—" },
                // Пустые строки не показываем — карточка не должна выглядеть сломанной.
                ...(card.tabs.length > 0
                  ? [{ label: "Типов материалов", value: String(card.tabs.length) }]
                  : []),
                ...(card.reviews_count > 0
                  ? [{ label: "Отзывов", value: String(card.reviews_count) }]
                  : []),
                ...(card.materials_total > 0
                  ? [{ label: "Материалов", value: String(card.materials_total) }]
                  : []),
                {
                  label: "ИИ-досье",
                  value: card.profile_updated_at ? "готово" : "нет",
                },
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
