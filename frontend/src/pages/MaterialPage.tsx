import { lazy, Suspense, useEffect, useState } from "react";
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
  getDownloadUrl,
  getMaterial,
  getMaterialFilePreviewUrl,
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

const PdfViewerModal = lazy(() => import("../components/PdfViewerModal"));

function fileExt(file: MaterialFile): string {
  const rawExt = (file.ext ?? "").trim().replace(/^\./, "").toLowerCase();
  if (rawExt) return rawExt;
  const source = file.download_filename || file.filename || "";
  const match = /\.([a-z0-9]{1,10})$/i.exec(source);
  return match ? match[1].toLowerCase() : "";
}

function isPdfFile(file: MaterialFile): boolean {
  return (
    Boolean(file.mime_type?.toLowerCase().startsWith("application/pdf")) ||
    fileExt(file) === "pdf"
  );
}

function isImageFile(file: MaterialFile): boolean {
  const ext = fileExt(file);
  return (
    Boolean(file.mime_type?.toLowerCase().startsWith("image/")) ||
    ["png", "jpg", "jpeg", "webp", "gif", "bmp"].includes(ext)
  );
}

function getFileFormatLabel(file: MaterialFile): string {
  const ext = fileExt(file);
  const map: Record<string, string> = {
    pdf: "PDF",
    docx: "DOCX",
    doc: "DOC",
    xlsx: "XLSX",
    xls: "XLS",
    pptx: "PPTX",
    ppt: "PPT",
    ipynb: "IPYNB",
    tex: "LaTeX",
    md: "MD",
    txt: "TXT",
    csv: "CSV",
    zip: "ZIP",
    rar: "RAR",
    "7z": "7Z",
    png: "PNG",
    jpg: "JPG",
    jpeg: "JPG",
    webp: "WEBP",
    gif: "GIF",
  };
  if (ext && map[ext]) return map[ext];
  if (ext) return ext.toUpperCase();
  const mime = (file.mime_type ?? "").toLowerCase();
  if (mime.startsWith("application/pdf")) return "PDF";
  if (mime.startsWith("image/")) return "IMG";
  if (mime.startsWith("text/markdown")) return "MD";
  if (mime.startsWith("text/plain")) return "TXT";
  return "FILE";
}

function displayFileName(file: MaterialFile): string {
  return file.download_filename || file.filename;
}

function hasReadyWebpPreview(file: MaterialFile): boolean {
  return file.preview_status === "ready" && (file.preview_pages ?? 0) > 0;
}

export default function MaterialPage() {
  const { id } = useParams();
  const materialId = Number(id);
  const toast = useToast();

  const [material, setMaterial] = useState<Material | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Полноэкранный PDF-просмотрщик (lazy pdfjs-dist <canvas>, без <iframe>).
  const [pdfModalFile, setPdfModalFile] = useState<MaterialFile | null>(null);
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
  const previewFile = files.find(hasReadyWebpPreview) ?? null;
  const pdfFile = files.find(isPdfFile) ?? null;
  const imageFallbackFile =
    !previewFile && !pdfFile ? (files.find(isImageFile) ?? null) : null;
  const isPdf = pdfFile !== null;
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
                className={`inline-flex min-h-[40px] min-w-[40px] items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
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
                className={`inline-flex min-h-[40px] min-w-[40px] items-center justify-center px-2 py-1.5 transition-colors disabled:opacity-50 ${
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
              className="inline-flex min-h-[40px] items-center justify-center gap-1.5 rounded-[2px] border border-line bg-transparent px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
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

        {previewFile && (
          <section className="mt-6 border border-line bg-surface-2 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-semibold text-ink">Быстрый просмотр</h2>
                <span className="tech-badge border-line bg-canvas text-ink-dim">
                  {previewFile.preview_pages} стр.
                </span>
              </div>
              {isPdfFile(previewFile) && (
                <button
                  type="button"
                  onClick={() => setPdfModalFile(previewFile)}
                  className="tech-btn-ghost min-h-[40px] text-xs"
                >
                  <ExternalLink size={14} />
                  Открыть на весь экран (PDF)
                </button>
              )}
            </div>
            <div className="isolate relative z-0 mt-3 space-y-3">
              {Array.from({ length: previewFile.preview_pages ?? 0 }, (_, idx) => {
                const pageNum = idx + 1;
                return (
                  <img
                    key={pageNum}
                    src={getMaterialFilePreviewUrl(material.id, previewFile.id, pageNum)}
                    alt={`${material.title} — страница ${pageNum}`}
                    loading={pageNum === 1 ? "eager" : "lazy"}
                    className="block h-auto w-full rounded-[2px] border border-line bg-white"
                  />
                );
              })}
            </div>
          </section>
        )}

        {!previewFile && pdfFile && (
          <section className="mt-6 border border-line bg-surface-2 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-ink">Просмотр PDF</h2>
                <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                  Для этого файла ещё нет картинок предпросмотра — откройте его во встроенном
                  просмотрщике или скачайте оригинал.
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => setPdfModalFile(pdfFile)}
                  className="tech-btn-primary min-h-[40px] text-xs"
                >
                  <FileText size={14} />
                  Читать PDF здесь
                </button>
                <a
                  href={getDownloadUrl(pdfFile.url, true)}
                  className="tech-btn-ghost min-h-[40px] text-xs"
                >
                  <Download size={14} />
                  Скачать
                </a>
              </div>
            </div>
          </section>
        )}

        {imageFallbackFile && (
          <section className="mt-6 border border-line bg-surface-2 p-4">
            <h2 className="text-sm font-semibold text-ink">Просмотр изображения</h2>
            <div className="isolate relative z-0 mt-3">
              <img
                src={getDownloadUrl(imageFallbackFile.url, false)}
                alt={displayFileName(imageFallbackFile)}
                loading="lazy"
                className="block h-auto w-full rounded-[2px] border border-line bg-canvas"
              />
            </div>
          </section>
        )}

        <h2 className="mt-8 border-b border-line pb-2 text-sm font-semibold text-ink">
          Прикреплённые файлы
        </h2>

        {files.length === 0 ? (
          <p className="mt-4 text-sm text-ink-muted">Файлы отсутствуют.</p>
        ) : (
          <ul className="mt-4 space-y-2.5">
            {files.map((file) => {
              const fmt = getFileFormatLabel(file);
              const labelName = displayFileName(file);
              const downloadHref = getDownloadUrl(file.url, true);
              return (
                <li
                  key={file.id}
                  className="flex flex-wrap items-center justify-between gap-3 border border-line bg-surface-2 p-3.5"
                >
                  <div className="flex min-w-0 flex-1 items-center gap-3">
                    <span className="grid h-9 w-9 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan">
                      <FileText size={16} />
                    </span>
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-ink" title={labelName}>
                        {labelName}
                      </p>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                        <span className="border border-line bg-canvas px-1.5 py-0.5 text-cyan">
                          {fmt}
                        </span>
                        <span>{formatBytes(file.size)}</span>
                      </div>
                    </div>
                  </div>

                  <div className="flex flex-wrap gap-2">
                    {isPdfFile(file) ? (
                      <button
                        type="button"
                        onClick={() => setPdfModalFile(file)}
                        className="tech-btn-ghost min-h-[40px] text-xs"
                      >
                        <ExternalLink size={13} />
                        Открыть (PDF)
                      </button>
                    ) : (
                      <a
                        href={getDownloadUrl(file.url, false)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="tech-btn-ghost min-h-[40px] text-xs"
                      >
                        <ExternalLink size={13} />
                        Открыть ({fmt})
                      </a>
                    )}
                    <a href={downloadHref} className="tech-btn-primary min-h-[40px] text-xs">
                      <Download size={13} />
                      Скачать
                    </a>
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {isPdf && (
          <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            «Открыть (PDF)» запускает встроенный просмотрщик, «Скачать» отдаёт файл вложением
          </p>
        )}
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
            fileUrl={getDownloadUrl(pdfModalFile.url, false)}
            downloadUrl={getDownloadUrl(pdfModalFile.url, true)}
            onClose={() => setPdfModalFile(null)}
          />
        </Suspense>
      )}

      <ReportModal
        open={reportOpen}
        onClose={() => setReportOpen(false)}
        materialId={material.id}
        materialTitle={material.title}
      />
    </div>
  );
}
