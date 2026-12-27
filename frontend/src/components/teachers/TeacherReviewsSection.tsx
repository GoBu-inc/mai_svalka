import { useEffect, useRef, useState, type FormEvent } from "react";
import { ExternalLink, MessageSquare, Send } from "lucide-react";
import {
  ApiError,
  createTeacherReview,
  isAbortError,
  type TeacherCard,
  type TeacherReview,
} from "../../api";
import { toRussianErrorMessage } from "../../lib/errorMessages";
import { parseReviewRating, reviewSourceMeta } from "../../lib/labels";
import { isSafeHttpUrl } from "../../lib/urlSafety";
import { useToast } from "../ToastProvider";

const REVIEWS_STEP = 5;

function reviewYear(value?: string | null): string {
  if (!value) return "—";
  const dotted = /^(\d{2})\.(\d{2})\.(\d{4})/.exec(value.trim());
  if (dotted) return dotted[3];
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? "—" : String(parsed.getFullYear());
}

interface TeacherReviewsSectionProps {
  card: TeacherCard;
  onReviewAdded: (review: TeacherReview) => void;
}

export default function TeacherReviewsSection({
  card,
  onReviewAdded,
}: TeacherReviewsSectionProps) {
  const toast = useToast();
  const [reviewsLimit, setReviewsLimit] = useState(REVIEWS_STEP);
  const [reviewRating, setReviewRating] = useState(5);
  const [reviewText, setReviewText] = useState("");
  const [reviewSubmitting, setReviewSubmitting] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const submitAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      submitAbortRef.current?.abort();
    };
  }, []);

  const visibleReviews = card.reviews.slice(0, reviewsLimit);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const text = reviewText.trim();
    if (text.length < 5) {
      setReviewError("Отзыв слишком короткий — опишите опыт подробнее (минимум 5 символов).");
      return;
    }
    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;

    setReviewError(null);
    setReviewSubmitting(true);
    try {
      const review = await createTeacherReview(
        card.id,
        { rating: reviewRating, text },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      onReviewAdded(review);
      setReviewText("");
      setReviewRating(5);
      toast.success("Отзыв опубликован");
    } catch (requestError) {
      if (isAbortError(requestError)) return;
      if (requestError instanceof ApiError) {
        if (requestError.status === 409) {
          setReviewError("Вы уже оставляли отзыв этому преподавателю");
        } else if (requestError.status === 422) {
          setReviewError(
            requestError.message ||
              "Отзыв не прошёл проверку: уберите оскорбления и личные данные и попробуйте снова.",
          );
        } else {
          setReviewError(toRussianErrorMessage(requestError, "teacher"));
        }
      } else {
        setReviewError(toRussianErrorMessage(requestError, "teacher"));
      }
    } finally {
      if (submitAbortRef.current === controller) {
        submitAbortRef.current = null;
        setReviewSubmitting(false);
      }
    }
  };

  return (
    <section className="tech-panel p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="tech-kicker">ОТЗЫВЫ СТУДЕНТОВ</p>
        <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          всего: {card.reviews_count}
        </span>
      </div>

      <form
        onSubmit={handleSubmit}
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
            const ratingValue = parseReviewRating(review.rating);
            return (
              <li key={review.id} className="border border-line bg-surface-2 p-3.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`tech-badge ${source.badge}`}>{source.label}</span>
                  <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                    {reviewYear(review.review_date ?? review.created_at)}
                  </span>
                  {ratingValue !== null && (
                    <span className="tech-badge border-line text-ink-dim">
                      ★ {ratingValue.toFixed(1)}
                    </span>
                  )}
                  {isSafeHttpUrl(review.source_url) && (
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
  );
}
