import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, Plus, UploadCloud } from "lucide-react";
import {
  getInstitutes,
  getSubjectsPage,
  getUploadPrefs,
  saveUploadPrefs,
  uploadUgcMaterial,
  type Institute,
  type Subject,
  type UgcUploadResult,
} from "../api";
import { MATERIAL_TYPE_OPTIONS, instituteLabel } from "../lib/labels";
import SearchableSelect from "../components/SearchableSelect";
import UploadFilesDropzone, { type UploadPhotoItem } from "../components/UploadFilesDropzone";
import UploadTeacherField from "../components/UploadTeacherField";
import { DarkSelect } from "@/components/ui/select";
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
const REMEMBER_KEY = "mai_upload_remember";

const EMPTY_FORM = { title: "", description: "", type: "lab", teacher: "" };

type Step = "idle" | "checking" | "uploading" | "done";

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

  // Переход из карточки преподавателя: `/upload?teacher=Афонин%20А.А.`
  const [form, setForm] = useState(() => ({
    ...EMPTY_FORM,
    teacher: (searchParams.get("teacher") ?? "").trim(),
  }));
  const [documents, setDocuments] = useState<File[]>([]);
  const [photos, setPhotos] = useState<UploadPhotoItem[]>([]);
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
  const [instituteId, setInstituteId] = useState(() =>
    (searchParams.get("institute_id") ?? "").trim(),
  );
  const [subjectId, setSubjectId] = useState(() => (searchParams.get("subject_id") ?? "").trim());
  const [subjectMode, setSubjectMode] = useState<"select" | "manual">("select");
  const [manualSubject, setManualSubject] = useState("");
  const [remember, setRemember] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(REMEMBER_KEY) === "1",
  );
  const [teacherId, setTeacherId] = useState("");

  const loading = step === "checking" || step === "uploading";
  const instituteOptions = useMemo(
    () =>
      institutes.map((institute) => ({
        value: String(institute.id),
        label: instituteLabel(institute),
        title: institute.name,
      })),
    [institutes],
  );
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

  const photosRef = useRef<UploadPhotoItem[]>([]);
  photosRef.current = photos;
  useEffect(() => {
    return () => photosRef.current.forEach((item) => URL.revokeObjectURL(item.url));
  }, []);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const rejected: string[] = [];
    const newDocuments: File[] = [];
    const newPhotos: UploadPhotoItem[] = [];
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
        по {MAX_FILE_MB} МБ и до {MAX_PHOTOS} фото — они соберутся в один PDF. Форматы:{" "}
        {ACCEPT_LABEL}.
      </p>

      <form onSubmit={handleSubmit} className="tech-panel mt-6 space-y-5 p-5 sm:p-6">
        {error && (
          <div
            role="alert"
            className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red"
          >
            {error}
          </div>
        )}

        <UploadFilesDropzone
          accept={ACCEPT}
          acceptLabel={ACCEPT_LABEL}
          maxFileMb={MAX_FILE_MB}
          maxTotalMb={MAX_TOTAL_MB}
          documents={documents}
          photos={photos}
          onAddFiles={addFiles}
          onRemoveDocument={removeDocument}
          onRemovePhoto={removePhoto}
          onMovePhoto={movePhoto}
        />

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
          <div className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
              Институт
            </span>
            <DarkSelect
              value={instituteId}
              onValueChange={(next) => {
                setInstituteId(next);
                setSubjectId("");
                setSubjectLabel("");
                setSubjectSearch("");
              }}
              options={instituteOptions}
              emptyLabel="Не указан"
              ariaLabel="Институт"
            />
          </div>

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

          <div className="block">
            <span className="mb-1.5 block font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
              Тип материала
            </span>
            <DarkSelect
              value={form.type}
              onValueChange={(next) => setForm({ ...form, type: next })}
              options={MATERIAL_TYPE_OPTIONS}
              ariaLabel="Тип материала"
            />
          </div>

          <UploadTeacherField
            value={form.teacher}
            teacherId={teacherId}
            onChangeValue={(next) => {
              setForm({ ...form, teacher: next });
              setTeacherId("");
            }}
            onSelectTeacher={(label, id) => {
              setForm((prev) => ({ ...prev, teacher: label }));
              setTeacherId(id);
            }}
          />
        </div>

        <label className="flex cursor-pointer items-start gap-2.5 border border-line bg-surface-2 p-3">
          <input
            type="checkbox"
            checked={remember}
            onChange={(event) => setRemember(event.target.checked)}
            className="mt-0.5 h-4 w-4 accent-[#0EA5E9]"
          />
          <span className="text-xs leading-relaxed text-ink-muted">
            <span className="font-semibold text-ink">
              Запомнить институт и предмет для следующих загрузок
            </span>
            <br />
            Запоминается в вашем профиле и синхронизируется с сайтом и Telegram-ботом.
          </span>
        </label>

        <div className="space-y-2 border-t border-line pt-4">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.08em]">
            <span className={step !== "idle" ? "text-cyan" : "text-slate-400"}>1 · Проверка</span>
            <span className="text-slate-400">→</span>
            <span
              className={
                step === "uploading" || step === "done" ? "text-cyan" : "text-slate-400"
              }
            >
              2 · Загрузка
              {step === "uploading" && uploadProgress !== null ? ` (${uploadProgress}%)` : ""}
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
