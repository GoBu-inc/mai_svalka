import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Download, ExternalLink, Eye, FileText } from "lucide-react";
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
  getFormatLabel,
  getPreviewByteLimit,
  isInlineDocumentMode,
} from "@/lib/previewDetect";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const DocumentPreviewLazy = lazy(() => import("./DocumentPreviewLazy"));

function displayFileName(file: MaterialFile): string {
  return file.download_filename || file.filename;
}

function hasReadyWebpPreview(file: MaterialFile): boolean {
  return file.preview_status === "ready" && (file.preview_pages ?? 0) > 0;
}

interface MaterialFilesSectionProps {
  materialId: number;
  materialTitle: string;
  files: MaterialFile[];
  onOpenPdfModal: (file: MaterialFile) => void;
}

/**
 * Секция быстрого просмотра (WebP для PDF, изображения, lazy-просмотрщик кода/.ipynb/.docx/.pptx)
 * и список прикреплённых файлов с переключением активного файла.
 */
export default function MaterialFilesSection({
  materialId,
  materialTitle,
  files,
  onOpenPdfModal,
}: MaterialFilesSectionProps) {
  const defaultFile = files.find(hasReadyWebpPreview) ?? files[0] ?? null;
  const [selectedId, setSelectedId] = useState<number | null>(defaultFile?.id ?? null);
  const [manualOpenIds, setManualOpenIds] = useState<Record<number, boolean>>({});
  const previewSectionRef = useRef<HTMLElement | null>(null);

  // Сбрасываем выбор и вручную раскрытые превью только при переходе на другой материал.
  useEffect(() => {
    const preferred = files.find(hasReadyWebpPreview) ?? files[0] ?? null;
    setSelectedId(preferred?.id ?? null);
    setManualOpenIds({});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [materialId]);

  const activeFile = files.find((f) => f.id === selectedId) ?? defaultFile;
  const hasAnyPdf = files.some((f) => {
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

  const activeMode = activeFile
    ? detectPreviewMode({
        filename: displayFileName(activeFile),
        mimeType: activeFile.mime_type,
        ext: activeFile.ext,
        hasWebpPreview: hasReadyWebpPreview(activeFile),
      })
    : "unsupported";

  const activeFormat = activeFile
    ? getFormatLabel(displayFileName(activeFile), activeFile.mime_type, activeFile.ext)
    : "FILE";

  const activeLimit = getPreviewByteLimit(activeMode);
  const canInlinePreview = Boolean(activeFile && isInlineDocumentMode(activeMode));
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

  return (
    <>
      {activeFile && (
        <section
          ref={previewSectionRef}
          className="mt-6 scroll-mt-24 rounded-[3px] border border-line bg-surface-2 p-4"
        >
          {/* Переключатель файлов для мультифайловых материалов */}
          {files.length > 1 && (
            <div className="mb-3 flex flex-wrap items-center gap-1.5 border-b border-line pb-3">
              <span className="mr-1 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Файлы ({files.length}):
              </span>
              {files.map((file) => {
                const isSelected = file.id === activeFile.id;
                const fmt = getFormatLabel(displayFileName(file), file.mime_type, file.ext);
                return (
                  <button
                    key={file.id}
                    type="button"
                    onClick={() => setSelectedId(file.id)}
                    className={`inline-flex max-w-[220px] items-center gap-1.5 rounded-[2px] border px-2.5 py-1 text-xs transition-colors ${
                      isSelected
                        ? "border-mai bg-mai/15 text-cyan"
                        : "border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink"
                    }`}
                  >
                    <span className="truncate">{displayFileName(file)}</span>
                    <span className="shrink-0 font-mono text-[10px] opacity-80">{fmt}</span>
                  </button>
                );
              })}
            </div>
          )}

          {activeMode === "pdf_webp" && (
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-semibold text-ink">Быстрый просмотр</h2>
                  <Badge variant="outline">{activeFile.preview_pages} стр.</Badge>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => onOpenPdfModal(activeFile)}
                >
                  <ExternalLink size={14} />
                  Открыть на весь экран (PDF)
                </Button>
              </div>
              <div className="isolate relative z-0 mt-3 space-y-3">
                {Array.from({ length: activeFile.preview_pages ?? 0 }, (_, idx) => {
                  const pageNum = idx + 1;
                  return (
                    <img
                      key={pageNum}
                      src={getMaterialFilePreviewUrl(materialId, activeFile.id, pageNum)}
                      alt={`${materialTitle} — страница ${pageNum}`}
                      loading={pageNum === 1 ? "eager" : "lazy"}
                      className="block h-auto w-full rounded-[2px] border border-line bg-white"
                    />
                  );
                })}
              </div>
            </div>
          )}

          {activeMode === "pdf_modal" && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-ink">Просмотр PDF</h2>
                <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                  Для этого файла ещё нет картинок предпросмотра — откройте его во встроенном
                  просмотрщике или скачайте оригинал.
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <Button type="button" size="sm" onClick={() => onOpenPdfModal(activeFile)}>
                  <FileText size={14} />
                  Читать PDF здесь
                </Button>
                <Button asChild variant="outline" size="sm">
                  <a href={getDownloadUrl(activeFile.url, true)}>
                    <Download size={14} />
                    Скачать
                  </a>
                </Button>
              </div>
            </div>
          )}

          {activeMode === "image" && (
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

          {canInlinePreview && isInlineDocumentMode(activeMode) && (
            <div>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-2">
                  <h2 className="shrink-0 whitespace-nowrap text-sm font-semibold text-ink">
                    Быстрый просмотр
                  </h2>
                  <span className="truncate font-mono text-[11px] text-ink-dim">
                    {displayFileName(activeFile)}
                  </span>
                </div>
                <Button asChild variant="outline" size="xs">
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
                  <Button asChild size="sm">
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
                  />
                </Suspense>
              )}
            </div>
          )}

          {activeMode === "unsupported" && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0 text-xs text-ink-muted">
                <p className="font-semibold text-ink">
                  Формат {activeFormat} — только скачивание
                </p>
                <p className="mt-0.5">
                  Встроенный предпросмотр для этого формата не поддерживается — скачайте оригинал.
                </p>
              </div>
              <Button asChild size="sm">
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
          const fmt = getFormatLabel(displayFileName(file), file.mime_type, file.ext);
          const labelName = displayFileName(file);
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
                  <FileText size={16} />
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

              <div className="flex flex-wrap gap-2">
                {isPdf ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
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
                    onClick={() => {
                      setSelectedId(file.id);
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
                ) : (
                  <Button asChild variant="outline" size="sm">
                    <a
                      href={getDownloadUrl(file.url, false)}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <ExternalLink size={13} />
                      Открыть ({fmt})
                    </a>
                  </Button>
                )}
                <Button asChild size="sm">
                  <a href={downloadHref}>
                    <Download size={13} />
                    Скачать
                  </a>
                </Button>
              </div>
            </li>
          );
        })}
      </ul>

      {hasAnyPdf && (
        <p className="mt-3 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
          «Открыть (PDF)» запускает встроенный просмотрщик, «Скачать» отдаёт файл вложением
        </p>
      )}
    </>
  );
}
