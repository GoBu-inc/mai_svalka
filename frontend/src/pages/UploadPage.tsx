import { Link } from "react-router-dom";
import { ArrowLeft, Plus, UploadCloud } from "lucide-react";
import UploadFilesDropzone from "../components/UploadFilesDropzone";
import UploadMetadataFields from "../components/upload/UploadMetadataFields";
import {
  ACCEPT,
  ACCEPT_LABEL,
  MAX_FILE_MB,
  MAX_FILES,
  MAX_PHOTOS,
  MAX_TOTAL_MB,
  useUploadForm,
} from "../hooks/useUploadForm";
import { usePageTitle } from "../lib/usePageTitle";

export default function UploadPage() {
  usePageTitle("Загрузить материал");
  const u = useUploadForm();

  const tagsList = u.result && Array.isArray(u.result.tags) ? u.result.tags : [];

  return (
    <div className="mx-auto max-w-3xl px-5 py-12 sm:px-8">
      <Link
        to="/library"
        className="inline-flex min-h-[36px] items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim transition-colors hover:text-cyan"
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

      <form onSubmit={u.handleSubmit} className="tech-panel mt-6 space-y-5 p-5 sm:p-6">
        {u.error && (
          <div
            ref={u.errorAlertRef}
            role="alert"
            className="border border-signal-red/40 bg-signal-red/5 px-3 py-2.5 text-sm text-signal-red"
          >
            {u.error}
          </div>
        )}

        <UploadFilesDropzone
          accept={ACCEPT}
          acceptLabel={ACCEPT_LABEL}
          maxFileMb={MAX_FILE_MB}
          maxTotalMb={MAX_TOTAL_MB}
          documents={u.documents}
          photos={u.photos}
          onAddFiles={u.addFiles}
          onRemoveDocument={u.removeDocument}
          onRemovePhoto={u.removePhoto}
          onMovePhoto={u.movePhoto}
        />

        <UploadMetadataFields
          form={u.form}
          onChangeForm={u.setForm}
          instituteOptions={u.instituteOptions}
          instituteId={u.instituteId}
          onChangeInstitute={(next) => {
            u.setInstituteId(next);
            u.setSubjectId("");
            u.setSubjectLabel("");
            u.setSubjectSearch("");
          }}
          subjects={u.subjects}
          subjectOptions={u.subjectOptions}
          subjectId={u.subjectId}
          subjectLabel={u.subjectLabel}
          subjectsTotal={u.subjectsTotal}
          subjectsLoading={u.subjectsLoading}
          subjectMode={u.subjectMode}
          manualSubject={u.manualSubject}
          onToggleSubjectMode={() =>
            u.setSubjectMode((current) => (current === "select" ? "manual" : "select"))
          }
          onSelectSubject={(id, label) => {
            u.setSubjectId(id);
            u.setSubjectLabel(label);
          }}
          onSubjectSearch={u.setSubjectSearch}
          onChangeManualSubject={u.setManualSubject}
          teacherId={u.teacherId}
          onChangeTeacher={(next) => {
            u.setForm((prev) => ({ ...prev, teacher: next }));
            u.setTeacherId("");
          }}
          onSelectTeacher={(label, id) => {
            u.setForm((prev) => ({ ...prev, teacher: label }));
            u.setTeacherId(id);
          }}
        />

        <label className="flex cursor-pointer items-start gap-2.5 border border-line bg-surface-2 p-3">
          <input
            type="checkbox"
            checked={u.remember}
            onChange={(event) => u.setRemember(event.target.checked)}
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
            <span className={u.step !== "idle" ? "text-cyan" : "text-slate-400"}>1 · Проверка</span>
            <span className="text-slate-400">→</span>
            <span
              className={
                u.step === "uploading" || u.step === "done" ? "text-cyan" : "text-slate-400"
              }
            >
              2 · Загрузка
              {u.step === "uploading" && u.uploadProgress !== null
                ? ` (${u.uploadProgress}%)`
                : ""}
            </span>
            <span className="text-slate-400">→</span>
            <span
              className={
                u.step !== "done" || !u.result
                  ? "text-slate-400"
                  : u.result.status === "published"
                    ? "text-signal-emerald"
                    : u.result.status === "rejected"
                      ? "text-signal-red"
                      : u.result.status === "duplicate"
                        ? "text-signal-amber"
                        : "text-cyan"
              }
            >
              3 ·{" "}
              {!u.result
                ? "Результат"
                : u.result.status === "published"
                  ? "Опубликовано в библиотеке"
                  : u.result.status === "duplicate"
                    ? "Уже есть в базе"
                    : u.result.status === "rejected"
                      ? "Отклонено"
                      : "На автоматической проверке"}
            </span>
          </div>

          {u.step === "uploading" && u.uploadProgress !== null && (
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={u.uploadProgress}
              className="h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2"
            >
              <div
                className="h-full bg-cyan transition-[width] duration-150"
                style={{ width: `${u.uploadProgress}%` }}
              />
            </div>
          )}
        </div>

        {u.result && (
          <div
            className={`border p-4 ${
              u.result.status === "published"
                ? "border-signal-emerald/40 bg-signal-emerald/5"
                : u.result.status === "rejected"
                  ? "border-signal-red/40 bg-signal-red/5"
                  : u.result.status === "duplicate"
                    ? "border-signal-amber/40 bg-signal-amber/5"
                    : "border-cyan/40 bg-cyan/5"
            }`}
          >
            <p className="text-sm font-semibold text-ink">{u.result.message}</p>
            {tagsList.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {tagsList.map((tag) => (
                  <span key={tag} className="tech-badge border-line text-ink-dim">
                    {tag}
                  </span>
                ))}
              </div>
            )}
            {u.result.material_id &&
              (u.result.status === "published" || u.result.status === "duplicate") && (
                <Link
                  to={`/m/${u.result.material_id}`}
                  className="mt-1 inline-block text-xs text-cyan underline"
                >
                  {u.result.status === "duplicate"
                    ? "Открыть существующий материал"
                    : "Открыть материал"}
                </Link>
              )}
            {u.result.status === "pending" && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Отправлено на автоматическую проверку. Материал появится в библиотеке после
                одобрения.
              </p>
            )}
            {u.result.status === "rejected" && (
              <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                Файлы сохранены в форме — поправьте метаданные и отправьте повторно.
              </p>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <p className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-slate-400">
            <Plus size={11} />
            Файлов: {u.totalFiles} · документов {u.documents.length}/{MAX_FILES} · фото{" "}
            {u.photos.length}/{MAX_PHOTOS}
          </p>
          <button type="submit" disabled={u.loading} className="tech-btn-primary min-h-[44px]">
            <UploadCloud size={15} />
            {u.loading
              ? u.step === "checking"
                ? "Проверка…"
                : "Загрузка…"
              : "Отправить на модерацию"}
          </button>
        </div>
      </form>
    </div>
  );
}
