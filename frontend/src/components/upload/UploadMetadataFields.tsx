import type { Subject } from "../../api";
import type { SearchableSelectOption } from "../SearchableSelect";
import SearchableSelect from "../SearchableSelect";
import UploadTeacherField from "../UploadTeacherField";
import { DarkSelect, type SelectOption } from "@/components/ui/select";
import { MATERIAL_TYPE_OPTIONS } from "../../lib/labels";
import { MAX_DESC_LENGTH, MAX_TITLE_LENGTH } from "../../hooks/useUploadForm";

interface UploadFormState {
  title: string;
  description: string;
  type: string;
  teacher: string;
}

interface UploadMetadataFieldsProps {
  form: UploadFormState;
  onChangeForm: (updater: (prev: UploadFormState) => UploadFormState) => void;
  instituteOptions: SelectOption[];
  instituteId: string;
  onChangeInstitute: (next: string) => void;
  subjects: Subject[];
  subjectOptions: SearchableSelectOption[];
  subjectId: string;
  subjectLabel: string;
  subjectsTotal: number | null;
  subjectsLoading: boolean;
  subjectMode: "select" | "manual";
  manualSubject: string;
  onToggleSubjectMode: () => void;
  onSelectSubject: (id: string, label: string) => void;
  onSubjectSearch: (query: string) => void;
  onChangeManualSubject: (value: string) => void;
  teacherId: string;
  onChangeTeacher: (value: string) => void;
  onSelectTeacher: (label: string, id: string) => void;
}

/** Поля метаданных формы загрузки материала (название, описание, институт, предмет, тип, преподаватель). */
export default function UploadMetadataFields({
  form,
  onChangeForm,
  instituteOptions,
  instituteId,
  onChangeInstitute,
  subjects,
  subjectOptions,
  subjectId,
  subjectLabel,
  subjectsTotal,
  subjectsLoading,
  subjectMode,
  manualSubject,
  onToggleSubjectMode,
  onSelectSubject,
  onSubjectSearch,
  onChangeManualSubject,
  teacherId,
  onChangeTeacher,
  onSelectTeacher,
}: UploadMetadataFieldsProps) {
  return (
    <>
      <label className="block">
        <div className="mb-1.5 flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-[0.1em] text-slate-400">
          <span>Название *</span>
          <span className={form.title.length > 170 ? "text-signal-amber" : "text-ink-dim"}>
            {form.title.length}/{MAX_TITLE_LENGTH}
          </span>
        </div>
        <input
          value={form.title}
          onChange={(event) => onChangeForm((prev) => ({ ...prev, title: event.target.value }))}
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
          onChange={(event) =>
            onChangeForm((prev) => ({ ...prev, description: event.target.value }))
          }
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
            onValueChange={onChangeInstitute}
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
              onClick={onToggleSubjectMode}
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
                const matched = subjects.find((item) => String(item.id) === next);
                onSelectSubject(next, matched?.canonical_name ?? "");
              }}
              onSearch={onSubjectSearch}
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
              onChange={(event) => onChangeManualSubject(event.target.value)}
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
            onValueChange={(next) => onChangeForm((prev) => ({ ...prev, type: next }))}
            options={MATERIAL_TYPE_OPTIONS}
            ariaLabel="Тип материала"
          />
        </div>

        <UploadTeacherField
          value={form.teacher}
          teacherId={teacherId}
          onChangeValue={onChangeTeacher}
          onSelectTeacher={onSelectTeacher}
        />
      </div>
    </>
  );
}
