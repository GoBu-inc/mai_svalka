import { useEffect, useState } from "react";
import { AlertCircle, Download, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  getPreviewByteLimit,
  parseCodeTextPreview,
  parseDocxPreview,
  parseIpynbPreview,
  parsePptxPreview,
  type InlineDocumentMode,
  type ParsedPreviewResult,
} from "@/lib/filePreview";
import { parsePreviewHttpError, toRussianErrorMessage } from "@/lib/errorMessages";
import { isAbortError } from "@/api";
import CodeTextView from "./CodeTextView";
import IpynbView from "./IpynbView";
import MarkdownDocView from "./MarkdownDocView";
import OfficeDocView from "./OfficeDocView";

interface DocumentPreviewLazyProps {
  fileUrl: string;
  downloadUrl: string;
  mode: InlineDocumentMode;
  sizeBytes: number;
  formatLabel: string;
  isMarkdown?: boolean;
}

class PreviewHttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** Читает тело ответа потоково с жёстким лимитом байт (защита памяти браузера). */
async function readBoundedResponse(
  response: Response,
  limitBytes: number,
  signal: AbortSignal,
): Promise<{ ok: true; bytes: Uint8Array } | { ok: false; message: string }> {
  const headerLen = Number(response.headers.get("Content-Length") ?? "0");
  if (Number.isFinite(headerLen) && headerLen > limitBytes) {
    return {
      ok: false,
      message: "Файл слишком большой для встроенного просмотра — скачайте оригинал.",
    };
  }

  if (!response.body) {
    const buf = await response.arrayBuffer();
    if (buf.byteLength > limitBytes) {
      return {
        ok: false,
        message: "Файл слишком большой для встроенного просмотра — скачайте оригинал.",
      };
    }
    return { ok: true, bytes: new Uint8Array(buf) };
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;

  try {
    for (;;) {
      if (signal.aborted) {
        await reader.cancel();
        throw new DOMException("Aborted", "AbortError");
      }
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > limitBytes) {
        await reader.cancel();
        return {
          ok: false,
          message: "Файл слишком большой для встроенного просмотра — скачайте оригинал.",
        };
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, bytes: merged };
}

/**
 * Lazy-загружаемый просмотрщик не-PDF документов (код/текст, .ipynb, .docx, .pptx).
 * Выносится Vite в отдельный чанк вместе с fflate и парсерами.
 */
export default function DocumentPreviewLazy({
  fileUrl,
  downloadUrl,
  mode,
  sizeBytes,
  formatLabel,
  isMarkdown = false,
}: DocumentPreviewLazyProps) {
  const [loading, setLoading] = useState(true);
  const [result, setResult] = useState<ParsedPreviewResult | null>(null);
  const [networkError, setNetworkError] = useState<{ message: string; status: number | null } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const limitBytes = getPreviewByteLimit(mode);

  useEffect(() => {
    if (sizeBytes > limitBytes) {
      setLoading(false);
      setNetworkError(null);
      setResult({
        ok: false,
        reason: "too_large",
        message: "Файл слишком большой для встроенного просмотра — скачайте оригинал.",
      });
      return;
    }

    const controller = new AbortController();
    setLoading(true);
    setNetworkError(null);
    setResult(null);

    fetch(fileUrl, {
      credentials: "same-origin",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          const rawBody = await response.text().catch(() => "");
          throw new PreviewHttpError(
            response.status,
            parsePreviewHttpError(response.status, rawBody),
          );
        }
        const bounded = await readBoundedResponse(response, limitBytes, controller.signal);
        if (controller.signal.aborted) return;
        if (!bounded.ok) {
          setResult({ ok: false, reason: "too_large", message: bounded.message });
          return;
        }

        let parsed: ParsedPreviewResult;
        if (mode === "code_text") {
          parsed = parseCodeTextPreview(bounded.bytes, { maxBytes: limitBytes });
        } else if (mode === "ipynb") {
          parsed = parseIpynbPreview(bounded.bytes, { maxBytes: limitBytes });
        } else if (mode === "docx") {
          parsed = parseDocxPreview(bounded.bytes, { maxBytes: limitBytes });
        } else {
          parsed = parsePptxPreview(bounded.bytes, { maxBytes: limitBytes });
        }

        if (!controller.signal.aborted) {
          setResult(parsed);
        }
      })
      .catch((err) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        if (err instanceof PreviewHttpError) {
          setNetworkError({ message: err.message, status: err.status });
          return;
        }
        setNetworkError({
          message: toRussianErrorMessage(err, "preview"),
          status: null,
        });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [fileUrl, mode, sizeBytes, limitBytes, reloadKey]);

  if (loading) {
    return (
      <div className="space-y-2.5 py-6 text-center" aria-busy="true" aria-live="polite">
        <p className="font-mono text-xs uppercase tracking-[0.1em] text-cyan">
          Загружаю и разбираю {formatLabel}…
        </p>
        <div className="mx-auto h-1.5 w-48 overflow-hidden rounded-full bg-surface">
          <div className="h-full w-1/2 animate-pulse bg-mai" />
        </div>
      </div>
    );
  }

  if (networkError) {
    const isTakedown451 = networkError.status === 451;
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[2px] border border-signal-red/40 bg-signal-red/5 p-4 text-xs">
        <div className="flex items-start gap-2 text-signal-red">
          <AlertCircle size={15} className="mt-0.5 shrink-0" />
          <span>{networkError.message}</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {!isTakedown451 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="min-h-[36px]"
              onClick={() => setReloadKey((prev) => prev + 1)}
            >
              <RefreshCw size={12} />
              Повторить
            </Button>
          )}
          {!isTakedown451 && (
            <Button asChild size="sm" className="min-h-[36px]">
              <a href={downloadUrl}>
                <Download size={12} />
                Скачать оригинал
              </a>
            </Button>
          )}
        </div>
      </div>
    );
  }

  if (!result) return null;

  if (!result.ok) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[2px] border border-line bg-surface p-4 text-xs text-ink-muted">
        <p>{result.message}</p>
        <Button asChild size="sm" className="min-h-[36px]">
          <a href={downloadUrl}>
            <Download size={12} />
            Скачать оригинал
          </a>
        </Button>
      </div>
    );
  }

  if (result.kind === "code_text") {
    const renderAsMarkdown = isMarkdown || formatLabel === "MD" || formatLabel === "MARKDOWN";
    if (renderAsMarkdown) {
      return (
        <MarkdownDocView data={result} formatLabel={formatLabel} downloadUrl={downloadUrl} />
      );
    }
    return (
      <CodeTextView data={result} formatLabel={formatLabel} downloadUrl={downloadUrl} />
    );
  }

  if (result.kind === "ipynb") {
    return <IpynbView data={result} downloadUrl={downloadUrl} />;
  }

  return <OfficeDocView data={result} downloadUrl={downloadUrl} />;
}
