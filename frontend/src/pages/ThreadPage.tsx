import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, MessageSquare, RefreshCw, Send, UserRound } from "lucide-react";
import { createPost, getThread, isAbortError, type Thread } from "../api";
import { formatDateTime, forumCategoryById } from "../lib/labels";
import { SkeletonLine } from "../components/Skeleton";
import ShareButton from "../components/ShareButton";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

export default function ThreadPage() {
  const { id } = useParams();
  const threadId = Number(id);
  const toast = useToast();

  const [thread, setThread] = useState<Thread | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [reply, setReply] = useState("");
  const [submitting, setSubmitting] = useState(false);

  usePageTitle(thread?.title ?? "Форум");

  useEffect(() => {
    if (!Number.isFinite(threadId) || threadId <= 0) {
      setLoading(false);
      setError("Тема не найдена");
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setError(null);

    getThread(threadId, controller.signal)
      .then(setThread)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setThread(null);
        setError(requestError instanceof Error ? requestError.message : "Тема не найдена");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [threadId, reloadKey]);

  const handleReply = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const content = reply.trim();
    if (!content || !Number.isFinite(threadId)) return;

    // ВАЖНО: никакого setLoading(true) — страница не схлопывается в «Загрузка…».
    setSubmitting(true);
    try {
      const post = await createPost(threadId, content);
      setReply("");
      if (post.moderation_status === "pending") {
        // Пакет C: сообщение с подозрительными ссылками скрыто до проверки админом.
        toast.info(
          "Сообщение отправлено на модерацию: оно появится после проверки администратором.",
        );
        return;
      }
      setThread((prev) =>
        prev ? { ...prev, posts: [...prev.posts, post], updated_at: post.created_at } : prev,
      );
      toast.success("Ответ опубликован");
    } catch (requestError) {
      toast.error(
        requestError instanceof Error ? requestError.message : "Ошибка при отправке сообщения",
      );
    } finally {
      setSubmitting(false);
    }
  };

  if (loading && !thread) {
    return (
      <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
        <div className="tech-panel space-y-4 p-6">
          <SkeletonLine className="w-2/3" />
          <SkeletonLine className="w-1/4" />
          <SkeletonLine className="w-full" />
          <SkeletonLine className="w-5/6" />
        </div>
      </div>
    );
  }

  if (error || !thread) {
    return (
      <div className="mx-auto max-w-3xl px-5 py-16 sm:px-8">
        <div className="tech-panel p-8">
          <p className="tech-kicker">Ошибка / тема</p>
          <h1 className="mt-2 text-xl font-bold text-ink">{error ?? "Тема не найдена"}</h1>
          <div className="mt-6 flex flex-wrap gap-3">
            <Link to="/forum" className="tech-btn-primary">
              <ArrowLeft size={15} />
              К форуму
            </Link>
            <button
              type="button"
              onClick={() => setReloadKey((value) => value + 1)}
              className="tech-btn-ghost"
            >
              <RefreshCw size={15} />
              Повторить
            </button>
          </div>
        </div>
      </div>
    );
  }

  const category = forumCategoryById(thread.category);
  const posts = thread.posts ?? [];

  return (
    <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
      <Link
        to="/forum"
        className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
      >
        <ArrowLeft size={13} />
        Назад к форуму
      </Link>

      <div className="mt-5 tech-panel p-6">
        <p className="tech-kicker">{category ? `РАЗДЕЛ / ${category.code}` : "РАЗДЕЛ"}</p>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
          <h1 className="text-2xl font-bold leading-tight tracking-tight text-ink">
            {thread.title}
          </h1>
          <ShareButton />
        </div>
        <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          Создано {formatDateTime(thread.created_at)} · Ответов {posts.length}
        </p>
      </div>

      <div className="mt-3 space-y-2.5">
        {posts.map((post, index) => (
          <article
            key={post.id}
            className={`tech-panel p-5 ${index === 0 ? "border-l-2 border-l-mai" : ""}`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="tech-badge border-line bg-surface-2 text-ink-muted">
                <UserRound size={11} />
                Аноним
              </span>
              <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                {formatDateTime(post.created_at)}
              </span>
            </div>
            <p className="mt-3 whitespace-pre-wrap text-sm leading-relaxed text-ink">
              {post.content}
            </p>
          </article>
        ))}

        {posts.length === 0 && (
          <div className="tech-panel border-dashed p-6 text-center text-sm text-ink-muted">
            Сообщений пока нет — будьте первым.
          </div>
        )}
      </div>

      <form onSubmit={handleReply} className="mt-6 tech-panel p-5">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <MessageSquare size={15} className="text-cyan" />
          Ответить в теме
        </h2>
        <textarea
          value={reply}
          onChange={(event) => setReply(event.target.value)}
          className="tech-input mt-3 min-h-[110px] resize-y"
          placeholder="Напишите ваше сообщение…"
        />
        <div className="mt-3 flex justify-end">
          <button type="submit" disabled={submitting || !reply.trim()} className="tech-btn-primary">
            <Send size={15} />
            {submitting ? "Отправляем…" : "Отправить"}
          </button>
        </div>
      </form>
    </div>
  );
}
