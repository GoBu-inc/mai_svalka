import { lazy, Suspense, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  Download,
  ExternalLink,
  Eye,
  FileCode,
  FileText,
  Flag,
  FolderOpen,
  Info,
  RefreshCw,
  ScanLine,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import {
  ApiError,
  getDownloadUrl,
  getMaterial,
  getPreviewFetchUrl,
  isAbortError,
  voteMaterial,
  type Material,
  type MaterialFile,
  type MaterialVoteValue,
} from "../api";
import {
  cleanMaterialTitle,
  formatBytes,
  formatCount,
  formatDate,
  formatDiscipline,
  formatMaterialDescription,
  isDuplicateVisionSummary,
  materialTypeMeta,
} from "../lib/labels";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { detectPreviewMode, getCodeLanguageLabel } from "../lib/previewDetect";
import { isSafeHttpUrl } from "../lib/urlSafety";
import { SkeletonLine } from "../components/Skeleton";
import FavoriteStar from "../components/FavoriteStar";
import ShareButton from "../components/ShareButton";
import ReportModal from "../components/ReportModal";
import MaterialFilesSection, {
  isPrivacyBlocked,
} from "../components/preview/MaterialFilesSection";
import { sortMaterialFiles } from "../components/preview/MaterialVariantsList";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

const PdfViewerModal = lazy(() => import("../components/PdfViewerModal"));

function displayFileName(file: MaterialFile): string {
  return file.download_filename || file.filename;
}

interface LoadErrorState {
  message: string;
  isNotFound: boolean;
}

export default function MaterialPage() {
  const { id } = useParams();
  const materialId = Number(id);
  const toast = useToast();

  const [material, setMaterial] = useState<Material | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<LoadErrorState | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  // Полноэкранный PDF-просмотрщик (lazy pdfjs-dist <canvas>, без <iframe>).
  const [pdfModalFile, setPdfModalFile] = useState<MaterialFile | null>(null);
  const [reportOpen, setReportOpen] = useState(false);
  const [voting, setVoting] = useState(false);

  const pageTitle = material ? cleanMaterialTitle(material.title) : "Материал";
  usePageTitle(pageTitle);

  useEffect(() => {
    if (!Number.isFinite(materialId) || materialId <= 0) {
      setLoading(false);
      setError({ message: "Материал не найден", isNotFound: true });
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setMaterial(null);
    setPdfModalFile(null);
    setVoting(false);

    getMaterial(materialId, controller.signal)
      .then(setMaterial)
      .catch((requestError) => {
        if (isAbortError(requestError)) return;
        const status = requestError instanceof ApiError ? requestError.status : null;
        setError({
          message: toRussianErrorMessage(requestError, "material"),
          isNotFound: status === 404,
        });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [materialId, reloadKey]);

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
    const isNotFound = error?.isNotFound ?? true;
    const canRetry = !isNotFound && Number.isFinite(materialId) && materialId > 0;
    return (
      <div className="mx-auto max-w-3xl px-5 py-16 sm:px-8">
        <div className="tech-panel p-8">
          <p className="tech-kicker">Ошибка / материал</p>
          <h1 className="mt-2 text-xl font-bold text-ink">
            {error?.message ?? "Материал не найден"}
          </h1>
          <p className="mt-3 text-sm leading-relaxed text-ink-muted">
            {isNotFound
              ? "Возможно, материал был удалён или ссылка устарела. Проверьте каталог библиотеки."
              : "Не удалось получить карточку материала. Попробуйте повторить запрос."}
          </p>
          <div className="mt-6 flex flex-wrap gap-3">
            {canRetry && (
              <button
                type="button"
                onClick={() => setReloadKey((prev) => prev + 1)}
                className="tech-btn-primary min-h-[40px]"
              >
                <RefreshCw size={15} />
                Повторить
              </button>
            )}
            <Link
              to="/library"
              className={canRetry ? "tech-btn-ghost min-h-[40px]" : "tech-btn-primary min-h-[40px]"}
            >
              <ArrowLeft size={15} />
              Вернуться в библиотеку
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const displayTitle = cleanMaterialTitle(material.title);
  const type = materialTypeMeta(material.type);
  const discipline = formatDiscipline(material.discipline);
  const files = sortMaterialFiles(material.files ?? []);
  const isFolder = files.length > 1;
  const codeLangLabel =
    files
      .map((f) => getCodeLanguageLabel(f.code_language, f.ext ?? f.download_filename ?? f.filename))
      .find((lbl): lbl is string => Boolean(lbl)) ?? null;
  const folderCounterLabel = isFolder
    ? codeLangLabel
      ? formatCount(files.length, "файл", "файла", "файлов")
      : formatCount(files.length, "вариант", "варианта", "вариантов")
    : null;
  const cleanedDescription = formatMaterialDescription(material.description, files);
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
  const noticeText = material.indexing_notice;
  const visionSummary = (material.vision_summary ?? "").trim();
  const showVisionSummary =
    Boolean(visionSummary) &&
    !isDuplicateVisionSummary(visionSummary, displayTitle, cleanedDescription);
  const hasSafeSourceUrl = isSafeHttpUrl(material.source_url);

  const primaryFile = files.find((f) => !isPrivacyBlocked(f)) ?? null;
  const primaryMode = primaryFile
    ? detectPreviewMode({
        filename: displayFileName(primaryFile),
        mimeType: primaryFile.mime_type,
        ext: primaryFile.ext,
        hasWebpPreview:
          primaryFile.preview_status === "ready" && (primaryFile.preview_pages ?? 0) > 0,
      })
    : null;
  const primaryIsPdf = primaryMode === "pdf_webp" || primaryMode === "pdf_modal";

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
      toast.error(toRussianErrorMessage(requestError, "material"));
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
            <Link
              to={
                material.subject_id
                  ? `/library?subject_id=${material.subject_id}`
                  : `/library?q=${encodeURIComponent(discipline)}`
              }
              className="text-ink-muted transition-colors hover:text-cyan"
            >
              {discipline}
            </Link>
          </>
        )}
        <span>→</span>
        <span className="text-ink-muted">Материал</span>
      </nav>

      <div className="tech-panel mt-5 p-6 sm:p-8">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h1 className="text-2xl font-bold leading-tight tracking-tight text-ink sm:text-3xl">
            {displayTitle}
          </h1>
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <div
              className="inline-flex items-center overflow-hidden rounded-[2px] border border-line bg-surface-2"
              role="group"
              aria-label="Оценка материала"
            >
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    disabled={voting}
                    aria-pressed={userVote === 1}
                    aria-label="Полезный материал"
                    onClick={() => void handleVote(1)}
                    className={`inline-flex min-h-[40px] min-w-[40px] items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
                      userVote === 1
                        ? "bg-signal-emerald/15 text-signal-emerald"
                        : "text-ink-muted hover:bg-surface hover:text-ink"
                    }`}
                  >
                    <ThumbsUp size={13} />
                  </button>
                </TooltipTrigger>
                <TooltipContent>Полезный материал</TooltipContent>
              </Tooltip>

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

              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    disabled={voting}
                    aria-pressed={userVote === -1}
                    aria-label="Материал не помог"
                    onClick={() => void handleVote(-1)}
                    className={`inline-flex min-h-[40px] min-w-[40px] items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
                      userVote === -1
                        ? "bg-signal-red/15 text-signal-red"
                        : "text-ink-muted hover:bg-surface hover:text-ink"
                    }`}
                  >
                    <ThumbsDown size={13} />
                  </button>
                </TooltipTrigger>
                <TooltipContent>Материал не помог</TooltipContent>
              </Tooltip>
            </div>

            <button
              type="button"
              onClick={() => setReportOpen(true)}
              className="inline-flex min-h-[40px] items-center justify-center gap-1.5 rounded-[2px] border border-line bg-transparent px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              aria-label="Пожаловаться на материал"
            >
              <Flag size={12} />
              Пожаловаться
            </button>
            <FavoriteStar
              entityType="material"
              entityId={material.id}
              label={displayTitle}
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
          {folderCounterLabel && (
            <span className="tech-badge border-mai/40 bg-mai/15 text-cyan">
              <FolderOpen size={11} />
              {folderCounterLabel}
            </span>
          )}
          {codeLangLabel && (
            <span className="tech-badge border-violet-400/35 bg-violet-400/10 text-violet-300">
              <FileCode size={11} />
              {codeLangLabel}
            </span>
          )}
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
          {hasSafeSourceUrl && material.source_url && (
            <a
              href={material.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="tech-badge border-cyan/30 bg-cyan/5 text-cyan transition-colors hover:border-cyan hover:text-ink"
              title="Открыть внешний первоисточник материала"
            >
              <ExternalLink size={11} />
              Первоисточник
            </a>
          )}
        </div>

        <p className="mt-4 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
          Загружен {formatDate(material.created_at)} · Просмотров {material.views} · Скачиваний{" "}
          {material.downloads}
        </p>

        {primaryFile && (
          <div className="mt-4 flex flex-wrap gap-2 sm:hidden" aria-label="Быстрые действия с файлом">
            <button
              type="button"
              onClick={() => {
                if (primaryIsPdf) {
                  setPdfModalFile(primaryFile);
                } else {
                  document
                    .getElementById("material-preview")
                    ?.scrollIntoView({ behavior: "smooth", block: "start" });
                }
              }}
              className="tech-btn-ghost min-h-[38px] flex-1 justify-center text-xs"
            >
              {primaryIsPdf ? <FileText size={14} /> : <Eye size={14} />}
              {primaryIsPdf ? "Читать PDF" : "Открыть"}
            </button>
            <a
              href={getDownloadUrl(primaryFile.url, true)}
              className="tech-btn-primary min-h-[38px] flex-1 justify-center text-xs"
            >
              <Download size={14} />
              Скачать ({formatBytes(primaryFile.size)})
            </a>
          </div>
        )}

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

        {!downloadOnly && !isPartialOcr && material.status !== "ready" && (
          <div className="mt-5 flex items-start gap-3 border border-line bg-surface-2 p-4">
            <Info size={16} className="mt-0.5 shrink-0 text-cyan" />
            <div className="text-sm leading-relaxed text-ink-muted">
              <p className="font-semibold text-ink">
                {material.status === "processing"
                  ? "Идёт индексация — материал скоро появится в ИИ-поиске"
                  : "Текст файла не индексировался автоматически"}
              </p>
              <p className="mt-1">
                Вы можете открыть или скачать прикреплённые файлы ниже.
              </p>
            </div>
          </div>
        )}

        {showVisionSummary && (
          <div className="mt-5 border border-line bg-surface-2 p-4">
            <p className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Краткое содержание (распознано автоматически)
            </p>
            <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
              {visionSummary}
            </p>
          </div>
        )}

        {cleanedDescription && (
          <p className="mt-6 whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
            {cleanedDescription}
          </p>
        )}

        <MaterialFilesSection
          materialId={material.id}
          materialTitle={displayTitle}
          materialPageCount={material.page_count}
          files={files}
          onOpenPdfModal={setPdfModalFile}
        />
      </div>

      {pdfModalFile && (
        <Suspense
          fallback={
            <div className="fixed inset-0 z-50 grid place-items-center bg-canvas/90 font-mono text-xs uppercase tracking-[0.12em] text-ink-muted">
              Загружаю просмотрщик PDF…
            </div>
          }
        >
          <PdfViewerModal
            title={displayFileName(pdfModalFile)}
            fileUrl={getPreviewFetchUrl(pdfModalFile.url)}
            downloadUrl={getDownloadUrl(pdfModalFile.url, true)}
            onClose={() => setPdfModalFile(null)}
          />
        </Suspense>
      )}

      <ReportModal
        open={reportOpen}
        onClose={() => setReportOpen(false)}
        materialId={material.id}
        materialTitle={displayTitle}
      />
    </div>
  );
}
