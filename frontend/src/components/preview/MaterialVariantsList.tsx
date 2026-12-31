import {
  Download,
  ExternalLink,
  Eye,
  FileCode,
  FileText,
  Image as ImageIcon,
  Lock,
} from "lucide-react";
import { getDownloadUrl, type MaterialFile } from "@/api";
import { formatBytes } from "@/lib/labels";
import {
  detectPreviewMode,
  getCodeLanguageLabel,
  getFormatLabel,
  getPreviewByteLimit,
  isCodeExtension,
  isInlineDocumentMode,
} from "@/lib/previewDetect";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const ALLOWED_SANITIZATION = new Set(["clean", "skipped_official"]);

export const PRIVACY_BLOCKED_TEXT =
  "Файл проходит проверку приватности и временно недоступен для просмотра и скачивания";

export function isPrivacyBlocked(file: MaterialFile): boolean {
  return (
    file.sanitization_status !== undefined &&
    !ALLOWED_SANITIZATION.has(file.sanitization_status)
  );
}

export function sortMaterialFiles(files: MaterialFile[]): MaterialFile[] {
  return [...files].sort(
    (a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0) || a.id - b.id,
  );
}

export function getVariantDisplayTitle(file: MaterialFile): string {
  const variant = (file.variant_label ?? "").trim();
  if (variant) return variant;
  return file.download_filename || file.filename;
}

export function hasReadyWebpPreview(file: MaterialFile): boolean {
  return file.preview_status === "ready" && (file.preview_pages ?? 0) > 0;
}

interface MaterialVariantsListProps {
  files: MaterialFile[];
  activeFileId: number | null;
  isFolder: boolean;
  onSelectFile: (fileId: number) => void;
  onPreviewInline: (file: MaterialFile) => void;
  onOpenPdfModal: (file: MaterialFile) => void;
}

/**
 * Список вариантов/файлов внутри карточки материала или карточки-папки.
 * Отсортирован по `sort_order`, поддерживает переключение активного превью и скачивание.
 */
export default function MaterialVariantsList({
  files,
  activeFileId,
  isFolder,
  onSelectFile,
  onPreviewInline,
  onOpenPdfModal,
}: MaterialVariantsListProps) {
  return (
    <ul className="mt-4 space-y-2.5" data-testid="material-variants-list">
      {files.map((file) => {
        const blocked = isPrivacyBlocked(file);
        const rawName = file.download_filename || file.filename;
        const variantTitle = getVariantDisplayTitle(file);
        const fmt = getFormatLabel(rawName, file.mime_type, file.ext);
        const codeLang = getCodeLanguageLabel(
          file.code_language,
          file.ext ?? rawName,
        );
        const isCode = Boolean(codeLang) || isCodeExtension(file.ext);
        const downloadHref = getDownloadUrl(file.url, true);
        const mode = detectPreviewMode({
          filename: rawName,
          mimeType: file.mime_type,
          ext: file.ext,
          hasWebpPreview: hasReadyWebpPreview(file),
        });
        const isPdf = mode === "pdf_webp" || mode === "pdf_modal";
        const isImage = mode === "image";
        const isInline =
          isInlineDocumentMode(mode) && file.size <= getPreviewByteLimit(mode);
        const isSelected = activeFileId === file.id;

        return (
          <li
            key={file.id}
            data-variant-id={file.id}
            data-sort-order={file.sort_order ?? 0}
            className={`flex flex-wrap items-center justify-between gap-3 rounded-[2px] border p-3.5 transition-colors ${
              isSelected && isFolder
                ? "border-mai/60 bg-surface-2"
                : "border-line bg-surface-2"
            }`}
          >
            <div className="flex min-w-0 flex-1 items-center gap-3">
              <span
                data-variant-icon={
                  blocked ? "locked" : isCode ? "code" : isImage ? "image" : "document"
                }
                className="grid h-9 w-9 shrink-0 place-items-center rounded-[2px] border border-mai/40 bg-[#0B172B] text-cyan"
              >
                {blocked ? (
                  <Lock size={15} />
                ) : isCode ? (
                  <FileCode size={16} />
                ) : isImage ? (
                  <ImageIcon size={16} />
                ) : (
                  <FileText size={16} />
                )}
              </span>
              <div className="min-w-0">
                <p
                  className="truncate text-sm font-medium text-ink"
                  title={rawName}
                >
                  {variantTitle}
                </p>
                <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
                  <Badge variant="default" className="px-1.5 py-0">
                    {fmt}
                  </Badge>
                  {codeLang && codeLang.toUpperCase() !== fmt.toUpperCase() && (
                    <Badge variant="outline" className="px-1.5 py-0 text-violet-300">
                      {codeLang}
                    </Badge>
                  )}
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
                {isFolder && !isSelected && isPdf && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="min-h-[36px]"
                    onClick={() => onSelectFile(file.id)}
                  >
                    <Eye size={13} />
                    Выбрать
                  </Button>
                )}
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
                    onClick={() => onPreviewInline(file)}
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
  );
}
