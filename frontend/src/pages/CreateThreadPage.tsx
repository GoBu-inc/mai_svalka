import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, Send } from "lucide-react";
import { createThread } from "../api";
import { FORUM_CATEGORIES } from "../lib/labels";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

const MAX_TITLE_LENGTH = 300;
const MAX_POST_LENGTH = 5000;

export default function CreateThreadPage() {
  usePageTitle("Новая тема");
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const toast = useToast();

  const initialCat = searchParams.get("category") ?? "";
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState(
    FORUM_CATEGORIES.some((item) => item.id === initialCat) ? initialCat : FORUM_CATEGORIES[0].id,
  );
  const [content, setContent] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (!title.trim() || !content.trim()) {
      setError("Заполните название и первое сообщение");
      return;
    }

    setLoading(true);
    setError("");

    try {
      const thread = await createThread({
        title: title.trim(),
        category,
        first_post: content.trim(),
      });
      if (thread.moderation_status === "pending") {
        // Пакет C: ветка с подозрительными ссылками скрыта до проверки админом.
        toast.info(
          "Тема отправлена на модерацию: она появится на форуме после проверки администратором.",
        );
        navigate(`/forum?category=${encodeURIComponent(category)}`);
        return;
      }
      toast.success("Тема опубликована");
      navigate(`/forum/${thread.id}`);
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Не удалось создать тему";
      setError(message);
      toast.error(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
      <Link
        to={`/forum?category=${encodeURIComponent(category)}`}
        className="inline-flex min-h-[40px] items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
      >
        <ArrowLeft size={13} />
        Назад к форуму
      </Link>

      <p className="tech-kicker mt-5">ФОРУМ / НОВАЯ ТЕМА</p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink">Создать новую тему</h1>
      <p className="mt-2 text-sm text-ink-muted">
        Выберите раздел и опишите вопрос — отвечать можно без регистрации.
      </p>

      <form onSubmit={handleSubmit} className="mt-6 tech-panel space-y-5 p-5 sm:p-6">
        {error && (
          <div
            role="alert"
            className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red"
          >
            {error}
          </div>
        )}

        <label className="block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Раздел
          </span>
          <select
            value={category}
            onChange={(event) => setCategory(event.target.value)}
            className="tech-input"
          >
            {FORUM_CATEGORIES.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>

        <label className="block">
          <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            <span>Название темы</span>
            <span className={title.length > 260 ? "text-signal-amber" : ""}>
              {title.length}/{MAX_TITLE_LENGTH}
            </span>
          </div>
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            className="tech-input"
            placeholder="О чём хотите поговорить?"
            maxLength={MAX_TITLE_LENGTH}
          />
        </label>

        <label className="block">
          <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            <span>Первое сообщение</span>
            <span className={content.length > 4500 ? "text-signal-amber" : ""}>
              {content.length}/{MAX_POST_LENGTH}
            </span>
          </div>
          <textarea
            value={content}
            onChange={(event) => setContent(event.target.value)}
            className="tech-input min-h-[160px] resize-y"
            placeholder="Напишите ваш вопрос или мысль…"
            maxLength={MAX_POST_LENGTH}
          />
        </label>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <Link
            to={`/forum?category=${encodeURIComponent(category)}`}
            className="inline-flex min-h-[40px] items-center text-xs font-medium text-ink-muted hover:text-ink"
          >
            Отменить
          </Link>
          <button type="submit" disabled={loading} className="tech-btn-primary min-h-[40px]">
            <Send size={15} />
            {loading ? "Публикуем…" : "Опубликовать тему"}
          </button>
        </div>
      </form>
    </div>
  );
}
