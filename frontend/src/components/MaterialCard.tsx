import { Link } from "react-router-dom";
import {
  ArrowUpRight,
  Download,
  FileCode,
  FileText,
  FolderOpen,
  Image as ImageIcon,
  ScanLine,
  ThumbsUp,
} from "lucide-react";
import type { MaterialCardItem } from "../api";
import {
  cleanMaterialTitle,
  cleanMetaText,
  formatCount,
  formatDiscipline,
  formatMaterialDescription,
  materialTypeMeta,
} from "../lib/labels";
import {
  detectPreviewMode,
  getCodeLanguageLabel,
  isCodeExtension,
} from "../lib/previewDetect";
import FavoriteStar from "./FavoriteStar";

/** Единая карточка материала для главной, ИИ-виджета, `/library` и карточки преподавателя. */
export default function MaterialCard({ item }: { item: MaterialCardItem }) {
  const displayTitle = cleanMaterialTitle(item.title);
  const type = materialTypeMeta(item.type);
  const discipline = formatDiscipline(item.discipline);
  const description = formatMaterialDescription(item.description);
  // L-5: плейсхолдеры (`[пусто]`) в карточку не попадают.
  const institute = cleanMetaText(item.institute);
  const teacher = cleanMetaText(item.teacher);
  const downloads = item.downloads ?? 0;
  const score = item.score ?? 0;
  // W2-03: бейдж «Скан без текста» только для сканов/фото/ocr_empty с 0 чанков.
  const scanNoText =
    item.status === "ready" && typeof item.chunk_count === "number" && item.chunk_count === 0;
  const isPhoto =
    item.source_kind === "photo" || (item.tags ?? []).includes("photo-material");
  const isScan =
    item.source_kind === "scan" || (item.tags ?? []).includes("scan-material");
  const isHandwritten = item.source_kind === "handwritten";
  const showScanNoText =
    scanNoText && (isPhoto || isScan || isHandwritten || item.indexing_notice_code === "ocr_empty");
  const sourceBadgeLabel = isHandwritten
    ? "РУКОПИСЬ"
    : isScan
      ? "СКАН"
      : isPhoto
        ? "ФОТО"
        : null;
  // Число страниц из `page_count`, с fallback на legacy-тег `photo-pages-N`.
  const tagPages = (item.tags ?? [])
    .map((tag) => /^photo-pages-(\d+)$/.exec(tag)?.[1])
    .find((value) => Boolean(value));
  const photoPages =
    item.page_count && item.page_count > 0
      ? String(item.page_count)
      : tagPages ?? null;

  const filesCount = item.files_count ?? 1;
  const isFolder = Boolean(item.is_folder) || filesCount > 1;
  const primaryExt = (item.primary_ext ?? "").trim().replace(/^\./, "").toLowerCase();
  const codeLangLabel = getCodeLanguageLabel(item.code_language, primaryExt || null);
  const isCodeMaterial = Boolean(codeLangLabel) || isCodeExtension(primaryExt);
  const primaryMode = primaryExt ? detectPreviewMode({ ext: primaryExt }) : null;
  const isImagePrimary = isPhoto || isScan || isHandwritten || primaryMode === "image";
  const cardIconKind = isFolder
    ? "folder"
    : isCodeMaterial
      ? "code"
      : isImagePrimary
        ? "image"
        : "document";
  const folderCounterLabel = isFolder
    ? isCodeMaterial
      ? formatCount(filesCount, "файл", "файла", "файлов")
      : formatCount(filesCount, "вариант", "варианта", "вариантов")
    : null;

  return (
    <div className="tech-card group relative flex min-w-0 max-w-full items-start gap-4 overflow-hidden p-4">
      <Link
        to={`/m/${item.id}`}
        aria-label={`Открыть материал «${displayTitle}»`}
        className="absolute inset-0 rounded-[3px]"
      />
      <span
        data-icon-kind={cardIconKind}
        className="grid h-11 w-11 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan transition-colors group-hover:border-cyan/60"
      >
        {cardIconKind === "folder" ? (
          <FolderOpen size={18} />
        ) : cardIconKind === "code" ? (
          <FileCode size={18} />
        ) : cardIconKind === "image" ? (
          <ImageIcon size={18} />
        ) : (
          <FileText size={18} />
        )}
      </span>

      <span className="min-w-0 flex-1">
        <span className="flex items-start justify-between gap-3">
          <span className="line-clamp-2 break-words text-sm font-semibold leading-snug text-ink">
            {displayTitle}
          </span>
          <span className="flex shrink-0 items-center gap-1.5">
            <span className="relative z-10">
              <FavoriteStar
                entityType="material"
                entityId={item.id}
                label={displayTitle}
                size={13}
              />
            </span>
            <ArrowUpRight
              size={16}
              className="mt-0.5 text-ink-dim transition-transform duration-150 group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-cyan"
            />
          </span>
        </span>

        {description && (
          <span className="mt-1 line-clamp-2 block text-xs leading-relaxed text-ink-muted">
            {description}
          </span>
        )}

        {(institute || item.course || downloads > 0 || score !== 0) && (
          <span className="mt-1.5 flex flex-wrap items-center gap-x-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {institute && (
              <span className="max-w-[14rem] truncate normal-case" title={institute}>
                {institute}
              </span>
            )}
            {item.course ? <span>Курс {item.course}</span> : null}
            {score !== 0 ? (
              <span
                className={`inline-flex items-center gap-1 ${
                  score > 0 ? "text-signal-emerald" : "text-signal-red"
                }`}
                title={`Рейтинг: ${score}`}
              >
                <ThumbsUp size={10} />
                {score > 0 ? `+${score}` : score}
              </span>
            ) : null}
            {downloads > 0 ? (
              <span className="inline-flex items-center gap-1">
                <Download size={10} />
                {downloads}
              </span>
            ) : null}
          </span>
        )}

        {/* Бюджет бейджей: папка, язык кода, ФОТО, тип, предмет, семестр, преподаватель */}
        <span className="mt-3 flex flex-wrap items-center gap-1.5">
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
          {sourceBadgeLabel && (
            <span
              className="tech-badge border-cyan/30 bg-cyan/10 text-cyan"
              title="Оцифрованный материал: страницы склеены в один PDF, текст распознан автоматически"
            >
              <ImageIcon size={11} />
              {photoPages ? `${sourceBadgeLabel} · ${photoPages} стр.` : sourceBadgeLabel}
            </span>
          )}
          <span className={`tech-badge ${type.badge}`}>{type.label}</span>
          {item.semester && item.semester > 0 ? (
            <span className="tech-badge border-line bg-surface-2 text-ink-dim">
              {item.semester} сем.
            </span>
          ) : null}
          {discipline && (
            <span
              className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted sm:max-w-[16rem]"
              title={discipline}
            >
              <span className="min-w-0 truncate">{discipline}</span>
            </span>
          )}
          {teacher && (
            <span
              className="tech-badge min-w-0 max-w-full border-line text-ink-dim sm:max-w-[16rem]"
              title={teacher}
            >
              <span className="min-w-0 truncate normal-case">{teacher}</span>
            </span>
          )}
          {showScanNoText && (
            <span
              className="tech-badge border-slate-500/40 bg-slate-500/10 text-slate-400"
              title="Рукописный или графический скан, текст не распознан"
            >
              <ScanLine size={11} />
              Скан без текста
            </span>
          )}
        </span>
      </span>
    </div>
  );
}

