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
  getSubjectsPage,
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

// Совпадает с backend (config.py): 100 МБ на файл, 300 МБ на запрос, до 40 фото и 5 документов.
const MAX_FILE_MB = 100;
const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
const MAX_TOTAL_MB = 300;
const MAX_TOTAL_BYTES = MAX_TOTAL_MB * 1024 * 1024;
const MAX_FILES = 5;
const MAX_PHOTOS = 40;
const MAX_TITLE_LENGTH = 200;
const MAX_DESC_LENGTH = 2000;
const ALLOWED_EXTS = new Set(["pdf", "docx", "pptx", "txt", "md", "jpg", "jpeg", "png", "webp"]);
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
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [result, setResult] = useState<UgcUploadResult | null>(null);

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [subjectsTotal, setSubjectsTotal] = useState<number | null>(null);
  const [subjectsLoading, setSubjectsLoading] = useState(false);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [subjectLabel, setSubjectLabel] = useState("");
  const [instituteId, setInstituteId] = useState(() => (searchParams.get("institute_id") ?? "").trim());
  const [subjectId, setSubjectId] = useState(() => (searchParams.get("subject_id") ?? "").trim());
  const [subjectMode, setSubjectMode] = useState<"select" | "manual">("select");
  const [manualSubject, setManualSubject] = useState("");
  // «Запомнить институт и предмет для следующих загрузок»
  const [remember, setRemember] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(REMEMBER_KEY) === "1",
  );
  const [teacherSuggestions, setTeacherSuggestions] = useState<AutocompleteItem[]>([]);
  const [teacherId, setTeacherId] = useState("");
  const [teacherDropdownOpen, setTeacherDropdownOpen] = useState(false);
  const [teacherActiveIdx, setTeacherActiveIdx] = useState(-1);
  const teacherBoxRef = useRef<HTMLDivElement | null>(null);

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

  // W4-01 (P1-31): Promise.allSettled — сбой /me/upload-prefs не обнуляет институты и предметы.
  useEffect(() => {
    const controller = new AbortController();
    Promise.allSettled([
      getInstitutes(controller.signal),
      getUploadPrefs(controller.signal),
    ]).then(([instResult, prefsResult]) => {
      if (controller.signal.aborted) return;
      if (instResult.status === "fulfilled") {
        setInstitutes(instResult.value);
      }
      if (prefsResult.status === "fulfilled") {
        const prefs = prefsResult.value;
        const urlHasInst = Boolean(searchParams.get("institute_id"));
        const urlHasSubj = Boolean(searchParams.get("subject_id"));
        if (prefs.skip_prompts || window.localStorage.getItem(REMEMBER_KEY) === "1") {
          setRemember(true);
          if (!urlHasInst && prefs.institute_id) setInstituteId(String(prefs.institute_id));
          if (!urlHasSubj && prefs.subject_id) setSubjectId(String(prefs.subject_id));
        }
      }
    });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Предметы — каскадом от выбранного института + серверный поиск (без limit: 3000).
  const subjectIdRef = useRef(subjectId);
  subjectIdRef.current = subjectId;
  useEffect(() => {
    const controller = new AbortController();
    setSubjectsLoading(true);
    getSubjectsPage(
      {
        q: subjectSearch || undefined,
        limit: subjectSearch ? 50 : 100,
        institute_id: instituteId || undefined,
        include_id: subjectIdRef.current ? Number(subjectIdRef.current) || undefined : undefined,
      },
      controller.signal,
    )
      .then(({ items, total }) => {
        setSubjects(items);
        setSubjectsTotal(total);
        const current = subjectIdRef.current;
        if (current) {
          const matched = items.find((item) => String(item.id) === current);
          if (matched) setSubjectLabel(matched.canonical_name);
        }
      })
      .catch(() => {
        // Ошибка подгрузки предметов не должна ломать ручной ввод.
      })
      .finally(() => {
        if (!controller.signal.aborted) setSubjectsLoading(false);
      });
    return () => controller.abort();
  }, [instituteId, subjectSearch]);

  // Закрытие списка преподавателей при клике вне комбобокса.
  useEffect(() => {
    if (!teacherDropdownOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (teacherBoxRef.current && !teacherBoxRef.current.contains(event.target as Node)) {
        setTeacherDropdownOpen(false);
        setTeacherActiveIdx(-1);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [teacherDropdownOpen]);

  // Автодополнение преподавателей (слой «удобство», на безопасность не влияет).
  useEffect(() => {
    const value = form.teacher.trim();
    if (value.length < 2) {
      setTeacherSuggestions([]);
      setTeacherActiveIdx(-1);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      getAutocomplete("teachers", value, 6, controller.signal)
        .then((data) => {
          setTeacherSuggestions(data.items);
          setTeacherActiveIdx(-1);
        })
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
    let runningTotal =
      documents.reduce((sum, f) => sum + f.size, 0) +
      photos.reduce((sum, p) => sum + p.file.size, 0);

    for (const file of Array.from(incoming)) {
      const extMatch = /\.([a-z0-9]{1,10})$/i.exec(file.name);
      const ext = extMatch ? extMatch[1].toLowerCase() : "";
      if (!isImage(file) && !ALLOWED_EXTS.has(ext)) {
        rejected.push(`${file.name} (неподдерживаемый формат)`);
        continue;
      }
      if (file.size > MAX_FILE_BYTES) {
        rejected.push(`${file.name} (больше ${MAX_FILE_MB} МБ)`);
        continue;
      }
      if (runningTotal + file.size > MAX_TOTAL_BYTES) {
        rejected.push(`${file.name} (превышен суммарный лимит ${MAX_TOTAL_MB} МБ)`);
        continue;
      }
      if (isImage(file)) {
        if (photos.length + newPhotos.length >= MAX_PHOTOS) {
          rejected.push(`${file.name} (больше ${MAX_PHOTOS} фото)`);
          continue;
        }
        newPhotos.push({ file, url: URL.createObjectURL(file) });
        runningTotal += file.size;
      } else {
        if (documents.length + newDocuments.length >= MAX_FILES) {
          rejected.push(`${file.name} (больше ${MAX_FILES} документов)`);
          continue;
        }
        newDocuments.push(file);
        runningTotal += file.size;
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
    setUploadProgress(0);
    await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve()));

    const subject = subjects.find((item) => String(item.id) === subjectId);
    const discipline =
      subjectMode === "select"
        ? (subject?.canonical_name ?? subjectLabel)
        : manualSubject.trim();
    const institute = institutes.find((item) => String(item.id) === instituteId);

    const data = new FormData();
    data.append("title", form.title.trim());
    data.append("description", form.description.trim());
    data.append("type", form.type);
    if (form.teacher.trim()) data.append("teacher", form.teacher.trim());
    if (teacherId) data.append("teacher_id", teacherId);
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
      const uploaded = await uploadUgcMaterial(data, {
        onProgress: (percent) => setUploadProgress(percent),
      });
      setUploadProgress(100);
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

      if (uploaded.status === "rejected") {
        // W4-01: при отказе НЕ очищаем файлы, чтобы пользователь мог поправить метаданные.
        toast.error(uploaded.message);
      } else if (uploaded.status === "duplicate") {
        clearFiles();
        toast.info(uploaded.message);
      } else if (uploaded.status === "published") {
        clearFiles();
        toast.success(uploaded.message);
        if (uploaded.material_id) navigate(`/m/${uploaded.material_id}`);
      } else {
        clearFiles();
        toast.success(uploaded.message);
      }
    } catch (requestError) {
      const message =
        requestError instanceof Error ? requestError.message : "Ошибка при загрузке материала";
      setError(message);
      toast.error(message);
      setUploadProgress(null);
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
          <div
            role="alert"
            className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red"
          >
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
            <span className="mt-1 inline-flex items-center gap-2 tech-btn-ghost pointer-events-none text-xs">
              <FileUp size={13} /> Выбрать файлы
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
                addFiles(event.target.files);
                event.target.value = "";
              }}
            />
            <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-dim">
              Лимит: {MAX_FILE_MB} МБ/файл · {MAX_TOTAL_MB} МБ всего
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
          <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            <span>Название *</span>
            <span className={form.title.length > 170 ? "text-signal-amber" : "text-ink-dim"}>
              {form.title.length}/{MAX_TITLE_LENGTH}
            </span>
          </div>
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
          <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
            <span>Описание</span>
            <span className={form.description.length > 1800 ? "text-signal-amber" : "text-ink-dim"}>
              {form.description.length}/{MAX_DESC_LENGTH}
            </span>
          </div>
          <textarea
            value={form.description}
            onChange={(event) => setForm({ ...form, description: event.target.value })}
            className="tech-input min-h-[96px] resize-y placeholder:text-slate-500"
            placeholder="Кратко опишите, что внутри"
            maxLength={MAX_DESC_LENGTH}
          />
        </label>

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
              Институт
            </span>
            <select
              value={instituteId}
              onChange={(event) => {
                setInstituteId(event.target.value);
                setSubjectId("");
                setSubjectLabel("");
                setSubjectSearch("");
              }}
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
                className="min-h-[40px] px-1 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan transition-colors hover:text-ink"
              >
                {subjectMode === "select" ? "Ввести вручную" : "Выбрать из списка"}
              </button>
            </div>
            {subjectMode === "select" ? (
              <SearchableSelect
                options={subjectOptions}
                value={subjectId}
                onChange={(next) => {
                  setSubjectId(next);
                  const matched = subjects.find((item) => String(item.id) === next);
                  setSubjectLabel(matched?.canonical_name ?? "");
                }}
                onSearch={setSubjectSearch}
                loading={subjectsLoading}
                totalCount={subjectsTotal}
                selectedLabel={subjectLabel}
                emptyLabel={`Не указан${subjectsTotal !== null ? ` (${subjectsTotal})` : ""}`}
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

          <div ref={teacherBoxRef} className="relative block">
            <label
              htmlFor="upload-teacher-input"
              className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400"
            >
              Преподаватель
            </label>
            <input
              id="upload-teacher-input"
              role="combobox"
              aria-expanded={teacherDropdownOpen && teacherSuggestions.length > 0}
              aria-controls="upload-teacher-listbox"
              aria-autocomplete="list"
              aria-activedescendant={
                teacherDropdownOpen && teacherActiveIdx >= 0 && teacherSuggestions[teacherActiveIdx]
                  ? `upload-teacher-opt-${teacherSuggestions[teacherActiveIdx].id}`
                  : undefined
              }
              value={form.teacher}
              onFocus={() => {
                if (teacherSuggestions.length > 0) setTeacherDropdownOpen(true);
              }}
              onChange={(event) => {
                setForm({ ...form, teacher: event.target.value });
                setTeacherId("");
                setTeacherDropdownOpen(true);
                setTeacherActiveIdx(-1);
              }}
              onKeyDown={(event) => {
                if (!teacherDropdownOpen || teacherSuggestions.length === 0) {
                  if (event.key === "Escape") setTeacherDropdownOpen(false);
                  return;
                }
                if (event.key === "ArrowDown") {
                  event.preventDefault();
                  setTeacherActiveIdx((prev) =>
                    prev < teacherSuggestions.length - 1 ? prev + 1 : 0,
                  );
                } else if (event.key === "ArrowUp") {
                  event.preventDefault();
                  setTeacherActiveIdx((prev) =>
                    prev > 0 ? prev - 1 : teacherSuggestions.length - 1,
                  );
                } else if (event.key === "Enter" && teacherActiveIdx >= 0) {
                  event.preventDefault();
                  const picked = teacherSuggestions[teacherActiveIdx];
                  if (picked) {
                    setForm((prev) => ({ ...prev, teacher: picked.label }));
                    setTeacherId(String(picked.id));
                    setTeacherDropdownOpen(false);
                    setTeacherActiveIdx(-1);
                  }
                } else if (event.key === "Escape") {
                  setTeacherDropdownOpen(false);
                  setTeacherActiveIdx(-1);
                }
              }}
              className="tech-input placeholder:text-slate-500"
              placeholder="Например: Афонин А.А."
              maxLength={200}
              autoComplete="off"
            />
            {teacherDropdownOpen && teacherSuggestions.length > 0 && (
              <ul
                id="upload-teacher-listbox"
                role="listbox"
                aria-label="Подсказки преподавателей"
                className="absolute left-0 right-0 top-full z-20 mt-1 max-h-56 overflow-y-auto border border-line-strong bg-surface shadow-xl"
              >
                {teacherSuggestions.map((item, idx) => {
                  const selected = String(item.id) === teacherId;
                  const active = idx === teacherActiveIdx;
                  return (
                    <li
                      key={item.id}
                      id={`upload-teacher-opt-${item.id}`}
                      role="option"
                      aria-selected={selected || active}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => {
                        setForm((prev) => ({ ...prev, teacher: item.label }));
                        setTeacherId(String(item.id));
                        setTeacherDropdownOpen(false);
                        setTeacherActiveIdx(-1);
                      }}
                      className={`cursor-pointer px-3 py-2 text-xs transition-colors ${
                        active
                          ? "bg-cyan/15 text-ink"
                          : "text-ink-muted hover:bg-surface-2 hover:text-ink"
                      }`}
                    >
                      <div className="truncate font-medium text-ink">{item.label}</div>
                      {item.extra && (
                        <div className="truncate text-[11px] text-ink-dim">{item.extra}</div>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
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
            Запоминается в вашем профиле и синхронизируется с сайтом и Telegram-ботом.
          </span>
        </label>

        {/* Пошаговый статус отправки + честный XHR прогресс */}
        <div className="space-y-2 border-t border-line pt-4">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.08em]">
            <span className={step !== "idle" ? "text-cyan" : "text-slate-400"}>1 · Проверка</span>
            <span className="text-slate-400">→</span>
            <span className={step === "uploading" || step === "done" ? "text-cyan" : "text-slate-400"}>
              2 · Загрузка{step === "uploading" && uploadProgress !== null ? ` (${uploadProgress}%)` : ""}
            </span>
            <span className="text-slate-400">→</span>
            <span
              className={
                step !== "done" || !result
                  ? "text-slate-400"
                  : result.status === "published"
                    ? "text-signal-emerald"
                    : result.status === "rejected"
                      ? "text-signal-red"
                      : result.status === "duplicate"
                        ? "text-signal-amber"
                        : "text-cyan"
              }
            >
              3 ·{" "}
              {!result
                ? "Результат"
                : result.status === "published"
                  ? "Опубликовано в библиотеке"
                  : result.status === "duplicate"
                    ? "Уже есть в базе"
                    : result.status === "rejected"
                      ? "Отклонено"
                      : "На автоматической проверке"}
            </span>
          </div>

          {step === "uploading" && uploadProgress !== null && (
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={uploadProgress}
              className="h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2"
            >
              <div
                className="h-full bg-cyan transition-[width] duration-150"
                style={{ width: `${uploadProgress}%` }}
              />
            </div>
          )}
        </div>

        {result && (
          <div
            className={`border p-4 ${
              result.status === "published"
                ? "border-signal-emerald/40 bg-signal-emerald/5"
                : result.status === "rejected"
                  ? "border-signal-red/40 bg-signal-red/5"
                  : result.status === "duplicate"
                    ? "border-signal-amber/40 bg-signal-amber/5"
                    : "border-cyan/40 bg-cyan/5"
            }`}
          >
            <p className="text-sm font-semibold text-ink">{result.message}</p>
            {result.material_id &&
              (result.status === "published" || result.status === "duplicate") && (
                <Link
                  to={`/m/${result.material_id}`}
                  className="mt-1 inline-block text-xs text-cyan underline"
                >
                  {result.status === "duplicate"
                    ? "Открыть существующий материал"
                    : "Открыть материал"}
                </Link>
              )}
            {result.status === "pending" && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Отправлено на автоматическую проверку. Материал появится в библиотеке после
                одобрения.
              </p>
            )}
            {result.status === "rejected" && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Файлы сохранены в форме — поправьте метаданные и отправьте повторно.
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

