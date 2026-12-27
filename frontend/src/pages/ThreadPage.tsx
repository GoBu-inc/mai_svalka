import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Flag, MessageSquare, RefreshCw, Send, UserRound } from "lucide-react";
import { createPost, getThread, isAbortError, type Thread } from "../api";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { formatCount, formatDateTime, forumCategoryById } from "../lib/labels";
import { SkeletonLine } from "../components/Skeleton";
import ReportModal from "../components/ReportModal";
import ShareButton from "../components/ShareButton";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

const MAX_POST_LENGTH = 5000;

export default function ThreadPage() {
  const { id } = useParams();
  const threadId = Number(id);
  const toast = useToast();

  const [thread, setThread] = useState<Thread | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [reply, setReply] = useState("");
  const [replyError, setReplyError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [reportTarget, setReportTarget] = useState<{ threadId: number; postId?: number; title: string } | null>(null);
  const replyAbortRef = useRef<AbortController | null>(null);

  usePageTitle(thread?.title ?? "Форум");

  useEffect(() => {
    return () => {
      replyAbortRef.current?.abort();
    };
  }, []);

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
      .then((data) => {
        if (!controller.signal.aborted) setThread(data);
      })
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        setThread(null);
        setError(toRussianErrorMessage(requestError, "forum"));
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

    replyAbortRef.current?.abort();
    const controller = new AbortController();
    replyAbortRef.current = controller;

    // ВАЖНО: никакого setLoading(true) — страница не схлопывается в «Загрузка…».
    setReplyError(null);
    setSubmitting(true);
    try {
      const post = await createPost(threadId, content, controller.signal);
      if (controller.signal.aborted) return;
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
      if (isAbortError(requestError)) return;
      const message = toRussianErrorMessage(requestError, "forum");
      setReplyError(message);
      toast.error(message);
    } finally {
      if (replyAbortRef.current === controller) {
        replyAbortRef.current = null;
        setSubmitting(false);
      }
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

  const backHref = category ? `/forum?category=${encodeURIComponent(category.id)}` : "/forum";

  return (
    <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
      <Link
        to={backHref}
        className="inline-flex min-h-[40px] items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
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
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setReportTarget({ threadId: thread.id, title: thread.title })}
              aria-label="Пожаловаться на тему"
              className="inline-flex min-h-[40px] items-center gap-1.5 border border-line px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
            >
              <Flag size={12} />
              Пожаловаться
            </button>
            <ShareButton />
          </div>
        </div>
        <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          Создано {formatDateTime(thread.created_at)} · {formatCount(posts.length, "сообщение", "сообщения", "сообщений")}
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
              <div className="flex items-center gap-2">
                <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                  {formatDateTime(post.created_at)}
                </span>
                <button
                  type="button"
                  onClick={() =>
                    setReportTarget({
                      threadId: thread.id,
                      postId: post.id,
                      title: thread.title,
                    })
                  }
                  aria-label="Пожаловаться на сообщение"
                  className="grid h-10 w-10 place-items-center text-ink-dim transition-colors hover:text-signal-red"
                >
                  <Flag size={13} />
                </button>
              </div>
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
        <div className="flex items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
            <MessageSquare size={15} className="text-cyan" />
            Ответить в теме
          </h2>
          <span
            className={`font-mono text-[10px] uppercase tracking-[0.08em] ${
              reply.length > 4500 ? "text-signal-amber" : "text-ink-dim"
            }`}
          >
            {reply.length}/{MAX_POST_LENGTH}
          </span>
        </div>
        {replyError && (
          <div
            role="alert"
            className="mt-3 border border-signal-red/40 bg-signal-red/5 px-3 py-2 text-xs text-signal-red"
          >
            {replyError}
          </div>
        )}
        <textarea
          value={reply}
          onChange={(event) => setReply(event.target.value)}
          className="tech-input mt-3 min-h-[110px] resize-y"
          placeholder="Напишите ваше сообщение…"
          maxLength={MAX_POST_LENGTH}
        />
        <div className="mt-3 flex justify-end">
          <button
            type="submit"
            disabled={submitting || !reply.trim()}
            className="tech-btn-primary min-h-[40px]"
          >
            <Send size={15} />
            {submitting ? "Отправляем…" : "Отправить"}
          </button>
        </div>
      </form>

      <ReportModal
        open={reportTarget !== null}
        onClose={() => setReportTarget(null)}
        forumTarget={reportTarget ?? undefined}
      />
    </div>
  );
}
