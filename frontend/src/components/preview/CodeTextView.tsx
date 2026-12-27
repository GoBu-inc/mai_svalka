import { useEffect, useRef, useState } from "react";
import { Check, Copy, Download, WrapText } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useToast } from "@/components/ToastProvider";
import { copyTextWithFallback } from "@/lib/clipboard";
import { pluralRu } from "@/lib/labels";
import type { CodeTextPreviewData } from "@/lib/filePreview";

interface CodeTextViewProps {
  data: CodeTextPreviewData;
  formatLabel: string;
  downloadUrl: string;
}

/** Просмотрщик текстовых файлов, исходного кода, Markdown и LaTeX. */
export default function CodeTextView({
  data,
  formatLabel,
  downloadUrl,
}: CodeTextViewProps) {
  const toast = useToast();
  const [wrap, setWrap] = useState(true);
  const [copied, setCopied] = useState(false);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async () => {
    const ok = await copyTextWithFallback(data.fullText);
    if (!ok) {
      toast.error("Не удалось скопировать текст");
      return;
    }
    setCopied(true);
    toast.success("Текст скопирован в буфер обмена");
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 1800);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="default">{formatLabel}</Badge>
          <Badge variant="outline">
            {data.encoding === "windows-1251" ? "Windows-1251" : "UTF-8"}
          </Badge>
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            {data.truncated
              ? `Показано ${data.lines.length} из ${data.totalLines} строк`
              : `${data.totalLines} ${pluralRu(data.totalLines, "строка", "строки", "строк")}`}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant={wrap ? "secondary" : "outline"}
                size="sm"
                aria-pressed={wrap}
                onClick={() => setWrap((prev) => !prev)}
                className={`min-h-[36px] ${wrap ? "border-mai/50 text-cyan" : ""}`}
              >
                <WrapText size={13} />
                Перенос строк
              </Button>
            </TooltipTrigger>
            <TooltipContent>Переключить перенос длинных строк</TooltipContent>
          </Tooltip>

          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void handleCopy()}
            className="min-h-[36px]"
          >
            {copied ? <Check size={13} className="text-signal-emerald" /> : <Copy size={13} />}
            {copied ? "Скопировано" : "Копировать"}
          </Button>
        </div>
      </div>

      <div className="max-h-[560px] overflow-auto rounded-[2px] border border-line bg-[#060C16]">
        <table
          className={`border-collapse font-mono text-xs leading-relaxed ${
            wrap ? "w-full table-fixed" : "w-max min-w-full"
          }`}
        >
          <colgroup>
            <col className="w-11" />
            <col />
          </colgroup>
          <tbody>
            {data.lines.map((line, index) => (
              <tr key={index} className="hover:bg-surface/70">
                <td className="w-11 select-none border-r border-line/60 px-2.5 py-0.5 text-right align-top text-[11px] tabular-nums text-ink-dim">
                  {index + 1}
                </td>
                <td
                  className={`px-3 py-0.5 align-top text-ink ${
                    wrap ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "whitespace-pre"
                  }`}
                >
                  {line || " "}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {data.truncated && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[2px] border border-signal-amber/35 bg-signal-amber/5 px-3 py-2 text-xs text-ink-muted">
          <span>
            Показана часть файла ({data.lines.length} из {data.totalLines} строк), чтобы не
            перегружать браузер.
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
