import { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  Maximize2,
  RotateCw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

// Локальный worker из бандла — без обращений к внешним CDN, совместимо с CSP worker-src 'self' blob:.
pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

interface PdfViewerModalProps {
  title: string;
  fileUrl: string;
  downloadUrl: string;
  onClose: () => void;
}

const MIN_SCALE = 0.5;
const MAX_SCALE = 3.0;
const SCALE_STEP = 0.25;

export default function PdfViewerModal({
  title,
  fileUrl,
  downloadUrl,
  onClose,
}: PdfViewerModalProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const pdfDocRef = useRef<pdfjsLib.PDFDocumentProxy | null>(null);
  const renderTaskRef = useRef<pdfjsLib.RenderTask | null>(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [numPages, setNumPages] = useState(0);
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState("1");
  const [scale, setScale] = useState(1);
  const [fitWidth, setFitWidth] = useState(true);
  const [rotation, setRotation] = useState(0);
  const [rendering, setRendering] = useState(false);

  // Сохранение и возврат фокуса триггеру при открытии/закрытии модалки.
  useEffect(() => {
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const rafId = window.requestAnimationFrame(() => {
      const target = closeButtonRef.current ?? dialogRef.current;
      target?.focus({ preventScroll: true });
    });
    return () => {
      window.cancelAnimationFrame(rafId);
      const prev = previousFocusRef.current;
      previousFocusRef.current = null;
      if (prev && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
    };
  }, []);

  // Закрытие по Esc, focus-trap (Tab / Shift+Tab) и блокировка прокрутки фона.
  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const getFocusable = (): HTMLElement[] => {
      const root = dialogRef.current;
      if (!root) return [];
      return Array.from(
        root.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((el) => el.getClientRects().length > 0);
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      } else if (event.key === "Tab") {
        const focusable = getFocusable();
        if (focusable.length === 0) {
          event.preventDefault();
          return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        const active = document.activeElement;
        const inside = active instanceof HTMLElement && dialogRef.current?.contains(active);
        if (event.shiftKey) {
          if (!inside || active === first) {
            event.preventDefault();
            last.focus();
          }
        } else if (!inside || active === last) {
          event.preventDefault();
          first.focus();
        }
      } else if (event.key === "ArrowLeft") {
        setPage((prev) => Math.max(1, prev - 1));
      } else if (event.key === "ArrowRight") {
        setPage((prev) => (numPages > 0 ? Math.min(numPages, prev + 1) : prev));
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [onClose, numPages]);

  // Загрузка PDF-документа без скриптов и eval, потоково по Range/206.
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setNumPages(0);
    setPage(1);
    setPageInput("1");

    const loadingTask = pdfjsLib.getDocument({
      url: fileUrl,
      withCredentials: true,
      enableXfa: false,
      isEvalSupported: false,
      disableAutoFetch: true,
      disableStream: true,
      rangeChunkSize: 65536,
    });

    loadingTask.promise
      .then((doc) => {
        if (cancelled) {
          void doc.destroy();
          return;
        }
        pdfDocRef.current = doc;
        setNumPages(doc.numPages);
        setLoading(false);
      })
      .catch(() => {
        if (cancelled) return;
        setError("Не удалось отобразить PDF в браузере. Откройте файл в новой вкладке или скачайте оригинал.");
        setLoading(false);
      });

    return () => {
      cancelled = true;
      renderTaskRef.current?.cancel();
      renderTaskRef.current = null;
      void loadingTask.destroy();
      const doc = pdfDocRef.current;
      pdfDocRef.current = null;
      if (doc) void doc.destroy();
    };
  }, [fileUrl]);

  const renderPage = useCallback(async () => {
    const doc = pdfDocRef.current;
    const canvas = canvasRef.current;
    const container = containerRef.current;
    if (!doc || !canvas || !container || page < 1 || page > doc.numPages) return;

    renderTaskRef.current?.cancel();
    renderTaskRef.current = null;
    setRendering(true);

    try {
      const pdfPage = await doc.getPage(page);
      const baseViewport = pdfPage.getViewport({ scale: 1, rotation });
      const availableWidth = Math.max(240, container.clientWidth - 24);
      const effectiveScale = fitWidth
        ? Math.min(MAX_SCALE, Math.max(MIN_SCALE, availableWidth / baseViewport.width))
        : scale;

      const viewport = pdfPage.getViewport({ scale: effectiveScale, rotation });
      const dpr = Math.min(window.devicePixelRatio || 1, 2);

      canvas.width = Math.floor(viewport.width * dpr);
      canvas.height = Math.floor(viewport.height * dpr);
      canvas.style.width = `${Math.floor(viewport.width)}px`;
      canvas.style.height = `${Math.floor(viewport.height)}px`;

      const ctx = canvas.getContext("2d");
      if (!ctx) {
        setRendering(false);
        return;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, viewport.width, viewport.height);

      const task = pdfPage.render({
        canvasContext: ctx,
        viewport,
      });
      renderTaskRef.current = task;
      await task.promise;
      if (renderTaskRef.current === task) {
        renderTaskRef.current = null;
      }
    } catch (err) {
      const isCancelled =
        typeof err === "object" &&
        err !== null &&
        "name" in err &&
        (err as { name?: unknown }).name === "RenderingCancelledException";
      if (!isCancelled) {
        setError("Ошибка при отрисовке страницы PDF.");
      }
    } finally {
      setRendering(false);
    }
  }, [page, scale, fitWidth, rotation]);

  useEffect(() => {
    setPageInput(String(page));
  }, [page]);

  useEffect(() => {
    if (loading || error || numPages === 0) return;
    void renderPage();
  }, [loading, error, numPages, renderPage]);

  // Перерисовка при изменении ширины окна в режиме «по ширине».
  useEffect(() => {
    if (!fitWidth || loading || error || numPages === 0) return;
    let timer = 0;
    const onResize = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void renderPage();
      }, 150);
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("resize", onResize);
    };
  }, [fitWidth, loading, error, numPages, renderPage]);

  const applyPageInput = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsed = Number(pageInput);
    if (!Number.isFinite(parsed) || numPages <= 0) {
      setPageInput(String(page));
      return;
    }
    const clamped = Math.min(numPages, Math.max(1, Math.trunc(parsed)));
    setPage(clamped);
    setPageInput(String(clamped));
  };

  const zoomOut = () => {
    setFitWidth(false);
    setScale((prev) => Math.max(MIN_SCALE, Number((prev - SCALE_STEP).toFixed(2))));
  };

  const zoomIn = () => {
    setFitWidth(false);
    setScale((prev) => Math.min(MAX_SCALE, Number((prev + SCALE_STEP).toFixed(2))));
  };

  return (
    <div
      ref={dialogRef}
      tabIndex={-1}
      role="dialog"
      aria-modal="true"
      aria-label={`Просмотр PDF: ${title}`}
      className="fixed inset-0 z-50 flex flex-col bg-canvas/95 backdrop-blur-sm focus:outline-none"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      {/* Верхняя панель управления */}
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface px-3 py-2 sm:px-5">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-ink" title={title}>{title}</p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {numPages > 0 && (
            <>
              <div className="flex items-center border border-line bg-surface-2">
                <button
                  type="button"
                  onClick={() => setPage((prev) => Math.max(1, prev - 1))}
                  disabled={page <= 1}
                  aria-label="Предыдущая страница"
                  className="grid h-10 w-10 place-items-center text-ink-muted transition-colors hover:bg-surface hover:text-ink disabled:opacity-35"
                >
                  <ChevronLeft size={16} />
                </button>
                <form onSubmit={applyPageInput} className="flex items-center gap-1 px-1.5">
                  <input
                    type="text"
                    inputMode="numeric"
                    value={pageInput}
                    onChange={(event) => setPageInput(event.target.value.replace(/[^\d]/g, ""))}
                    aria-label="Номер страницы"
                    className="h-8 w-11 border border-line bg-canvas text-center font-mono text-xs text-ink"
                  />
                  <span className="font-mono text-xs text-ink-dim">/ {numPages}</span>
                </form>
                <button
                  type="button"
                  onClick={() => setPage((prev) => Math.min(numPages, prev + 1))}
                  disabled={page >= numPages}
                  aria-label="Следующая страница"
                  className="grid h-10 w-10 place-items-center text-ink-muted transition-colors hover:bg-surface hover:text-ink disabled:opacity-35"
                >
                  <ChevronRight size={16} />
                </button>
              </div>

              <div className="flex items-center border border-line bg-surface-2">
                <button
                  type="button"
                  onClick={zoomOut}
                  aria-label="Уменьшить масштаб"
                  className="grid h-10 w-10 place-items-center text-ink-muted transition-colors hover:bg-surface hover:text-ink"
                >
                  <ZoomOut size={15} />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setFitWidth(true);
                    setScale(1);
                  }}
                  title="По ширине экрана"
                  aria-label="По ширине экрана"
                  aria-pressed={fitWidth}
                  className={`grid h-10 min-w-[40px] place-items-center px-2 font-mono text-[10px] uppercase tracking-[0.06em] transition-colors ${
                    fitWidth ? "bg-mai/20 text-cyan" : "text-ink-muted hover:bg-surface hover:text-ink"
                  }`}
                >
                  <Maximize2 size={14} />
                </button>
                <button
                  type="button"
                  onClick={zoomIn}
                  aria-label="Увеличить масштаб"
                  className="grid h-10 w-10 place-items-center text-ink-muted transition-colors hover:bg-surface hover:text-ink"
                >
                  <ZoomIn size={15} />
                </button>
                <button
                  type="button"
                  onClick={() => setRotation((prev) => (prev + 90) % 360)}
                  aria-label="Повернуть на 90 градусов"
                  className="grid h-10 w-10 place-items-center border-l border-line text-ink-muted transition-colors hover:bg-surface hover:text-ink"
                >
                  <RotateCw size={15} />
                </button>
              </div>
            </>
          )}

          <a
            href={fileUrl}
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Открыть в новой вкладке"
            className="tech-btn-ghost min-h-[40px] px-2.5 text-xs"
          >
            <ExternalLink size={14} />
            <span className="hidden sm:inline">Новая вкладка</span>
          </a>
          <a
            href={downloadUrl}
            aria-label="Скачать оригинал"
            className="tech-btn-primary min-h-[40px] px-2.5 text-xs"
          >
            <Download size={14} />
            <span className="hidden sm:inline">Скачать</span>
          </a>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label="Закрыть просмотр PDF"
            className="grid h-10 w-10 place-items-center border border-line bg-surface-2 text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
          >
            <X size={18} />
          </button>
        </div>
      </header>

      {/* Область просмотра */}
      <div
        ref={containerRef}
        className="relative flex-1 overflow-auto p-3 sm:p-6"
        onClick={(event) => {
          if (event.target === event.currentTarget) onClose();
        }}
      >
        {loading && (
          <div className="flex h-full items-center justify-center">
            <p className="font-mono text-xs uppercase tracking-[0.12em] text-ink-muted">
              Загружаю PDF…
            </p>
          </div>
        )}

        {!loading && error && (
          <div className="mx-auto mt-12 max-w-md border border-line bg-surface p-6 text-center">
            <p className="text-sm font-semibold text-ink">Не удалось открыть документ</p>
            <p className="mt-2 text-xs leading-relaxed text-ink-muted">{error}</p>
            <div className="mt-4 flex flex-wrap justify-center gap-2">
              <a
                href={fileUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="tech-btn-ghost min-h-[40px] text-xs"
              >
                <ExternalLink size={14} />
                Открыть в новой вкладке
              </a>
              <a href={downloadUrl} className="tech-btn-primary min-h-[40px] text-xs">
                <Download size={14} />
                Скачать оригинал
              </a>
            </div>
          </div>
        )}

        {!loading && !error && (
          <div className="flex flex-col items-center">
            <div className="relative inline-block border border-line bg-white shadow-2xl">
              <canvas ref={canvasRef} className="block max-w-full" />
              {rendering && (
                <div className="pointer-events-none absolute right-2 top-2 border border-line bg-canvas/80 px-2 py-1 font-mono text-[10px] uppercase text-ink-muted">
                  Отрисовка…
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
