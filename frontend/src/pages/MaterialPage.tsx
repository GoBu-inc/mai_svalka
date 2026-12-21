import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  AlertCircle,
  ArrowLeft,
  Download,
  ExternalLink,
  FileText,
  Flag,
  Info,
  ScanLine,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import {
  ApiError,
  getMaterial,
  isAbortError,
  voteMaterial,
  type Material,
  type MaterialFile,
  type MaterialVoteValue,
} from "../api";
import {
  formatBytes,
  formatDate,
  formatDiscipline,
  formatMaterialDescription,
  materialStatusMeta,
  materialTypeMeta,
} from "../lib/labels";
import { SkeletonLine } from "../components/Skeleton";
import FavoriteStar from "../components/FavoriteStar";
import ShareButton from "../components/ShareButton";
import ReportModal from "../components/ReportModal";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

function isPdfFile(file: MaterialFile): boolean {
  return (
    Boolean(file.mime_type?.toLowerCase().startsWith("application/pdf")) ||
    file.filename.toLowerCase().endsWith(".pdf")
  );
}

function withInlineParam(fileUrl: string): string {
  if (!fileUrl) return fileUrl;
  const [base, hash] = fileUrl.split("#");
  if (/[?&]inline=/.test(base)) {
    return fileUrl;
  }
  const separator = base.includes("?") ? "&" : "?";
  const url = `${base}${separator}inline=1`;
  return hash ? `${url}#${hash}` : url;
}

export default function MaterialPage() {
  const { id } = useParams();
  const materialId = Number(id);
  const toast = useToast();

  const [material, setMaterial] = useState<Material | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Встроенный просмотр PDF: не заставляем скачивать файл ради беглого взгляда.
  const [previewOpen, setPreviewOpen] = useState(false);
  const [reportOpen, setReportOpen] = useState(false);
  const [voting, setVoting] = useState(false);

  usePageTitle(material?.title ?? "Материал");

  useEffect(() => {
    if (!Number.isFinite(materialId) || materialId <= 0) {
      setLoading(false);
      setError("Материал не найден");
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setMaterial(null);
    setVoting(false);

    getMaterial(materialId, controller.signal)
      .then(setMaterial)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        // P3-1: 404 — ожидаемый ответ, а не сбой: русский текст и без console.error
        // (раньше в UI попадало сырое «Not Found»).
        if (requestError instanceof ApiError && requestError.status === 404) {
          setError("Материал не найден");
          return;
        }
        // Раньше 404 приводил к `{detail}` и крашу `m.files.map` → белый экран.
        setError(
          requestError instanceof Error && requestError.message
            ? requestError.message
            : "Не удалось загрузить материал",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [materialId]);

  if (loading) {
    return (
      <div className="mx-auto max-w-4xl px-5 py-12 sm:px-8">
        <div className="tech-panel space-y-4 p-8">
          <SkeletonLine className="w-2/3" />
          <SkeletonLine className="w-1/3" />
          <div className="flex gap-2 pt-2">
            <div className="h-5 w-20 animate-pulse rounded-[2px] bg-surface-2" />
            <div className="h-5 w-16 animate-pulse rounded-[2px] bg-surface-2" />
          </div>
          <SkeletonLine className="w-full" />
          <SkeletonLine className="w-5/6" />
        </div>
      </div>
    );
  }

  if (error || !material) {
    return (
      <div className="mx-auto max-w-3xl px-5 py-16 sm:px-8">
        <div className="tech-panel p-8">
          <p className="tech-kicker">Ошибка / материал</p>
          <h1 className="mt-2 text-xl font-bold text-ink">{error ?? "Материал не найден"}</h1>
          <p className="mt-3 text-sm leading-relaxed text-ink-muted">
            Возможно, материал был удалён или ссылка устарела. Проверьте каталог библиотеки.
          </p>
          <Link to="/library" className="tech-btn-primary mt-6">
            <ArrowLeft size={15} />
            Вернуться в библиотеку
          </Link>
        </div>
      </div>
    );
  }

  const type = materialTypeMeta(material.type);
  const status = materialStatusMeta(material.status);
  const discipline = formatDiscipline(material.discipline);
  const files = material.files ?? [];
  const pdfFile = files.find(isPdfFile) ?? null;
  const isPdf = pdfFile !== null;
  const pdfInlineUrl = pdfFile ? withInlineParam(pdfFile.url) : "";
  // W2-03 (A.1, Баг 3): честный признак download-only — строго `chunk_count === 0`.
  const downloadOnly = material.status === "ready" && (material.chunk_count ?? 0) === 0;
  const isScanOrPhoto =
    material.source_kind === "scan" ||
    material.source_kind === "photo" ||
    material.source_kind === "handwritten" ||
    material.indexing_notice_code === "ocr_empty";
  const showScanNoText = downloadOnly && isScanOrPhoto;
  const isPartialOcr = !downloadOnly && material.indexing_notice_code === "ocr_partial_5p";
  const sourceKindLabel =
    material.source_kind === "photo"
      ? "Фото"
      : material.source_kind === "scan"
        ? "Скан"
        : material.source_kind === "handwritten"
          ? "Рукопись"
          : null;
  const noticeText = material.indexing_notice ?? material.error_message;
  const visionSummary = (material.vision_summary ?? "").trim();

  const handleVote = async (target: 1 | -1) => {
    if (!material || voting) return;
    const prevScore = material.score ?? 0;
    const prevVote: MaterialVoteValue =
      material.user_vote === 1 ? 1 : material.user_vote === -1 ? -1 : 0;
    const nextVote: MaterialVoteValue = prevVote === target ? 0 : target;
    const optimisticScore = prevScore - prevVote + nextVote;

    setVoting(true);
    setMaterial((prev) =>
      prev ? { ...prev, score: optimisticScore, user_vote: nextVote } : prev,
    );
    try {
      const result = await voteMaterial(material.id, nextVote);
      setMaterial((prev) =>
        prev && prev.id === result.material_id
          ? { ...prev, score: result.score, user_vote: result.user_vote }
          : prev,
      );
    } catch (requestError) {
      setMaterial((prev) =>
        prev ? { ...prev, score: prevScore, user_vote: prevVote } : prev,
      );
      if (requestError instanceof ApiError && requestError.status === 429) {
        toast.error("Слишком много оценок, попробуйте позже");
      } else {
        toast.error(
          requestError instanceof Error && requestError.message
            ? requestError.message
            : "Не удалось сохранить оценку",
        );
      }
    } finally {
      setVoting(false);
    }
  };

  const userVote: MaterialVoteValue =
    material.user_vote === 1 ? 1 : material.user_vote === -1 ? -1 : 0;
  const materialScore = material.score ?? 0;

  return (
    <div className="mx-auto max-w-4xl px-5 py-12 sm:px-8">
      <nav className="flex flex-wrap items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
        <Link to="/library" className="transition-colors hover:text-cyan">
          Библиотека
        </Link>
        {discipline && (
          <>
            <span>→</span>
            <span className="text-ink-muted">{discipline}</span>
          </>
        )}
        <span>→</span>
        <span className="text-ink-muted">Материал</span>
      </nav>

      <div className="mt-5 tech-panel p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h1 className="text-2xl font-bold leading-tight tracking-tight text-ink sm:text-3xl">
            {material.title}
          </h1>
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <div
              className="inline-flex items-center overflow-hidden rounded-[2px] border border-line bg-surface-2"
              role="group"
              aria-label="Оценка материала"
            >
              <button
                type="button"
                disabled={voting}
                aria-pressed={userVote === 1}
                aria-label="Полезный материал"
                onClick={() => void handleVote(1)}
                className={`inline-flex items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
                  userVote === 1
                    ? "bg-signal-emerald/15 text-signal-emerald"
                    : "text-ink-muted hover:bg-surface hover:text-ink"
                }`}
              >
                <ThumbsUp size={13} />
              </button>
              <span
                className={`min-w-[2rem] border-x border-line px-1.5 text-center font-mono text-[11px] tabular-nums ${
                  materialScore > 0
                    ? "text-signal-emerald"
                    : materialScore < 0
                      ? "text-signal-red"
                      : "text-ink-muted"
                }`}
                aria-label={`Рейтинг: ${materialScore}`}
              >
                {materialScore > 0 ? `+${materialScore}` : materialScore}
              </span>
              <button
                type="button"
                disabled={voting}
                aria-pressed={userVote === -1}
                aria-label="Материал не помог"
                onClick={() => void handleVote(-1)}
                className={`inline-flex items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
                  userVote === -1
                    ? "bg-signal-red/15 text-signal-red"
                    : "text-ink-muted hover:bg-surface hover:text-ink"
                }`}
              >
                <ThumbsDown size={13} />
              </button>
            </div>
            <button
              type="button"
              onClick={() => setReportOpen(true)}
              className="inline-flex items-center justify-center gap-1.5 rounded-[2px] border border-line bg-transparent px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              aria-label="Пожаловаться на материал"
            >
              <Flag size={12} />
              Пожаловаться
            </button>
            <FavoriteStar
              entityType="material"
              entityId={material.id}
              label={material.title}
              variant="chip"
            />
            <ShareButton />
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-1.5">
          {discipline &&
            (material.subject_id ? (
              <Link
                to={`/library?subject_id=${material.subject_id}`}
                className="tech-badge border-line bg-surface-2 text-ink-muted transition-colors hover:border-cyan/50 hover:text-cyan"
                title="Все материалы этого предмета"
              >
                {discipline}
              </Link>
            ) : (
              <span className="tech-badge border-line bg-surface-2 text-ink-muted">{discipline}</span>
            ))}
          <span className={`tech-badge ${type.badge}`}>{type.label}</span>
          {material.institute &&
            (material.institute_id ? (
              <Link
                to={`/library?institute_id=${material.institute_id}`}
                className="tech-badge border-line bg-surface-2 text-slate-200 transition-colors hover:border-cyan/50 hover:text-cyan"
                title="Материалы института"
              >
                <span className="normal-case">{material.institute}</span>
              </Link>
            ) : (
              <span className="tech-badge border-line bg-surface-2 text-slate-200">
                <span className="normal-case">{material.institute}</span>
              </span>
            ))}
          {material.course ? (
            <span className="tech-badge border-line text-ink-dim">Курс {material.course}</span>
          ) : null}
          {material.semester ? (
            <span className="tech-badge border-line text-ink-dim">Семестр {material.semester}</span>
          ) : null}
          {sourceKindLabel && (
            <span className="tech-badge border-cyan/30 bg-cyan/10 text-cyan">
              {sourceKindLabel}
            </span>
          )}
          {material.page_count && material.page_count > 0 ? (
            <span className="tech-badge border-line text-ink-dim">
              {material.page_count} стр.
            </span>
          ) : null}
          {isPartialOcr && (
            <span
              className="tech-badge border-cyan/25 bg-cyan/5 text-ink-muted"
              title="Документ распознан OCR частично, материал участвует в поиске"
            >
              Частичный OCR
            </span>
          )}
          {status && <span className={`tech-badge ${status.badge}`}>{status.label}</span>}
          {showScanNoText && (
            <span
              className="tech-badge border-slate-500/40 bg-slate-500/10 text-slate-400"
              title={noticeText ?? "Рукописный или графический скан, текст не распознан"}
            >
              <ScanLine size={11} />
              Скан без текста
            </span>
          )}
          {material.teacher &&
            (material.teacher_id ? (
              <Link
                to={`/teachers/${material.teacher_id}`}
                className="tech-badge border-line text-ink-dim transition-colors hover:border-cyan/50 hover:text-cyan"
                title="Карточка преподавателя"
              >
                <span className="normal-case">{material.teacher}</span>
              </Link>
            ) : (
              <span className="tech-badge border-line text-ink-dim">
                <span className="normal-case">{material.teacher}</span>
              </span>
            ))}
        </div>

        <p className="mt-4 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          Загружен {formatDate(material.created_at)} · Просмотров {material.views} · Скачиваний{" "}
          {material.downloads}
        </p>

        {downloadOnly && (
          <div className="mt-5 flex items-start gap-3 border border-line bg-surface-2 p-4">
            <Info size={16} className="mt-0.5 shrink-0 text-cyan" />
            <div className="text-sm leading-relaxed text-ink-muted">
              <p className="font-semibold text-ink">
                Файл доступен для скачивания (текст не индексировался)
              </p>
              <p className="mt-1">
                Поиск и ИИ работают по тексту документов, поэтому этот файл не участвует в
                ИИ-ответах — скачайте его целиком.
              </p>
              {noticeText && <p className="mt-1 text-xs text-ink-dim">{noticeText}</p>}
            </div>
          </div>
        )}

        {!downloadOnly && isPartialOcr && (
          <div className="mt-5 flex items-start gap-3 border border-line bg-surface-2 p-4">
            <Info size={16} className="mt-0.5 shrink-0 text-cyan" />
            <div className="text-sm leading-relaxed text-ink-muted">
              <p className="font-semibold text-ink">Частичное распознавание OCR</p>
              <p className="mt-1">
                {noticeText ?? "Распознаны первые страницы — материал участвует в поиске."}
              </p>
            </div>
          </div>
        )}

        {!downloadOnly && !isPartialOcr && (material.status !== "ready" || noticeText) && (
          <div className="mt-5 flex items-start gap-3 border border-signal-amber/35 bg-signal-amber/5 p-4">
            <AlertCircle size={16} className="mt-0.5 shrink-0 text-signal-amber" />
            <div className="text-sm leading-relaxed text-ink-muted">
              <p className="font-semibold text-ink">
                {material.status === "failed"
                  ? "Файл не проиндексирован"
                  : material.status === "processing"
                    ? "Идёт индексация — ИИ-поиск увидит материал позже"
                    : "Есть замечание к индексации"}
              </p>
              {noticeText && <p className="mt-1">{noticeText}</p>}
            </div>
          </div>
        )}

        {visionSummary && (
          <div className="mt-5 border border-line bg-surface-2 p-4">
            <p className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Краткое содержание (распознано автоматически)
            </p>
            <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
              {visionSummary}
            </p>
          </div>
        )}

        {formatMaterialDescription(material.description) && (
          <p className="mt-6 whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
            {formatMaterialDescription(material.description)}
          </p>
        )}

        {pdfFile && (
          <section className="mt-6 border border-line bg-surface-2 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-ink">Быстрый просмотр</h2>
              <button
                type="button"
                onClick={() => setPreviewOpen((value) => !value)}
                aria-expanded={previewOpen}
                className="tech-btn-ghost min-h-[40px] text-xs"
              >
                {previewOpen ? "Свернуть" : "Читать здесь"}
              </button>
            </div>
            {previewOpen ? (
              <div className="mt-3 space-y-2">
                <iframe
                  src={pdfInlineUrl}
                  title={`Просмотр «${material.title}»`}
                  className="h-[70vh] w-full border border-line bg-canvas"
                />
                <p className="text-xs text-ink-dim">
                  Если встроенный просмотрщик недоступен,{" "}
                  <a
                    href={pdfInlineUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-cyan underline underline-offset-2 hover:text-ink"
                  >
                    откройте PDF в новой вкладке
                  </a>
                  .
                </p>
              </div>
            ) : (
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                PDF открывается прямо на странице — можно пролистать без скачивания.
              </p>
            )}
          </section>
        )}

        <h2 className="mt-8 border-b border-line pb-2 text-sm font-semibold text-ink">
          Прикреплённые файлы
        </h2>

        {files.length === 0 ? (
          <p className="mt-4 text-sm text-ink-muted">Файлы отсутствуют.</p>
        ) : (
          <ul className="mt-4 space-y-2.5">
            {files.map((file) => (
              <li
                key={file.id}
                className="flex flex-wrap items-center justify-between gap-3 border border-line bg-surface-2 p-3.5"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <span className="grid h-9 w-9 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan">
                    <FileText size={16} />
                  </span>
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-ink">{file.filename}</p>
                    <p className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                      {formatBytes(file.size)}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap gap-2">
                  <a
                    href={isPdfFile(file) ? withInlineParam(file.url) : file.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="tech-btn-ghost text-xs"
                  >
                    <ExternalLink size={13} />
                    Открыть
                  </a>
                  <a href={file.url} className="tech-btn-primary text-xs">
                    <Download size={13} />
                    Скачать
                  </a>
                </div>
              </li>
            ))}
          </ul>
        )}

        {isPdf && (
          <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            PDF открывается в браузере, «Скачать» отдаёт файл вложением
          </p>
        )}
      </div>

      <ReportModal
        open={reportOpen}
        onClose={() => setReportOpen(false)}
        materialId={material.id}
        materialTitle={material.title}
      />
    </div>
  );
}
