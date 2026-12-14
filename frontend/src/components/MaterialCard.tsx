import { Link } from "react-router-dom";
import { ArrowUpRight, Download, FileText, Image as ImageIcon, ScanLine } from "lucide-react";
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
  const showStatus = status !== null && item.status !== "ready";
  // L-7: `ready` без чанков — это скан без текстового слоя (в RAG не попал).
  const scanNoText =
    item.status === "ready" && typeof item.chunk_count === "number" && item.chunk_count === 0;
  // Фаза 13: фото-конспект/скан — понятная маркировка рядом с типом.
  const isPhoto = (item.tags ?? []).includes("photo-material");
  // Число страниц из тега `photo-pages-N` (слой 2/3: фото → один PDF).
  const photoPages = (item.tags ?? [])
    .map((tag) => /^photo-pages-(\d+)$/.exec(tag)?.[1])
    .find((value) => Boolean(value));

  return (
    <div className="tech-card group relative flex items-start gap-4 p-4">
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
          <span className="line-clamp-2 text-sm font-semibold leading-snug text-ink">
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

        {(institute || item.course || downloads > 0) && (
          <span className="mt-1.5 flex flex-wrap items-center gap-x-2 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {institute && (
              <span className="max-w-[14rem] truncate normal-case" title={institute}>
                {institute}
              </span>
            )}
            {item.course ? <span>Курс {item.course}</span> : null}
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
          {isPhoto && (
            <span
              className="tech-badge border-cyan/30 bg-cyan/10 text-cyan"
              title="Фотоматериал: страницы склеены в один PDF, текст распознан автоматически"
            >
              <ImageIcon size={11} />
              {photoPages ? `ФОТО · ${photoPages} стр.` : "ФОТО"}
            </span>
          )}
          <span className={`tech-badge ${type.badge}`}>{type.label}</span>
          {discipline && (
            <span className="tech-badge max-w-[16rem] truncate border-line bg-surface-2 text-ink-muted">
              {discipline}
            </span>
          )}
          {teacher && (
            <span
              className="tech-badge max-w-[16rem] truncate border-line text-ink-dim"
              title={teacher}
            >
              <span className="truncate normal-case">{teacher}</span>
            </span>
          )}
          {showStatus && status && <span className={`tech-badge ${status.badge}`}>{status.label}</span>}
          {scanNoText && (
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

