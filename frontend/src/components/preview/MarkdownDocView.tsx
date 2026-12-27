import { Fragment, useMemo, useState } from "react";
import { BookOpen, Code2, Download } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { parseSafeMarkdownBlocks, type CodeTextPreviewData, type MarkdownBlock } from "@/lib/filePreview";
import { pluralRu } from "@/lib/labels";
import { isSafeHttpUrl } from "@/lib/urlSafety";
import CodeTextView from "./CodeTextView";

interface MarkdownDocViewProps {
  data: CodeTextPreviewData;
  formatLabel: string;
  downloadUrl: string;
}

const INLINE_TOKEN_RE = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]]+\]\([^)\s]+\)|\*[^*\n]+\*)/g;

/** Автономный безопасный inline-рендерер Markdown без сырого HTML. */
function InlineMarkdown({ text }: { text: string }) {
  const parts = text.split(INLINE_TOKEN_RE).filter((part) => part !== "");
  return (
    <>
      {parts.map((part, idx) => {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          return <strong key={idx} className="font-semibold text-ink">{part.slice(2, -2)}</strong>;
        }
        if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
          return (
            <code key={idx} className="rounded-[2px] border border-line bg-surface-2 px-1 py-0.5 font-mono text-[12px] text-cyan">
              {part.slice(1, -1)}
            </code>
          );
        }
        if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
          return <em key={idx} className="italic text-slate-200">{part.slice(1, -1)}</em>;
        }
        const linkMatch = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(part);
        if (linkMatch) {
          const [, label, href] = linkMatch;
          return isSafeHttpUrl(href) ? (
            <a key={idx} href={href} target="_blank" rel="noopener noreferrer" className="text-cyan underline underline-offset-2 hover:text-ink">
              {label}
            </a>
          ) : (
            <span key={idx}>{label}</span>
          );
        }
        return <Fragment key={idx}>{part}</Fragment>;
      })}
    </>
  );
}

const HEADING_CLASSES: Record<1 | 2 | 3 | 4, string> = {
  1: "border-b border-line/60 pb-1.5 text-lg font-bold text-ink",
  2: "pt-2 text-base font-bold text-ink",
  3: "pt-1.5 text-sm font-semibold text-cyan",
  4: "pt-1 text-sm font-semibold text-ink",
};

function renderMarkdownBlock(block: MarkdownBlock, idx: number) {
  if (block.kind === "heading") {
    return <p key={idx} className={HEADING_CLASSES[block.level]}><InlineMarkdown text={block.text} /></p>;
  }
  if (block.kind === "code") {
    return (
      <pre key={idx} className="overflow-x-auto rounded-[2px] border border-line bg-canvas p-3 font-mono text-xs leading-relaxed text-slate-200">
        <code>{block.code}</code>
      </pre>
    );
  }
  if (block.kind === "hr") return <hr key={idx} className="my-3 border-line" />;
  if (block.kind === "quote") {
    return (
      <blockquote key={idx} className="whitespace-pre-wrap border-l-2 border-cyan/50 bg-surface/50 px-3 py-2 text-sm italic leading-relaxed text-ink-muted">
        <InlineMarkdown text={block.text} />
      </blockquote>
    );
  }
  if (block.kind === "table") {
    return (
      <div key={idx} className="overflow-x-auto rounded-[2px] border border-line">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="bg-surface-2 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan">
            <tr>
              {block.headers.map((header, hi) => (
                <th key={hi} className="border-b border-line px-3 py-2 font-medium"><InlineMarkdown text={header} /></th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.rows.map((row, ri) => (
              <tr key={ri} className="border-t border-line/60 odd:bg-canvas/40">
                {row.map((cell, ci) => (
                  <td key={ci} className="px-3 py-2 text-ink-muted"><InlineMarkdown text={cell} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (block.kind === "list") {
    const ListTag = block.ordered ? "ol" : "ul";
    const listClass = block.ordered
      ? "list-decimal space-y-1 pl-5 text-sm text-ink-muted marker:text-cyan"
      : "list-disc space-y-1 pl-5 text-sm text-ink-muted marker:text-cyan";
    return (
      <ListTag key={idx} className={listClass}>
        {block.items.map((item, itemIdx) => <li key={itemIdx}><InlineMarkdown text={item} /></li>)}
      </ListTag>
    );
  }
  return (
    <p key={idx} className="whitespace-pre-wrap [overflow-wrap:anywhere] text-sm leading-relaxed text-ink-muted">
      <InlineMarkdown text={block.text} />
    </p>
  );
}

/** Безопасный просмотрщик Markdown: по умолчанию режим чтения, переключается на исходник. */
export default function MarkdownDocView({ data, formatLabel, downloadUrl }: MarkdownDocViewProps) {
  const [viewMode, setViewMode] = useState<"read" | "source">("read");
  const blocks = useMemo(() => parseSafeMarkdownBlocks(data.fullText), [data.fullText]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="default">{formatLabel}</Badge>
          <Badge variant="outline">{data.encoding === "windows-1251" ? "Windows-1251" : "UTF-8"}</Badge>
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {data.truncated
              ? `Показано ${data.lines.length} из ${data.totalLines} строк`
              : `${data.totalLines} ${pluralRu(data.totalLines, "строка", "строки", "строк")}`}
          </span>
        </div>
        <div className="flex items-center gap-1.5" role="group" aria-label="Режим просмотра Markdown">
          <Button
            type="button"
            variant={viewMode === "read" ? "secondary" : "outline"}
            size="sm"
            aria-pressed={viewMode === "read"}
            onClick={() => setViewMode("read")}
            className={`min-h-[36px] ${viewMode === "read" ? "border-mai/50 text-cyan" : ""}`}
          >
            <BookOpen size={13} />Читать
          </Button>
          <Button
            type="button"
            variant={viewMode === "source" ? "secondary" : "outline"}
            size="sm"
            aria-pressed={viewMode === "source"}
            onClick={() => setViewMode("source")}
            className={`min-h-[36px] ${viewMode === "source" ? "border-mai/50 text-cyan" : ""}`}
          >
            <Code2 size={13} />Исходник
          </Button>
        </div>
      </div>

      {viewMode === "source" ? (
        <CodeTextView data={data} formatLabel={formatLabel} downloadUrl={downloadUrl} />
      ) : (
        <div className="max-h-[600px] space-y-3 overflow-y-auto rounded-[2px] border border-line bg-[#060C16] p-4 sm:p-5">
          {blocks.length > 0
            ? blocks.map((block, idx) => renderMarkdownBlock(block, idx))
            : <p className="text-xs text-ink-dim">Документ не содержит отображаемого текста.</p>}
        </div>
      )}

      {viewMode === "read" && data.truncated && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-signal-amber/35 bg-signal-amber/5 px-3 py-2 text-xs text-ink-muted">
          <span>Показана часть файла ({data.lines.length} из {data.totalLines} строк).</span>
          <Button asChild size="sm" className="min-h-[36px]">
            <a href={downloadUrl}><Download size={12} />Скачать полностью</a>
          </Button>
        </div>
      )}
    </div>
  );
}
