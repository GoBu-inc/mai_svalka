import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, FileUp, Plus, Trash2, UploadCloud } from "lucide-react";
import {
  getInstitutes,
  getSubjects,
  isAbortError,
  uploadMaterial,
  type Institute,
  type Subject,
} from "../api";
import { MATERIAL_TYPE_OPTIONS, formatBytes, instituteLabel } from "../lib/labels";
import { useToast } from "../components/ToastProvider";

const MAX_FILE_MB = 50;
const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
// Совпадает с ограничением бэкенда (`POST /materials`: max_length=200, 5 файлов,
// до 50 МБ на файл и до 200 МБ на весь запрос).
const MAX_FILES = 5;
const MAX_TITLE_LENGTH = 200;
// L-8: список расширений синхронизирован с тем, что реально принимает бэкенд
// (`app/services/extractors.py`: pdf/docx/docm/doc/txt/md/markdown/rst индексируются,
// архивы и исходники сохраняются как файлы материала).
const ACCEPT =
  ".pdf,.doc,.docm,.docx,.txt,.md,.markdown,.rst,.pptx,.tex,.zip,.rar,.7z,.py,.cpp,.c,.h,.ipynb";
//: Человекочитаемая подпись whitelist (совпадает с ACCEPT).
const ACCEPT_LABEL = "PDF, DOC, DOCX, TXT, MD, PPTX, TEX, ZIP, RAR, 7Z, PY, CPP, IPYNB";

const EMPTY_FORM = { title: "", description: "", type: "lab", teacher: "" };

export default function UploadPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);

  // Переход из карточки преподавателя: `/upload?teacher=Афонин%20А.А.`
  const [form, setForm] = useState(() => ({
    ...EMPTY_FORM,
    teacher: (searchParams.get("teacher") ?? "").trim(),
  }));
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [instituteId, setInstituteId] = useState("");
  const [subjectId, setSubjectId] = useState("");
  const [subjectMode, setSubjectMode] = useState<"select" | "manual">("select");
  const [manualSubject, setManualSubject] = useState("");
  // M-5: полный список предметов (без обрезки) + локальный фильтр.
  const [subjectFilter, setSubjectFilter] = useState("");
  const visibleSubjects = subjects.filter((subject) =>
    subject.canonical_name.toLowerCase().includes(subjectFilter.trim().toLowerCase()),
  );

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      getInstitutes(controller.signal),
      getSubjects({ limit: 3000 }, controller.signal),
    ])
      .then(([instituteList, subjectList]) => {
        setInstitutes(instituteList);
        setSubjects(subjectList);
      })
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[upload] справочники недоступны", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;

    const accepted: File[] = [];
    const rejected: string[] = [];
    for (const file of Array.from(incoming)) {
      if (file.size > MAX_FILE_BYTES) rejected.push(file.name);
      else accepted.push(file);
    }

    if (rejected.length > 0) {
      toast.error(`Файл больше ${MAX_FILE_MB} МБ: ${rejected.join(", ")}`);
    }
    if (accepted.length > 0) {
      setFiles((prev) => {
        const room = MAX_FILES - prev.length;
        if (room <= 0) {
          toast.error(`За одну загрузку можно приложить не больше ${MAX_FILES} файлов`);
          return prev;
        }
        if (accepted.length > room) {
          toast.error(
            `За одну загрузку можно приложить не больше ${MAX_FILES} файлов — лишние не добавлены`,
          );
        }
        return [...prev, ...accepted.slice(0, room)];
      });
    }
  };

  const removeFile = (index: number) => {
    setFiles((prev) => prev.filter((_, fileIndex) => fileIndex !== index));
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (!form.title.trim()) {
      setError("Введите название материала");
      return;
    }

    setLoading(true);
    setError("");

    const subject = subjects.find((item) => String(item.id) === subjectId);
    const discipline =
      subjectMode === "select" ? (subject?.canonical_name ?? "") : manualSubject.trim();
    const institute = institutes.find((item) => String(item.id) === instituteId);

    const data = new FormData();
    data.append("title", form.title.trim());
    data.append("description", form.description.trim());
    data.append("type", form.type);
    if (form.teacher.trim()) data.append("teacher", form.teacher.trim());
    if (discipline) data.append("discipline", discipline);
    if (subjectMode === "select" && subjectId) data.append("subject_id", subjectId);
    if (institute) {
      data.append("institute_id", String(institute.id));
      data.append("institute", institute.name);
    }
    files.forEach((file) => data.append("files", file));

    try {
      const created = await uploadMaterial(data);
      toast.success("Материал загружен и отправлен в обработку");
      setFiles([]);
      setForm(EMPTY_FORM);
      const target = created && Number.isFinite(created.id) ? `/m/${created.id}` : "/library";
      navigate(target);
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Ошибка при загрузке материала";
      setError(message);
      toast.error(message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
      <Link
        to="/library"
        className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
      >
        <ArrowLeft size={13} />
        В библиотеку
      </Link>

      <p className="tech-kicker mt-5">06 / ЗАГРУЗКА</p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight text-ink">Загрузить материал</h1>
      <p className="mt-2 max-w-xl text-sm leading-relaxed text-ink-muted">
        Файл попадёт в каталог и в ИИ-поиск после индексации. Можно приложить до {MAX_FILES}{" "}
        файлов, до {MAX_FILE_MB} МБ на каждый. Форматы: {ACCEPT_LABEL}.
      </p>

      <form onSubmit={handleSubmit} className="mt-6 tech-panel space-y-5 p-5 sm:p-6">
        {error && (
          <div className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red">
            {error}
          </div>
        )}

        <label className="block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Название *
          </span>
          <input
            value={form.title}
            onChange={(event) => setForm({ ...form, title: event.target.value })}
            className="tech-input"
            placeholder="Например: Лабораторная работа №3"
            maxLength={MAX_TITLE_LENGTH}
            required
          />
        </label>

        <label className="block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Описание
          </span>
          <textarea
            value={form.description}
            onChange={(event) => setForm({ ...form, description: event.target.value })}
            className="tech-input min-h-[96px] resize-y"
            placeholder="Кратко опишите, что внутри"
          />
        </label>

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Институт
            </span>
            <select
              value={instituteId}
              onChange={(event) => setInstituteId(event.target.value)}
              className="tech-input"
            >
              <option value="">Не указан</option>
              {institutes.map((institute) => (
                <option key={institute.id} value={institute.id} title={institute.name}>
                  {instituteLabel(institute)}
                </option>
              ))}
            </select>
          </label>

          <div>
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
                Предмет
              </span>
              <button
                type="button"
                onClick={() =>
                  setSubjectMode((current) => (current === "select" ? "manual" : "select"))
                }
                className="font-mono text-[10px] uppercase tracking-[0.08em] text-cyan transition-colors hover:text-ink"
              >
                {subjectMode === "select" ? "Ввести вручную" : "Выбрать из списка"}
              </button>
            </div>
            {subjectMode === "select" ? (
              <>
                <input
                  value={subjectFilter}
                  onChange={(event) => setSubjectFilter(event.target.value)}
                  className="tech-input mb-1 py-1 text-xs"
                  placeholder="Фильтр предметов…"
                  aria-label="Фильтр предметов"
                />
                <select
                  value={subjectId}
                  onChange={(event) => setSubjectId(event.target.value)}
                  className="tech-input"
                >
                  <option value="">
                    Не указан{subjects.length > 0 ? ` (${visibleSubjects.length} из ${subjects.length})` : ""}
                  </option>
                  {visibleSubjects.map((subject) => (
                    <option key={subject.id} value={subject.id}>
                      {subject.canonical_name}
                    </option>
                  ))}
                </select>
              </>
            ) : (
              <input
                value={manualSubject}
                onChange={(event) => setManualSubject(event.target.value)}
                className="tech-input"
                placeholder="Например: Теория вероятностей"
                maxLength={200}
              />
            )}
          </div>

          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Тип материала
            </span>
            <select
              value={form.type}
              onChange={(event) => setForm({ ...form, type: event.target.value })}
              className="tech-input"
            >
              {MATERIAL_TYPE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
              Преподаватель
            </span>
            <input
              value={form.teacher}
              onChange={(event) => setForm({ ...form, teacher: event.target.value })}
              className="tech-input"
              placeholder="Например: Афонин А.А."
              maxLength={200}
            />
          </label>
        </div>

        <div>
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Файлы
          </span>
          <div
            role="button"
            tabIndex={0}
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
            className={`flex cursor-pointer flex-col items-center justify-center gap-2 border-2 border-dashed px-4 py-8 text-center transition-colors ${
              dragging
                ? "border-cyan bg-cyan/5"
                : "border-line hover:border-line-strong hover:bg-surface-2"
            }`}
          >
            <UploadCloud size={22} className="text-cyan" />
            <p className="text-sm font-medium text-ink">
              Перетащите файлы или нажмите, чтобы выбрать
            </p>
            <p className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              PDF · DOC · DOCX · TXT · MD · ZIP · RAR · 7Z · PY · CPP · IPYNB
            </p>
            <input
              ref={inputRef}
              type="file"
              multiple
              accept={ACCEPT}
              className="hidden"
              onChange={(event) => {
                addFiles(event.target.files);
                event.target.value = "";
              }}
            />
          </div>

          {files.length > 0 && (
            <ul className="mt-3 space-y-2">
              {files.map((file, index) => (
                <li
                  key={`${file.name}-${index}`}
                  className="flex items-center justify-between gap-3 border border-line bg-surface-2 px-3 py-2"
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <FileUp size={14} className="shrink-0 text-cyan" />
                    <span className="truncate text-xs text-ink">{file.name}</span>
                  </span>
                  <span className="flex shrink-0 items-center gap-3">
                    <span className="font-mono text-[10px] text-ink-dim">
                      {formatBytes(file.size)}
                    </span>
                    <button
                      type="button"
                      onClick={() => removeFile(index)}
                      aria-label={`Убрать ${file.name}`}
                      className="text-ink-dim transition-colors hover:text-signal-red"
                    >
                      <Trash2 size={14} />
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <p className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
            <Plus size={11} />
            Файлов: {files.length} / {MAX_FILES}
          </p>
          <button type="submit" disabled={loading} className="tech-btn-primary">
            <UploadCloud size={15} />
            {loading ? "Загрузка…" : "Опубликовать"}
          </button>
        </div>
      </form>
    </div>
  );
}
