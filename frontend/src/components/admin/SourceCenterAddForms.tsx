import { useState, type FormEvent } from "react";
import { Plus } from "lucide-react";
import {
  AdminAuthError,
  addRepository,
  addSiteSource,
  addTgSource,
} from "../../api/admin";
import { Button } from "@/components/ui/button";
import { useToast } from "../ToastProvider";
import { extractErrorMessage } from "./adminFormat";

export type AddFormMode = "site" | "repo" | "tg";

interface SourceCenterAddFormsProps {
  mode: AddFormMode;
  onAdded: () => void;
  onAuthError: (message: string) => void;
}

const META: Record<
  AddFormMode,
  { label: string; placeholder: string; buttonLabel: string; hint: string }
> = {
  site: {
    label: "Добавить сайт или папку Я.Диска",
    placeholder: "https://example.ru/materials или https://disk.yandex.ru/d/...",
    buttonLabel: "Добавить сайт",
    hint: "SSRF-проверка выполняется на сервере; после добавления обход сразу ставится в очередь.",
  },
  repo: {
    label: "Добавить GitHub или GitLab репозиторий",
    placeholder: "owner/repo, https://github.com/... или https://gitlab.com/...",
    buttonLabel: "Добавить репо",
    hint: "Поддерживаются github.com и gitlab.com. Инкрементальный сбор запустится автоматически.",
  },
  tg: {
    label: "Добавить Telegram-канал или группу вручную",
    placeholder: "@channel, https://t.me/... или -1001234567890",
    buttonLabel: "Добавить чат",
    hint: "Для массового подключения групп и каналов без ручного ввода используйте импорт из аккаунта.",
  },
};

export default function SourceCenterAddForms({
  mode,
  onAdded,
  onAuthError,
}: SourceCenterAddFormsProps) {
  const toast = useToast();
  const [value, setValue] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const meta = META[mode];

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const cleaned = value.trim();
    if (!cleaned || submitting) return;
    setSubmitting(true);
    try {
      if (mode === "site") {
        const res = await addSiteSource(cleaned);
        toast.success(res.message || "Сайт добавлен в источники.");
      } else if (mode === "repo") {
        const res = await addRepository(cleaned);
        toast.success(res.message || `Репозиторий ${res.full_name} добавлен.`);
      } else {
        const res = await addTgSource(cleaned);
        toast.success(res.message || "Telegram-источник добавлен.");
      }
      setValue("");
      onAdded();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Не удалось добавить источник."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form
      onSubmit={(e) => void handleSubmit(e)}
      className="tech-panel space-y-2 border-line bg-[#060C16]/80 p-3 sm:p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label
          htmlFor={`add-source-${mode}`}
          className="font-mono text-[11px] uppercase tracking-[0.08em] text-[#38BDF8]"
        >
          {meta.label}
        </label>
        <span className="text-[11px] text-ink-dim">{meta.hint}</span>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        <input
          id={`add-source-${mode}`}
          type="text"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={meta.placeholder}
          disabled={submitting}
          className="tech-input min-w-0 flex-1 py-1.5 text-xs"
        />
        <Button
          type="submit"
          size="sm"
          disabled={submitting || !value.trim()}
          className="shrink-0"
        >
          <Plus size={14} />
          {submitting ? "Добавление..." : meta.buttonLabel}
        </Button>
      </div>
    </form>
  );
}
