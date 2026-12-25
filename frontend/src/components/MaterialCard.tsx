import { Link } from "react-router-dom";
import { ArrowUpRight, Download, FileText, Image as ImageIcon, ScanLine, ThumbsUp } from "lucide-react";
import type { MaterialCardItem } from "../api";
import {
  cleanMetaText,
  formatDiscipline,
  formatMaterialDescription,
  materialStatusMeta,
  materialTypeMeta,
} from "../lib/labels";
import FavoriteStar from "./FavoriteStar";

/** Единая карточка материала для главной, ИИ-виджета, `/library` и карточки преподавателя. */
export default function MaterialCard({ item }: { item: MaterialCardItem }) {
  const type = materialTypeMeta(item.type);
  const status = materialStatusMeta(item.status);
  const discipline = formatDiscipline(item.discipline);
  const description = formatMaterialDescription(item.description);
  // L-5: плейсхолдеры (`[пусто]`) в карточку не попадают.
  const institute = cleanMetaText(item.institute);
  const teacher = cleanMetaText(item.teacher);
  const downloads = item.downloads ?? 0;
  const score = item.score ?? 0;
  const showStatus = status !== null && item.status !== "ready";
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

  return (
    <div className="tech-card group relative flex min-w-0 max-w-full items-start gap-4 overflow-hidden p-4">
      <Link
        to={`/m/${item.id}`}
        aria-label={`Открыть материал «${item.title}»`}
        className="absolute inset-0 rounded-[3px]"
      />
      <span className="grid h-11 w-11 shrink-0 place-items-center border border-mai/30 bg-[#0B172B] text-cyan transition-colors group-hover:border-cyan/60">
        <FileText size={18} />
      </span>

      <span className="min-w-0 flex-1">
        <span className="flex items-start justify-between gap-3">
          <span className="line-clamp-2 break-words text-sm font-semibold leading-snug text-ink">
            {item.title || "Без названия"}
          </span>
          <span className="flex shrink-0 items-center gap-1.5">
            <span className="relative z-10">
              <FavoriteStar
                entityType="material"
                entityId={item.id}
                label={item.title}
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

        {/* Бюджет бейджей: ФОТО · N стр., тип, предмет, преподаватель (без визуального шума) */}
        <span className="mt-3 flex flex-wrap items-center gap-1.5">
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
          {showStatus && status && <span className={`tech-badge ${status.badge}`}>{status.label}</span>}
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

