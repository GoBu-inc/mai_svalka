import { useRef, useState } from "react";
import { ArrowDown, ArrowUp, Camera, FileUp, Trash2, UploadCloud } from "lucide-react";
import { formatBytes } from "@/lib/labels";

export interface UploadPhotoItem {
  file: File;
  url: string;
}

interface UploadFilesDropzoneProps {
  accept: string;
  acceptLabel: string;
  maxFileMb: number;
  maxTotalMb: number;
  documents: File[];
  photos: UploadPhotoItem[];
  onAddFiles: (incoming: FileList | null) => void;
  onRemoveDocument: (index: number) => void;
  onRemovePhoto: (index: number) => void;
  onMovePhoto: (index: number, delta: number) => void;
}

/** Секция выбора файлов, drag-and-drop и сортировки фото страниц для UploadPage. */
export default function UploadFilesDropzone({
  accept,
  acceptLabel,
  maxFileMb,
  maxTotalMb,
  documents,
  photos,
  onAddFiles,
  onRemoveDocument,
  onRemovePhoto,
  onMovePhoto,
}: UploadFilesDropzoneProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const cameraRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    onAddFiles(event.dataTransfer.files);
  };

  return (
    <div>
      <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
        Файлы и фото
      </span>
      <div
        role="button"
        tabIndex={0}
        aria-label="Выбрать файлы для загрузки"
        onClick={() => inputRef.current?.click()}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={`flex min-h-[168px] cursor-pointer flex-col items-center justify-center gap-2 border-2 border-dashed px-4 py-8 text-center transition-colors ${
          dragging
            ? "border-cyan bg-cyan/5"
            : "border-line hover:border-line-strong hover:bg-surface-2"
        }`}
      >
        <UploadCloud size={26} className="text-cyan" />
        <p className="text-sm font-medium text-ink">
          Перетащите файлы или нажмите, чтобы выбрать
        </p>
        <p className="font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
          {acceptLabel}
        </p>
        <p className="text-xs text-ink-muted">
          Фото страниц можно выбрать сразу несколько — они соберутся в один PDF.
        </p>
        <span className="tech-btn-ghost pointer-events-none mt-1 inline-flex items-center gap-2 text-xs">
          <FileUp size={13} /> Выбрать файлы
        </span>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={accept}
          className="hidden"
          onChange={(event) => {
            onAddFiles(event.target.files);
            event.target.value = "";
          }}
        />
      </div>

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => cameraRef.current?.click()}
          aria-label="Сфотографировать страницу"
          className="tech-btn-ghost min-h-[40px] text-xs"
        >
          <Camera size={13} /> Сфотографировать
        </button>
        <input
          ref={cameraRef}
          type="file"
          accept="image/*"
          capture="environment"
          className="hidden"
          onChange={(event) => {
            onAddFiles(event.target.files);
            event.target.value = "";
          }}
        />
        <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
          Лимит: {maxFileMb} МБ/файл · {maxTotalMb} МБ всего
        </span>
      </div>

      {documents.length > 0 && (
        <ul className="mt-3 space-y-2">
          {documents.map((file, index) => (
            <li
              key={`${file.name}-${index}`}
              className="flex items-center justify-between gap-3 border border-line bg-surface-2 px-3 py-2"
            >
              <span className="flex min-w-0 items-center gap-2">
                <FileUp size={14} className="shrink-0 text-cyan" />
                <span className="truncate text-xs text-ink">{file.name}</span>
              </span>
              <span className="flex shrink-0 items-center gap-3">
                <span className="font-mono text-[10px] text-slate-400">
                  {formatBytes(file.size)}
                </span>
                <button
                  type="button"
                  onClick={() => onRemoveDocument(index)}
                  aria-label={`Убрать ${file.name}`}
                  className="text-ink-muted transition-colors hover:text-signal-red"
                >
                  <Trash2 size={14} />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}

      {photos.length > 0 && (
        <>
          <p className="mt-3 flex flex-wrap items-center gap-2">
            <span className="tech-badge border-cyan/40 bg-cyan/10 text-cyan">
              Соберётся в 1 PDF из {photos.length} стр.
            </span>
            <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
              порядок = порядок страниц
            </span>
          </p>
          <ul className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3">
            {photos.map((photo, index) => (
              <li key={photo.url} className="border border-line bg-surface-2 p-2">
                <div className="relative">
                  <img
                    src={photo.url}
                    alt={`Страница ${index + 1}`}
                    className="h-28 w-full object-cover"
                  />
                  <span className="absolute left-1 top-1 border border-line/70 bg-canvas/75 px-1.5 py-0.5 font-mono text-[10px] leading-none text-slate-200 backdrop-blur-sm">
                    Стр. {index + 1}
                  </span>
                </div>
                <div className="mt-1.5 flex items-center justify-end gap-1">
                  <button
                    type="button"
                    onClick={() => onMovePhoto(index, -1)}
                    disabled={index === 0}
                    aria-label={`Поднять страницу ${index + 1}`}
                    className="grid h-8 w-8 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink disabled:opacity-30"
                  >
                    <ArrowUp size={13} />
                  </button>
                  <button
                    type="button"
                    onClick={() => onMovePhoto(index, 1)}
                    disabled={index === photos.length - 1}
                    aria-label={`Опустить страницу ${index + 1}`}
                    className="grid h-8 w-8 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink disabled:opacity-30"
                  >
                    <ArrowDown size={13} />
                  </button>
                  <button
                    type="button"
                    onClick={() => onRemovePhoto(index)}
                    aria-label={`Удалить страницу ${index + 1}`}
                    className="grid h-8 w-8 place-items-center border border-line text-ink-muted transition-colors hover:border-signal-red/50 hover:text-signal-red"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
