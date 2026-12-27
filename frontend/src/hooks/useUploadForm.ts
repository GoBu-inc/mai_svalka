import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  getInstitutes,
  getSubjectsPage,
  getUploadPrefs,
  isAbortError,
  saveUploadPrefs,
  uploadUgcMaterial,
  type Institute,
  type Subject,
  type UgcUploadResult,
} from "../api";
import type { UploadPhotoItem } from "../components/UploadFilesDropzone";
import { useToast } from "../components/ToastProvider";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { instituteLabel } from "../lib/labels";

export const MAX_FILE_MB = 100;
const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
export const MAX_TOTAL_MB = 300;
const MAX_TOTAL_BYTES = MAX_TOTAL_MB * 1024 * 1024;
export const MAX_FILES = 5;
export const MAX_PHOTOS = 40;
export const MAX_TITLE_LENGTH = 200;
export const MAX_DESC_LENGTH = 2000;
const ALLOWED_EXTS = new Set(["pdf", "docx", "pptx", "txt", "md", "jpg", "jpeg", "png", "webp"]);
export const ACCEPT = ".pdf,.docx,.pptx,.txt,.md,image/jpeg,image/png,image/webp";
export const ACCEPT_LABEL = "PDF · DOCX · PPTX · TXT · MD · JPG · PNG · WEBP";
const REMEMBER_KEY = "mai_upload_remember";

const EMPTY_FORM = { title: "", description: "", type: "lab", teacher: "" };

export type UploadStep = "idle" | "checking" | "uploading" | "done";

const isImage = (file: File) => file.type.startsWith("image/");

function titleFromFileName(name: string): string {
  return name.replace(/\.[^.]+$/, "").replace(/_/g, " ").replace(/\s+/g, " ").trim().slice(0, MAX_TITLE_LENGTH);
}

/** Хук состояния, валидации и отправки формы загрузки материала (UGC). */
export function useUploadForm() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const toast = useToast();

  const [form, setForm] = useState(() => ({ ...EMPTY_FORM, teacher: (searchParams.get("teacher") ?? "").trim() }));
  const [documents, setDocuments] = useState<File[]>([]);
  const [photos, setPhotos] = useState<UploadPhotoItem[]>([]);
  const [step, setStep] = useState<UploadStep>("idle");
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
  const [remember, setRemember] = useState(
    () => typeof window !== "undefined" && window.localStorage.getItem(REMEMBER_KEY) === "1",
  );
  const [teacherId, setTeacherId] = useState("");

  const errorAlertRef = useRef<HTMLDivElement | null>(null);
  const uploadAbortRef = useRef<AbortController | null>(null);
  const photosRef = useRef<UploadPhotoItem[]>([]);
  photosRef.current = photos;

  const loading = step === "checking" || step === "uploading";
  const totalFiles = documents.length + photos.length;

  const instituteOptions = useMemo(
    () => institutes.map((i) => ({ value: String(i.id), label: instituteLabel(i), title: i.name })),
    [institutes],
  );
  const subjectOptions = useMemo(
    () => subjects.map((s) => ({ value: String(s.id), label: s.canonical_name, title: s.canonical_name })),
    [subjects],
  );

  useEffect(() => {
    if (error) errorAlertRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [error]);

  useEffect(() => {
    const controller = new AbortController();
    const initialInst = (searchParams.get("institute_id") ?? "").trim();
    const initialSubj = (searchParams.get("subject_id") ?? "").trim();
    Promise.allSettled([getInstitutes(controller.signal), getUploadPrefs(controller.signal)]).then(
      ([instResult, prefsResult]) => {
        if (controller.signal.aborted) return;
        if (instResult.status === "fulfilled") setInstitutes(instResult.value);
        if (prefsResult.status === "fulfilled") {
          const prefs = prefsResult.value;
          if (prefs.skip_prompts || window.localStorage.getItem(REMEMBER_KEY) === "1") {
            setRemember(true);
            if (!initialInst && prefs.institute_id) setInstituteId(String(prefs.institute_id));
            if (!initialSubj && prefs.subject_id) setSubjectId(String(prefs.subject_id));
          }
        }
      },
    );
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
        if (controller.signal.aborted) return;
        setSubjects(items);
        setSubjectsTotal(total);
        const current = subjectIdRef.current;
        if (current) {
          const matched = items.find((item) => String(item.id) === current);
          if (matched) setSubjectLabel(matched.canonical_name);
        }
      })
      .catch(() => undefined)
      .finally(() => { if (!controller.signal.aborted) setSubjectsLoading(false); });
    return () => controller.abort();
  }, [instituteId, subjectSearch]);

  useEffect(() => () => {
    uploadAbortRef.current?.abort();
    photosRef.current.forEach((item) => URL.revokeObjectURL(item.url));
  }, []);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const rejected: string[] = [];
    const newDocuments: File[] = [];
    const newPhotos: UploadPhotoItem[] = [];
    let runningTotal =
      documents.reduce((s, f) => s + f.size, 0) + photos.reduce((s, p) => s + p.file.size, 0);

    for (const file of Array.from(incoming)) {
      const extMatch = /\.([a-z0-9]{1,10})$/i.exec(file.name);
      const ext = extMatch ? extMatch[1].toLowerCase() : "";
      if (!isImage(file) && !ALLOWED_EXTS.has(ext)) { rejected.push(`${file.name} (неподдерживаемый формат)`); continue; }
      if (file.size > MAX_FILE_BYTES) { rejected.push(`${file.name} (больше ${MAX_FILE_MB} МБ)`); continue; }
      if (runningTotal + file.size > MAX_TOTAL_BYTES) { rejected.push(`${file.name} (превышен суммарный лимит ${MAX_TOTAL_MB} МБ)`); continue; }
      if (isImage(file)) {
        if (photos.length + newPhotos.length >= MAX_PHOTOS) { rejected.push(`${file.name} (больше ${MAX_PHOTOS} фото)`); continue; }
        newPhotos.push({ file, url: URL.createObjectURL(file) });
        runningTotal += file.size;
      } else {
        if (documents.length + newDocuments.length >= MAX_FILES) { rejected.push(`${file.name} (больше ${MAX_FILES} документов)`); continue; }
        newDocuments.push(file);
        runningTotal += file.size;
      }
    }

    if (rejected.length > 0) toast.error(`Не добавлено: ${rejected.join(", ")}`);
    if (newDocuments.length > 0) setDocuments((prev) => [...prev, ...newDocuments]);
    if (newPhotos.length > 0) setPhotos((prev) => [...prev, ...newPhotos]);
    if (documents.length === 0 && photos.length === 0 && incoming.length > 0) {
      const suggested = titleFromFileName(incoming[0].name);
      if (suggested) setForm((prev) => (prev.title.trim() ? prev : { ...prev, title: suggested }));
    }
    setResult(null);
  };

  const removeDocument = (idx: number) => setDocuments((prev) => prev.filter((_, i) => i !== idx));
  const removePhoto = (idx: number) => setPhotos((prev) => {
    if (prev[idx]) URL.revokeObjectURL(prev[idx].url);
    return prev.filter((_, i) => i !== idx);
  });
  const movePhoto = (idx: number, delta: number) => setPhotos((prev) => {
    const target = idx + delta;
    if (target < 0 || target >= prev.length) return prev;
    const next = [...prev];
    [next[idx], next[target]] = [next[target], next[idx]];
    return next;
  });
  const clearFiles = () => {
    photos.forEach((item) => URL.revokeObjectURL(item.url));
    setPhotos([]);
    setDocuments([]);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setResult(null);
    if (!form.title.trim()) { setError("Введите название материала"); return; }
    if (totalFiles === 0) { setError("Приложите файл или фотографии конспекта"); return; }

    uploadAbortRef.current?.abort();
    const controller = new AbortController();
    uploadAbortRef.current = controller;

    setStep("checking");
    setUploadProgress(0);
    await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve()));
    if (controller.signal.aborted) return;

    const subject = subjects.find((item) => String(item.id) === subjectId);
    const discipline = subjectMode === "select" ? (subject?.canonical_name ?? subjectLabel) : manualSubject.trim();
    const institute = institutes.find((item) => String(item.id) === instituteId);

    const data = new FormData();
    data.append("title", form.title.trim());
    data.append("description", form.description.trim());
    data.append("type", form.type);
    if (form.teacher.trim()) data.append("teacher", form.teacher.trim());
    if (teacherId) data.append("teacher_id", teacherId);
    if (discipline) data.append("discipline", discipline);
    if (subjectMode === "select" && subjectId) data.append("subject_id", subjectId);
    if (institute) { data.append("institute_id", String(institute.id)); data.append("institute", institute.name); }
    documents.forEach((file) => data.append("files", file));
    photos.forEach((item) => data.append("files", item.file, item.file.name));

    setStep("uploading");
    try {
      const uploaded = await uploadUgcMaterial(data, { onProgress: setUploadProgress, signal: controller.signal });
      if (controller.signal.aborted) return;
      setUploadProgress(100);
      setResult(uploaded);
      setStep("done");

      const payload = { institute_id: institute ? institute.id : null, subject_id: subjectMode === "select" && subjectId ? Number(subjectId) : null, skip_prompts: remember };
      if (remember) {
        window.localStorage.setItem(REMEMBER_KEY, "1");
        saveUploadPrefs(payload).catch(() => undefined);
      } else {
        window.localStorage.removeItem(REMEMBER_KEY);
        saveUploadPrefs({ ...payload, skip_prompts: false }).catch(() => undefined);
      }

      if (uploaded.status === "rejected") { toast.error(uploaded.message); }
      else if (uploaded.status === "duplicate") { clearFiles(); toast.info(uploaded.message); }
      else if (uploaded.status === "published") {
        clearFiles();
        toast.success(uploaded.message);
        if (uploaded.material_id) navigate(`/m/${uploaded.material_id}`);
      } else { clearFiles(); toast.success(uploaded.message); }
    } catch (requestError) {
      if (isAbortError(requestError)) return;
      const message = toRussianErrorMessage(requestError, "upload");
      setError(message);
      toast.error(message);
      setUploadProgress(null);
      setStep("idle");
    } finally {
      if (uploadAbortRef.current === controller) uploadAbortRef.current = null;
    }
  };

  return {
    form, setForm, documents, photos, step, loading, uploadProgress, error, errorAlertRef, result,
    instituteOptions, subjectOptions, subjects, subjectsTotal, subjectsLoading, subjectLabel,
    setSubjectLabel, setSubjectSearch, instituteId, setInstituteId, subjectId, setSubjectId,
    subjectMode, setSubjectMode, manualSubject, setManualSubject, remember, setRemember,
    teacherId, setTeacherId, totalFiles, addFiles, removeDocument, removePhoto, movePhoto, handleSubmit,
  };
}
