import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Download, ExternalLink, Eye, FileText, Lock, RotateCw } from "lucide-react";
import {
  getDownloadUrl,
  getMaterialFilePreviewUrl,
  getPreviewFetchUrl,
  type MaterialFile,
} from "@/api";
import { formatBytes } from "@/lib/labels";
import {
  AUTO_PREVIEW_MAX_BYTES,
  detectPreviewMode,
  extractFileExt,
  getFormatLabel,
  getPreviewByteLimit,
  isInlineDocumentMode,
} from "@/lib/previewDetect";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const DocumentPreviewLazy = lazy(() => import("./DocumentPreviewLazy"));

const ALLOWED_SANITIZATION = new Set(["clean", "skipped_official"]);
const PRIVACY_BLOCKED_TEXT =
  "Файл проходит проверку приватности и временно недоступен для просмотра и скачивания";

export function isPrivacyBlocked(file: MaterialFile): boolean {
  return file.sanitization_status !== undefined && !ALLOWED_SANITIZATION.has(file.sanitization_status);
}

function displayFileName(file: MaterialFile): string {
  return file.download_filename || file.filename;
}

function hasReadyWebpPreview(file: MaterialFile): boolean {
  return file.preview_status === "ready" && (file.preview_pages ?? 0) > 0;
}

interface MaterialFilesSectionProps {
  materialId: number;
  materialTitle: string;
  materialPageCount?: number | null;
  files: MaterialFile[];
  onOpenPdfModal: (file: MaterialFile) => void;
}

/**
 * Секция быстрого просмотра (WebP для PDF, изображения, lazy-просмотрщик кода/.ipynb/.docx/.pptx)
 * и список прикреплённых файлов с переключением активного файла и барьером приватности.
 */
export default function MaterialFilesSection({
  materialId,
  materialTitle,
  materialPageCount,
  files,
  onOpenPdfModal,
}: MaterialFilesSectionProps) {
  const defaultFile =
    files.find((f) => !isPrivacyBlocked(f) && hasReadyWebpPreview(f)) ??
    files.find((f) => !isPrivacyBlocked(f)) ??
    files[0] ??
    null;
  const [selectedId, setSelectedId] = useState<number | null>(defaultFile?.id ?? null);
  const [manualOpenIds, setManualOpenIds] = useState<Record<number, boolean>>({});
  const [failedPages, setFailedPages] = useState<Record<string, boolean>>({});
  const [loadedRatios, setLoadedRatios] = useState<Record<string, number>>({});
  const [previewRotation, setPreviewRotation] = useState(0);
  const previewSectionRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const preferred =
      files.find((f) => !isPrivacyBlocked(f) && hasReadyWebpPreview(f)) ??
      files.find((f) => !isPrivacyBlocked(f)) ??
      files[0] ??
      null;
    setSelectedId(preferred?.id ?? null);
    setManualOpenIds({});
    setFailedPages({});
    setLoadedRatios({});
    setPreviewRotation(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [materialId]);

  const activeFile = files.find((f) => f.id === selectedId) ?? defaultFile;
  const hasAnyAccessiblePdf = files.some((f) => {
    if (isPrivacyBlocked(f)) return false;
    const m = detectPreviewMode({
      filename: displayFileName(f),
      mimeType: f.mime_type,
      ext: f.ext,
      hasWebpPreview: hasReadyWebpPreview(f),
    });
    return m === "pdf_webp" || m === "pdf_modal";
  });

  if (files.length === 0) {
    return (
      <>
        <h2 className="mt-8 border-b border-line pb-2 text-sm font-semibold text-ink">
          Прикреплённые файлы
        </h2>
        <p className="mt-4 text-sm text-ink-muted">Файлы отсутствуют.</p>
      </>
    );
  }

  const activeBlocked = activeFile ? isPrivacyBlocked(activeFile) : false;
  const rawActiveMode = activeFile
    ? detectPreviewMode({
        filename: displayFileName(activeFile),
        mimeType: activeFile.mime_type,
        ext: activeFile.ext,
        hasWebpPreview: hasReadyWebpPreview(activeFile),
      })
    : "unsupported";

  const totalPreviewPages = activeFile?.preview_pages ?? 0;
  const failedPreviewCount =
    activeFile && rawActiveMode === "pdf_webp"
      ? Array.from({ length: totalPreviewPages }, (_, idx) => `${activeFile.id}:${idx + 1}`).filter(
          (key) => failedPages[key],
        ).length
      : 0;
  const allWebpFailed =
    rawActiveMode === "pdf_webp" && totalPreviewPages > 0 && failedPreviewCount >= totalPreviewPages;
  const activeMode = allWebpFailed ? "pdf_modal" : rawActiveMode;

  const activeFormat = activeFile
    ? getFormatLabel(displayFileName(activeFile), activeFile.mime_type, activeFile.ext)
    : "FILE";
  const activeExt = activeFile ? extractFileExt(displayFileName(activeFile), activeFile.ext) : "";
  const isActiveMarkdown =
    activeFormat === "MD" || activeFormat === "MARKDOWN" || activeExt === "md" || activeExt === "markdown";

  const activeLimit = getPreviewByteLimit(activeMode);
  const canInlinePreview = Boolean(activeFile && !activeBlocked && isInlineDocumentMode(activeMode));
  const exceedsLimit = Boolean(activeFile && canInlinePreview && activeFile.size > activeLimit);
  const isAutoLoaded = Boolean(
    activeFile && canInlinePreview && !exceedsLimit && activeFile.size <= AUTO_PREVIEW_MAX_BYTES,
  );
  const shouldRenderInline = Boolean(
    activeFile &&
      canInlinePreview &&
      !exceedsLimit &&
      (isAutoLoaded || manualOpenIds[activeFile.id]),
  );

  const selectFile = (fileId: number) => {
    setSelectedId(fileId);
    setPreviewRotation(0);
  };

  const renderPdfModalFallback = (file: MaterialFile) => (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="min-w-0">
        <h2 className="text-sm font-semibold text-ink">Просмотр PDF</h2>
        <p className="mt-1 text-xs leading-relaxed text-ink-muted">
          Доступен встроенный просмотрщик PDF (страницы подгружаются по мере чтения).
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" className="min-h-[36px]" onClick={() => onOpenPdfModal(file)}>
          <FileText size={14} />
          Читать PDF здесь
        </Button>
        <Button asChild variant="outline" size="sm" className="min-h-[36px]">
          <a href={getDownloadUrl(file.url, true)}>
            <Download size={14} />
            Скачать
          </a>
        </Button>
      </div>
    </div>
  );

  const pdfFilesCount = files.filter((f) => {
    const m = detectPreviewMode({
      filename: displayFileName(f),
      mimeType: f.mime_type,
      ext: f.ext,
      hasWebpPreview: hasReadyWebpPreview(f),
    });
    return m === "pdf_webp" || m === "pdf_modal";
  }).length;
  const showTruncatedPagesBadge = Boolean(
    pdfFilesCount <= 1 &&
      materialPageCount &&
      activeFile?.preview_pages &&
      materialPageCount > activeFile.preview_pages,
  );
  const isQuarterRotated = previewRotation % 180 !== 0;

  return (
    <>
      {activeFile && (
        <section
          id="material-preview"
          ref={previewSectionRef}
          className="mt-6 scroll-mt-24 rounded-[3px] border border-line bg-surface-2 p-4"
        >
          {files.length > 1 && (
            <div className="mb-3 flex flex-wrap items-center gap-1.5 border-b border-line pb-3">
              <span className="mr-1 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Файлы ({files.length}):
              </span>
              {files.map((file) => {
                const isSelected = file.id === activeFile.id;
                const name = displayFileName(file);
                const fmt = getFormatLabel(name, file.mime_type, file.ext);
                return (
                  <button
                    key={file.id}
                    type="button"
                    title={name}
                    onClick={() => selectFile(file.id)}
                    className={`inline-flex min-h-[36px] max-w-[220px] items-center gap-1.5 rounded-[2px] border px-2.5 py-1 text-xs transition-colors ${
                      isSelected
                        ? "border-mai bg-mai/15 text-cyan"
                        : "border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
                    }`}
                  >
                    <span className="truncate">{name}</span>
                    <span className="shrink-0 font-mono text-[10px] opacity-80">{fmt}</span>
                  </button>
                );
              })}
            </div>
          )}

          {activeBlocked && (
            <div className="flex items-start gap-2.5 rounded-[2px] border border-line bg-surface p-4 text-xs leading-relaxed text-ink-muted">
              <Lock size={15} className="mt-0.5 shrink-0 text-ink-dim" />
              <p>{PRIVACY_BLOCKED_TEXT}.</p>
            </div>
          )}

          {!activeBlocked && activeMode === "pdf_webp" && (
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-semibold text-ink">Быстрый просмотр</h2>
                  <Badge variant="outline">
                    {showTruncatedPagesBadge
                      ? `Первые ${activeFile.preview_pages} из ${materialPageCount} стр.`
                      : `${activeFile.preview_pages} стр.`}
                  </Badge>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="min-h-[36px]"
                    aria-label="Повернуть превью на 90 градусов"
                    onClick={() => setPreviewRotation((prev) => (prev + 90) % 360)}
                  >
                    <RotateCw size={14} />
                    Повернуть 90°
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="min-h-[36px]"
                    onClick={() => onOpenPdfModal(activeFile)}
                  >
                    <ExternalLink size={14} />
                    Открыть на весь экран (PDF)
                  </Button>
                </div>
              </div>
              <div className="isolate relative z-0 mt-3 space-y-3">
                {Array.from({ length: totalPreviewPages }, (_, idx) => {
                  const pageNum = idx + 1;
                  const pageKey = `${activeFile.id}:${pageNum}`;
                  if (failedPages[pageKey]) return null;
                  const ratio = loadedRatios[pageKey];
                  const boxAspect = isQuarterRotated
                    ? ratio
                      ? String(1 / ratio)
                      : "4 / 3"
                    : ratio
                      ? String(ratio)
                      : "3 / 4";
                  const imgRatioPct = Math.min(220, Math.max(45, (ratio ?? 0.75) * 100));

                  return (
                    <div
                      key={pageNum}
                      style={{ aspectRatio: boxAspect }}
                      className={`relative flex w-full items-center justify-center overflow-hidden rounded-[2px] border border-line bg-white ${
                        ratio ? "" : "min-h-[260px]"
                      }`}
                    >
                      <img
                        src={getMaterialFilePreviewUrl(materialId, activeFile.id, pageNum)}
                        alt={`${materialTitle} — страница ${pageNum}`}
                        loading={pageNum === 1 ? "eager" : "lazy"}
                        onLoad={(event) => {
                          const { naturalWidth, naturalHeight } = event.currentTarget;
                          if (naturalWidth > 0 && naturalHeight > 0) {
                            setLoadedRatios((prev) =>
                              prev[pageKey] ? prev : { ...prev, [pageKey]: naturalWidth / naturalHeight },
                            );
                          }
                        }}
                        onError={() => {
                          setFailedPages((prev) =>
                            prev[pageKey] ? prev : { ...prev, [pageKey]: true },
                          );
                        }}
                        style={
                          isQuarterRotated
                            ? {
                                width: `${imgRatioPct}%`,
                                transform: `rotate(${previewRotation}deg)`,
                              }
                            : previewRotation !== 0
                              ? { transform: `rotate(${previewRotation}deg)` }
                              : undefined
                        }
                        className={
                          isQuarterRotated
                            ? "block h-auto max-w-none select-none"
                            : "block h-full w-full object-contain select-none"
                        }
                      />
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {!activeBlocked && activeMode === "pdf_modal" && renderPdfModalFallback(activeFile)}

          {!activeBlocked && activeMode === "image" && (
            <div>
              <h2 className="text-sm font-semibold text-ink">Просмотр изображения</h2>
              <div className="isolate relative z-0 mt-3">
                <img
                  src={getPreviewFetchUrl(activeFile.url)}
                  alt={displayFileName(activeFile)}
                  loading="lazy"
                  className="block h-auto w-full rounded-[2px] border border-line bg-canvas"
                />
              </div>
            </div>
          )}

          {!activeBlocked && canInlinePreview && isInlineDocumentMode(activeMode) && (
            <div>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <h2 className="shrink-0 whitespace-nowrap text-sm font-semibold text-ink">
                    Быстрый просмотр
                  </h2>
                  <span
                    className="truncate font-mono text-[11px] text-ink-dim"
                    title={displayFileName(activeFile)}
                  >
                    {displayFileName(activeFile)}
                  </span>
                </div>
                <Button asChild variant="outline" size="sm" className="min-h-[36px]">
                  <a href={getDownloadUrl(activeFile.url, true)}>
                    <Download size={12} />
                    Скачать ({formatBytes(activeFile.size)})
                  </a>
                </Button>
              </div>

              {exceedsLimit && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-[2px] border border-line bg-surface p-4 text-xs text-ink-muted">
                  <p>
                    Файл слишком большой для встроенного просмотра ({formatBytes(activeFile.size)},
                    лимит {formatBytes(activeLimit)}) — скачайте оригинал.
                  </p>
                  <Button asChild size="sm" className="min-h-[36px]">
                    <a href={getDownloadUrl(activeFile.url, true)}>
                      <Download size={13} />
                      Скачать оригинал
                    </a>
                  </Button>
                </div>
              )}

              {!exceedsLimit && !shouldRenderInline && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-[2px] border border-line bg-surface p-4">
                  <div className="min-w-0 text-xs text-ink-muted">
                    <p className="font-semibold text-ink">
                      Встроенный просмотр {activeFormat} ({formatBytes(activeFile.size)})
                    </p>
                    <p className="mt-0.5">
                      Файл разбирается локально в браузере без нагрузки на сервер.
                    </p>
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    className="min-h-[36px]"
                    onClick={() =>
                      setManualOpenIds((prev) => ({ ...prev, [activeFile.id]: true }))
                    }
                  >
                    <Eye size={14} />
                    Загрузить предпросмотр
                  </Button>
                </div>
              )}

              {shouldRenderInline && (
                <Suspense
                  fallback={
                    <div className="py-6 text-center font-mono text-xs uppercase tracking-[0.1em] text-ink-muted">
                      Подгружаю модуль просмотра…
                    </div>
                  }
                >
                  <DocumentPreviewLazy
                    fileUrl={getPreviewFetchUrl(activeFile.url)}
                    downloadUrl={getDownloadUrl(activeFile.url, true)}
                    mode={activeMode}
                    sizeBytes={activeFile.size}
                    formatLabel={activeFormat}
                    isMarkdown={isActiveMarkdown}
                  />
                </Suspense>
              )}
            </div>
          )}

          {!activeBlocked && activeMode === "unsupported" && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0 text-xs text-ink-muted">
                <p className="font-semibold text-ink">
                  Формат {activeFormat} — только скачивание
                </p>
                <p className="mt-0.5">
                  Встроенный предпросмотр для этого формата не поддерживается — скачайте оригинал.
                </p>
              </div>
              <Button asChild size="sm" className="min-h-[36px]">
                <a href={getDownloadUrl(activeFile.url, true)}>
                  <Download size={13} />
                  Скачать оригинал
                </a>
              </Button>
            </div>
          )}
        </section>
      )}

      <h2 className="mt-8 border-b border-line pb-2 text-sm font-semibold text-ink">
        Прикреплённые файлы
      </h2>

      <ul className="mt-4 space-y-2.5">
        {files.map((file) => {
          const blocked = isPrivacyBlocked(file);
          const labelName = displayFileName(file);
          const fmt = getFormatLabel(labelName, file.mime_type, file.ext);
          const downloadHref = getDownloadUrl(file.url, true);
          const mode = detectPreviewMode({
            filename: labelName,
            mimeType: file.mime_type,
            ext: file.ext,
            hasWebpPreview: hasReadyWebpPreview(file),
          });
          const isPdf = mode === "pdf_webp" || mode === "pdf_modal";
          const isImage = mode === "image";
          const isInline = isInlineDocumentMode(mode) && file.size <= getPreviewByteLimit(mode);
          const isSelected = activeFile?.id === file.id;

          return (
            <li
              key={file.id}
              className={`flex flex-wrap items-center justify-between gap-3 rounded-[2px] border p-3.5 transition-colors ${
                isSelected && files.length > 1
                  ? "border-mai/60 bg-surface-2"
                  : "border-line bg-surface-2"
              }`}
            >
              <div className="flex min-w-0 flex-1 items-center gap-3">
                <span className="grid h-9 w-9 shrink-0 place-items-center rounded-[2px] border border-mai/40 bg-[#0B172B] text-cyan">
                  {blocked ? <Lock size={15} /> : <FileText size={16} />}
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-ink" title={labelName}>
                    {labelName}
                  </p>
                  <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                    <Badge variant="default" className="px-1.5 py-0">
                      {fmt}
                    </Badge>
                    <span>{formatBytes(file.size)}</span>
                  </div>
                </div>
              </div>

              {blocked ? (
                <p className="inline-flex items-center gap-1.5 rounded-[2px] border border-line bg-surface px-2.5 py-1.5 text-xs text-ink-muted">
                  <Lock size={12} className="shrink-0 text-ink-dim" />
                  {PRIVACY_BLOCKED_TEXT}
                </p>
              ) : (
                <div className="flex flex-wrap gap-2">
                  {isPdf ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="min-h-[36px]"
                      onClick={() => onOpenPdfModal(file)}
                    >
                      <ExternalLink size={13} />
                      Открыть (PDF)
                    </Button>
                  ) : isInline || isImage ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="min-h-[36px]"
                      onClick={() => {
                        selectFile(file.id);
                        if (isInline) {
                          setManualOpenIds((prev) => ({ ...prev, [file.id]: true }));
                        }
                        previewSectionRef.current?.scrollIntoView({
                          behavior: "smooth",
                          block: "nearest",
                        });
                      }}
                    >
                      <Eye size={13} />
                      Предпросмотр
                    </Button>
                  ) : null}
                  <Button asChild size="sm" className="min-h-[36px]">
                    <a href={downloadHref}>
                      <Download size={13} />
                      Скачать
                    </a>
                  </Button>
                </div>
              )}
            </li>
          );
        })}
      </ul>

      {hasAnyAccessiblePdf && (
        <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
          «Открыть (PDF)» запускает встроенный просмотрщик, «Скачать» отдаёт файл вложением
        </p>
      )}
    </>
  );
}
