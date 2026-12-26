import { Download } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { pluralRu } from "@/lib/labels";
import type { DocxPreviewData, PptxPreviewData } from "@/lib/filePreview";

interface OfficeDocViewProps {
  data: DocxPreviewData | PptxPreviewData;
  downloadUrl: string;
}

/** Безопасный просмотрщик .docx (заголовки, параграфы, таблицы) и .pptx (слайды). */
export default function OfficeDocView({ data, downloadUrl }: OfficeDocViewProps) {
  if (data.kind === "docx") {
    return (
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="default">DOCX</Badge>
            <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              {data.truncated
                ? `Показано ${data.blocks.length} из ${data.totalBlocks} блоков`
                : `${data.totalBlocks} ${pluralRu(data.totalBlocks, "блок", "блока", "блоков")} текста`}
            </span>
          </div>
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            Текстовый режим (без картинок)
          </span>
        </div>

        <div className="max-h-[600px] space-y-3 overflow-y-auto rounded-[2px] border border-line bg-[#060C16] p-4 sm:p-5">
          {data.blocks.map((block, idx) => {
            if (block.kind === "heading") {
              const cls =
                block.level === 1
                  ? "text-lg font-bold text-ink pt-2"
                  : block.level === 2
                    ? "text-base font-bold text-ink pt-1.5"
                    : "text-sm font-semibold text-cyan pt-1";
              return (
                <p key={idx} className={cls}>
                  {block.text}
                </p>
              );
            }

            if (block.kind === "table") {
              return (
                <div key={idx} className="overflow-x-auto rounded-[2px] border border-line">
                  <table className="w-full border-collapse text-left text-xs">
                    <tbody>
                      {block.rows.map((row, rowIdx) => (
                        <tr
                          key={rowIdx}
                          className={rowIdx === 0 ? "bg-surface-2 font-semibold text-ink" : "border-t border-line/70 text-ink-muted"}
                        >
                          {row.map((cell, cellIdx) => (
                            <td
                              key={cellIdx}
                              className="whitespace-pre-wrap break-words border-r border-line/60 px-2.5 py-1.5 align-top last:border-r-0"
                            >
                              {cell || "—"}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              );
            }

            return (
              <p
                key={idx}
                className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink-muted"
              >
                {block.text}
              </p>
            );
          })}
        </div>

        {data.truncated && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-signal-amber/35 bg-signal-amber/5 px-3 py-2 text-xs text-ink-muted">
            <span>
              Показаны первые {data.blocks.length} из {data.totalBlocks} фрагментов документа.
            </span>
            <Button asChild size="xs">
              <a href={downloadUrl}>
                <Download size={12} />
                Скачать полностью
              </a>
            </Button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="default">PPTX</Badge>
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {data.truncated
              ? `Показано ${data.slides.length} из ${data.totalSlides} слайдов`
              : `${data.totalSlides} ${pluralRu(data.totalSlides, "слайд", "слайда", "слайдов")}`}
          </span>
        </div>
        <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
          Конспект слайдов
        </span>
      </div>

      <div className="max-h-[600px] space-y-3 overflow-y-auto pr-1">
        {data.slides.map((slide) => (
          <article
            key={slide.number}
            className="rounded-[2px] border border-line bg-[#060C16] p-4"
          >
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <Badge variant="default">Слайд {slide.number}</Badge>
              {slide.title && (
                <h3 className="text-sm font-semibold text-ink">{slide.title}</h3>
              )}
            </div>
            {slide.paragraphs.length > 0 ? (
              <div className="space-y-1.5 text-sm leading-relaxed text-ink-muted">
                {slide.paragraphs.map((para, pIdx) => (
                  <p key={pIdx} className="whitespace-pre-wrap break-words">
                    {para}
                  </p>
                ))}
              </div>
            ) : !slide.title ? (
              <p className="text-xs text-ink-dim">
                Текста на слайде нет (возможно, графика или схема).
              </p>
            ) : null}
          </article>
        ))}
      </div>

      {data.truncated && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-signal-amber/35 bg-signal-amber/5 px-3 py-2 text-xs text-ink-muted">
          <span>
            Показаны первые {data.slides.length} из {data.totalSlides} слайдов презентации.
          </span>
          <Button asChild size="xs">
            <a href={downloadUrl}>
              <Download size={12} />
              Скачать полностью
            </a>
          </Button>
        </div>
      )}
    </div>
  );
}
