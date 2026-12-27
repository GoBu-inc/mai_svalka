import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Check, Copy, Download } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ToastProvider";
import { copyTextWithFallback } from "@/lib/clipboard";
import { pluralRu } from "@/lib/labels";
import type { IpynbCell, IpynbOutput, IpynbPreviewData, MarkdownBlock } from "@/lib/filePreview";

interface IpynbViewProps {
  data: IpynbPreviewData;
  downloadUrl: string;
}

function MarkdownBlocksView({ blocks }: { blocks: MarkdownBlock[] }) {
  return (
    <div className="space-y-2 text-sm leading-relaxed text-ink-muted">
      {blocks.map((block, idx) => {
        if (block.kind === "heading") {
          const sizeClass =
            block.level === 1
              ? "text-base font-bold text-ink"
              : block.level === 2
                ? "text-sm font-bold text-ink"
                : "text-sm font-semibold text-ink";
          return (
            <p key={idx} className={sizeClass}>
              {block.text}
            </p>
          );
        }
        if (block.kind === "code") {
          return (
            <pre
              key={idx}
              className="overflow-x-auto rounded-[2px] border border-line bg-[#060C16] p-3 font-mono text-xs text-ink"
            >
              <code>{block.code}</code>
            </pre>
          );
        }
        if (block.kind === "hr") {
          return <hr key={idx} className="my-2 border-line" />;
        }
        if (block.kind === "quote") {
          return (
            <blockquote
              key={idx}
              className="border-l-2 border-cyan/50 bg-surface-2/60 px-3 py-1.5 italic text-ink-muted whitespace-pre-wrap"
            >
              {block.text}
            </blockquote>
          );
        }
        if (block.kind === "table") {
          return (
            <div key={idx} className="overflow-x-auto rounded-[2px] border border-line">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="bg-surface-2 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan">
                  <tr>
                    {block.headers.map((h, hi) => (
                      <th key={hi} className="border-b border-line px-2.5 py-1.5 font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {block.rows.map((row, ri) => (
                    <tr key={ri} className="border-t border-line/60">
                      {row.map((cell, ci) => (
                        <td key={ci} className="px-2.5 py-1.5 text-ink-muted">
                          {cell}
                        </td>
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
          const listCls = block.ordered
            ? "list-decimal space-y-1 pl-5"
            : "list-disc space-y-1 pl-5";
          return (
            <ListTag key={idx} className={listCls}>
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx}>{item}</li>
              ))}
            </ListTag>
          );
        }
        return (
          <p key={idx} className="whitespace-pre-wrap break-words">
            {block.text}
          </p>
        );
      })}
    </div>
  );
}

function OutputBlock({ output }: { output: IpynbOutput }) {
  if (output.kind === "stream") {
    return (
      <pre
        className={`overflow-x-auto whitespace-pre-wrap break-words rounded-[2px] border px-3 py-2 font-mono text-xs ${
          output.name === "stderr"
            ? "border-signal-amber/40 bg-signal-amber/5 text-signal-amber"
            : "border-line bg-canvas/80 text-ink-muted"
        }`}
      >
        {output.text}
      </pre>
    );
  }
  if (output.kind === "text") {
    return (
      <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-[2px] border border-line bg-canvas/80 px-3 py-2 font-mono text-xs text-ink">
        {output.text}
      </pre>
    );
  }
  if (output.kind === "error") {
    return (
      <div className="rounded-[2px] border border-signal-red/40 bg-signal-red/5 p-2.5 font-mono text-xs text-signal-red">
        <p className="flex items-center gap-1.5 font-semibold">
          <AlertTriangle size={13} />
          {output.ename}
          {output.evalue ? `: ${output.evalue}` : ""}
        </p>
        {output.traceback.length > 0 && (
          <pre className="mt-1.5 overflow-x-auto whitespace-pre-wrap break-words text-[11px] text-signal-red/85">
            {output.traceback.join("\n")}
          </pre>
        )}
      </div>
    );
  }
  return (
    <p className="font-mono text-[11px] text-ink-dim">
      [{output.label}]
    </p>
  );
}

function NotebookCellCard({ cell }: { cell: IpynbCell }) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopyCode = async () => {
    const ok = await copyTextWithFallback(cell.source);
    if (!ok) {
      toast.error("Не удалось скопировать код");
      return;
    }
    setCopied(true);
    toast.success("Код ячейки скопирован");
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 1600);
  };

  if (cell.cellType === "markdown") {
    return (
      <article className="rounded-[2px] border border-line bg-surface p-3.5">
        <div className="mb-2 flex items-center justify-between gap-2">
          <Badge variant="outline">Markdown #{cell.index}</Badge>
        </div>
        {cell.markdownBlocks.length > 0 ? (
          <MarkdownBlocksView blocks={cell.markdownBlocks} />
        ) : (
          <p className="text-xs text-ink-dim">Пустая markdown-ячейка</p>
        )}
      </article>
    );
  }

  if (cell.cellType === "code") {
    const execLabel = cell.executionCount !== null ? `In [${cell.executionCount}]` : "In [ ]";
    return (
      <article className="rounded-[2px] border border-line bg-[#060C16] p-3.5">
        <div className="mb-2 flex items-center justify-between gap-2">
          <span className="font-mono text-[11px] font-semibold text-cyan">{execLabel}</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => void handleCopyCode()}
            className="min-h-[36px] px-2.5 text-xs"
          >
            {copied ? <Check size={12} className="text-signal-emerald" /> : <Copy size={12} />}
            {copied ? "Скопировано" : "Копировать"}
          </Button>
        </div>

        <pre className="overflow-x-auto whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-ink">
          <code>{cell.source || " "}</code>
        </pre>

        {cell.outputs.length > 0 && (
          <div className="mt-3 space-y-2 border-t border-line pt-2.5">
            <span className="block font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              Вывод
            </span>
            {cell.outputs.map((output, idx) => (
              <OutputBlock key={idx} output={output} />
            ))}
          </div>
        )}
      </article>
    );
  }

  return (
    <article className="rounded-[2px] border border-line bg-surface p-3">
      <Badge variant="outline">Raw #{cell.index}</Badge>
      <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-words font-mono text-xs text-ink-muted">
        {cell.source}
      </pre>
    </article>
  );
}

/** Безопасный просмотрщик Jupyter Notebook (.ipynb) без сырого HTML. */
export default function IpynbView({ data, downloadUrl }: IpynbViewProps) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="default">Jupyter Notebook</Badge>
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {data.truncated
              ? `Показано ${data.cells.length} из ${data.totalCells} ячеек`
              : `${data.totalCells} ${pluralRu(data.totalCells, "ячейка", "ячейки", "ячеек")}`}
          </span>
        </div>
      </div>

      <div className="max-h-[600px] space-y-3 overflow-y-auto pr-1">
        {data.cells.map((cell) => (
          <NotebookCellCard key={cell.index} cell={cell} />
        ))}
      </div>

      {data.truncated && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-signal-amber/35 bg-signal-amber/5 px-3 py-2 text-xs text-ink-muted">
          <span>
            Показаны первые {data.cells.length} из {data.totalCells} ячеек ноутбука.
          </span>
          <Button asChild size="sm" className="min-h-[36px]">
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
