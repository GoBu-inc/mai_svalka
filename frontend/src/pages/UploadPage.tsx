import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Camera,
  FileUp,
  Plus,
  Trash2,
  UploadCloud,
} from "lucide-react";
import {
  getAutocomplete,
  getInstitutes,
  getSubjects,
  getUploadPrefs,
  isAbortError,
  saveUploadPrefs,
  uploadUgcMaterial,
  type AutocompleteItem,
  type Institute,
  type Subject,
  type UgcUploadResult,
} from "../api";
import { MATERIAL_TYPE_OPTIONS, formatBytes, instituteLabel } from "../lib/labels";
import SearchableSelect from "../components/SearchableSelect";
import { useToast } from "../components/ToastProvider";
import { usePageTitle } from "../lib/usePageTitle";

// Совпадает с backend (UGC-слой 2): 25 МБ на файл, 40 фото в наборе,
// 5 документов, до 200 МБ на запрос. Фото склеиваются в один PDF.
const MAX_FILE_MB = 25;
const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
const MAX_FILES = 5;
const MAX_PHOTOS = 40;
const MAX_TITLE_LENGTH = 200;
const ACCEPT = ".pdf,.docx,.pptx,.txt,.md,image/jpeg,image/png,image/webp";
const ACCEPT_LABEL = "PDF · DOCX · PPTX · TXT · MD · JPG · PNG · WEBP";
//: Флаг «больше не спрашивать» живёт в localStorage и дублируется на сервере.
const REMEMBER_KEY = "mai_upload_remember";

const EMPTY_FORM = { title: "", description: "", type: "lab", teacher: "" };

type Step = "idle" | "checking" | "uploading" | "done";

interface PhotoItem {
  file: File;
  url: string;
}

function isImage(file: File): boolean {
  return file.type.startsWith("image/");
}

/** Автоназвание из имени файла: без расширения, `_` → пробелы. */
function titleFromFileName(name: string): string {
  const withoutExtension = name.replace(/\.[^.]+$/, "");
  return withoutExtension
    .replace(/_/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, MAX_TITLE_LENGTH);
}

export default function UploadPage() {
  usePageTitle("Загрузить материал");
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const cameraRef = useRef<HTMLInputElement | null>(null);

  // Переход из карточки преподавателя: `/upload?teacher=Афонин%20А.А.`
  const [form, setForm] = useState(() => ({
    ...EMPTY_FORM,
    teacher: (searchParams.get("teacher") ?? "").trim(),
  }));
  const [documents, setDocuments] = useState<File[]>([]);
  const [photos, setPhotos] = useState<PhotoItem[]>([]);
  const [dragging, setDragging] = useState(false);
  const [step, setStep] = useState<Step>("idle");
  const [error, setError] = useState("");
  const [result, setResult] = useState<UgcUploadResult | null>(null);

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [instituteId, setInstituteId] = useState("");
  const [subjectId, setSubjectId] = useState("");
  const [subjectMode, setSubjectMode] = useState<"select" | "manual">("select");
  const [manualSubject, setManualSubject] = useState("");
  // «Запомнить институт и предмет для следующих загрузок»
  const [remember, setRemember] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(REMEMBER_KEY) === "1",
  );
  const [teacherSuggestions, setTeacherSuggestions] = useState<AutocompleteItem[]>([]);

  const loading = step === "checking" || step === "uploading";
  const subjectOptions = useMemo(
    () =>
      subjects.map((subject) => ({
        value: String(subject.id),
        label: subject.canonical_name,
        title: subject.canonical_name,
      })),
    [subjects],
  );
  const totalFiles = documents.length + photos.length;

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      getInstitutes(controller.signal),
      getSubjects({ limit: 3000 }, controller.signal),
      getUploadPrefs(controller.signal),
    ])
      .then(([instituteList, subjectList, prefs]) => {
        setInstitutes(instituteList);
        setSubjects(subjectList);
        // Режим «больше не спрашивать» автозаполняет институт/предмет.
        if (prefs.skip_prompts || window.localStorage.getItem(REMEMBER_KEY) === "1") {
          setRemember(true);
          if (prefs.institute_id) setInstituteId(String(prefs.institute_id));
          if (prefs.subject_id) setSubjectId(String(prefs.subject_id));
        }
      })
      .catch((requestError) => {
        if (!isAbortError(requestError)) {
          console.warn("[upload] справочники недоступны", requestError);
        }
      });
    return () => controller.abort();
  }, []);

  // Автодополнение преподавателей (слой «удобство», на безопасность не влияет).
  useEffect(() => {
    const value = form.teacher.trim();
    if (value.length < 2) {
      setTeacherSuggestions([]);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      getAutocomplete("teachers", value, 6, controller.signal)
        .then((data) => setTeacherSuggestions(data.items))
        .catch((requestError) => {
          if (!isAbortError(requestError)) setTeacherSuggestions([]);
        });
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [form.teacher]);

  // Освобождаем objectURL при размонтировании страницы.
  const photosRef = useRef<PhotoItem[]>([]);
  photosRef.current = photos;
  useEffect(() => {
    return () => photosRef.current.forEach((item) => URL.revokeObjectURL(item.url));
  }, []);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const rejected: string[] = [];
    const newDocuments: File[] = [];
    const newPhotos: PhotoItem[] = [];

    for (const file of Array.from(incoming)) {
      if (file.size > MAX_FILE_BYTES) {
        rejected.push(`${file.name} (больше ${MAX_FILE_MB} МБ)`);
        continue;
      }
      if (isImage(file)) {
        if (photos.length + newPhotos.length >= MAX_PHOTOS) {
          rejected.push(`${file.name} (больше ${MAX_PHOTOS} фото)`);
          continue;
        }
        newPhotos.push({ file, url: URL.createObjectURL(file) });
      } else {
        if (documents.length + newDocuments.length >= MAX_FILES) {
          rejected.push(`${file.name} (больше ${MAX_FILES} документов)`);
          continue;
        }
        newDocuments.push(file);
      }
    }

    if (rejected.length > 0) toast.error(`Не добавлено: ${rejected.join(", ")}`);
    if (newDocuments.length > 0) setDocuments((prev) => [...prev, ...newDocuments]);
    if (newPhotos.length > 0) setPhotos((prev) => [...prev, ...newPhotos]);

    // Первый файл в пустой форме подставляет название из имени файла.
    if (documents.length === 0 && photos.length === 0 && incoming.length > 0) {
      const firstFile = incoming[0];
      const suggested = titleFromFileName(firstFile.name);
      if (suggested) {
        setForm((prev) => (prev.title.trim() ? prev : { ...prev, title: suggested }));
      }
    }

    setResult(null);
  };

  const removeDocument = (index: number) => {
    setDocuments((prev) => prev.filter((_, fileIndex) => fileIndex !== index));
  };

  const removePhoto = (index: number) => {
    setPhotos((prev) => {
      const target = prev[index];
      if (target) URL.revokeObjectURL(target.url);
      return prev.filter((_, photoIndex) => photoIndex !== index);
    });
  };

  const movePhoto = (index: number, delta: number) => {
    setPhotos((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  };

  const clearFiles = () => {
    photos.forEach((item) => URL.revokeObjectURL(item.url));
    setPhotos([]);
    setDocuments([]);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setResult(null);

    if (!form.title.trim()) {
      setError("Введите название материала");
      return;
    }
    if (totalFiles === 0) {
      setError("Приложите файл или фотографии конспекта");
      return;
    }

    setStep("checking");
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
    documents.forEach((file) => data.append("files", file));
    photos.forEach((item) => data.append("files", item.file, item.file.name));

    setStep("uploading");
    try {
      const uploaded = await uploadUgcMaterial(data);
      setResult(uploaded);
      setStep("done");

      // «Запомнить» синхронизируется с сервером (и с ботом через тот же API).
      const payload = {
        institute_id: institute ? institute.id : null,
        subject_id: subjectMode === "select" && subjectId ? Number(subjectId) : null,
        skip_prompts: remember,
      };
      if (remember) {
        window.localStorage.setItem(REMEMBER_KEY, "1");
        saveUploadPrefs(payload).catch(() => undefined);
      } else {
        window.localStorage.removeItem(REMEMBER_KEY);
        saveUploadPrefs({ ...payload, skip_prompts: false }).catch(() => undefined);
      }

      clearFiles();
      if (uploaded.status === "published") {
        toast.success(uploaded.message);
        if (uploaded.material_id) navigate(`/m/${uploaded.material_id}`);
      } else if (uploaded.status === "duplicate") {
        toast.info(uploaded.message);
      } else {
        toast.success(uploaded.message);
      }
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Ошибка при загрузке материала";
      setError(message);
      toast.error(message);
      setStep("idle");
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
        Материал уйдёт на модерацию и появится в каталоге после проверки. До {MAX_FILES} документов
        по {MAX_FILE_MB} МБ и до {MAX_PHOTOS} фото — они соберутся в один PDF. Форматы: {ACCEPT_LABEL}.
      </p>

      <form onSubmit={handleSubmit} className="mt-6 tech-panel space-y-5 p-5 sm:p-6">
        {error && (
          <div className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red">
            {error}
          </div>
        )}

        {/* Шаг 1: файлы и фото — на самом верху формы */}
        <div>
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Файлы и фото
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
              {ACCEPT_LABEL}
            </p>
            <p className="text-xs text-ink-muted">
              Фото страниц можно выбрать сразу несколько — они соберутся в один PDF.
            </p>
            <span className="mt-1 flex flex-wrap items-center justify-center gap-2">
              <span className="tech-btn-ghost pointer-events-none text-xs">
                <FileUp size={13} /> Выбрать файлы
              </span>
              <span
                role="button"
                tabIndex={0}
                aria-label="Сфотографировать страницу"
                onClick={(event) => {
                  event.stopPropagation();
                  cameraRef.current?.click();
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    event.stopPropagation();
                    cameraRef.current?.click();
                  }
                }}
                className="tech-btn-ghost text-xs"
              >
                <Camera size={13} /> Сфотографировать
              </span>
            </span>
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
            <input
              ref={cameraRef}
              type="file"
              accept="image/*"
              capture="environment"
              className="hidden"
              onChange={(event) => {
                addFiles(event.target.files);
                event.target.value = "";
              }}
            />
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
                      onClick={() => removeDocument(index)}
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
                      {/* Компактный номер страницы поверх миниатюры: на 390px не переносится рядом с кнопками. */}
                      <span className="absolute left-1 top-1 border border-line/70 bg-canvas/75 px-1.5 py-0.5 font-mono text-[10px] leading-none text-slate-200 backdrop-blur-sm">
                        Стр. {index + 1}
                      </span>
                    </div>
                    <div className="mt-1.5 flex items-center justify-end gap-1">
                      <button
                        type="button"
                        onClick={() => movePhoto(index, -1)}
                        disabled={index === 0}
                        aria-label={`Поднять страницу ${index + 1}`}
                        className="grid h-8 w-8 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink disabled:opacity-30"
                      >
                        <ArrowUp size={13} />
                      </button>
                      <button
                        type="button"
                        onClick={() => movePhoto(index, 1)}
                        disabled={index === photos.length - 1}
                        aria-label={`Опустить страницу ${index + 1}`}
                        className="grid h-8 w-8 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink disabled:opacity-30"
                      >
                        <ArrowDown size={13} />
                      </button>
                      <button
                        type="button"
                        onClick={() => removePhoto(index)}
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

        <label className="block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Название *
          </span>
          <input
            value={form.title}
            onChange={(event) => setForm({ ...form, title: event.target.value })}
            className="tech-input placeholder:text-slate-500"
            placeholder="Например: Лабораторная работа №3"
            maxLength={MAX_TITLE_LENGTH}
            required
          />
        </label>

        <label className="block">
          <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            Описание
          </span>
          <textarea
            value={form.description}
            onChange={(event) => setForm({ ...form, description: event.target.value })}
            className="tech-input min-h-[96px] resize-y placeholder:text-slate-500"
            placeholder="Кратко опишите, что внутри"
          />
        </label>

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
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
              <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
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
              <SearchableSelect
                options={subjectOptions}
                value={subjectId}
                onChange={setSubjectId}
                emptyLabel={`Не указан${subjects.length > 0 ? ` (${subjects.length})` : ""}`}
                placeholder="Поиск по названию…"
                ariaLabel="Фильтр предметов"
              />
            ) : (
              <input
                value={manualSubject}
                onChange={(event) => setManualSubject(event.target.value)}
                className="tech-input placeholder:text-slate-500"
                placeholder="Например: Теория вероятностей"
                maxLength={200}
              />
            )}
          </div>

          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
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
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
              Преподаватель
            </span>
            <input
              value={form.teacher}
              onChange={(event) => setForm({ ...form, teacher: event.target.value })}
              className="tech-input placeholder:text-slate-500"
              placeholder="Например: Афонин А.А."
              maxLength={200}
              list="teacher-options"
              autoComplete="off"
            />
            <datalist id="teacher-options">
              {teacherSuggestions.map((item) => (
                <option key={item.id} value={item.label}>
                  {item.extra}
                </option>
              ))}
            </datalist>
          </label>
        </div>

        <label className="flex cursor-pointer items-start gap-2.5 border border-line bg-surface-2 p-3">
          <input
            type="checkbox"
            checked={remember}
            onChange={(event) => setRemember(event.target.checked)}
            className="mt-0.5 h-4 w-4 accent-[#075CFF]"
          />
          <span className="text-xs leading-relaxed text-ink-muted">
            <span className="font-semibold text-ink">
              Запомнить институт и предмет для следующих загрузок
            </span>
            <br />
            Следующие материалы будут отправляться в один клик. Настройка хранится в этом
            браузере.
          </span>
        </label>

        {/* Пошаговый статус отправки: Проверка → Загрузка → На модерацию */}
        <div className="flex flex-wrap items-center gap-2 border-t border-line pt-4 font-mono text-[10px] uppercase tracking-[0.08em]">
          <span className={step !== "idle" ? "text-cyan" : "text-slate-400"}>1 · Проверка</span>
          <span className="text-slate-400">→</span>
          <span className={step === "uploading" || step === "done" ? "text-cyan" : "text-slate-400"}>
            2 · Загрузка
          </span>
          <span className="text-slate-400">→</span>
          <span className={step === "done" ? "text-signal-emerald" : "text-slate-400"}>
            3 · Отправлено на модерацию
          </span>
        </div>

        {result && (
          <div className="border border-cyan/40 bg-cyan/5 p-4">
            <p className="text-sm font-semibold text-ink">{result.message}</p>
            {result.material_id &&
              (result.status === "published" || result.status === "duplicate") && (
                <Link
                  to={`/m/${result.material_id}`}
                  className="mt-1 inline-block text-xs text-cyan underline"
                >
                  Открыть материал
                </Link>
              )}
            {result.status === "pending" && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Материал появится в библиотеке после одобрения администратором.
              </p>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <p className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
            <Plus size={11} />
            Файлов: {totalFiles} · документов {documents.length}/{MAX_FILES} · фото {photos.length}/
            {MAX_PHOTOS}
          </p>
          <button type="submit" disabled={loading} className="tech-btn-primary min-h-[44px]">
            <UploadCloud size={15} />
            {loading
              ? step === "checking"
                ? "Проверка…"
                : "Загрузка…"
              : "Отправить на модерацию"}
          </button>
        </div>
      </form>
    </div>
  );
}

