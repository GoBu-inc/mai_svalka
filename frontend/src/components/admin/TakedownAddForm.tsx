import { useState, type FormEvent } from "react";
import { Plus, ShieldBan } from "lucide-react";
import { AdminAuthError, createTakedownHash, takedownMaterial } from "../../api/admin";
import { useToast } from "../ToastProvider";
import { extractErrorMessage } from "./adminFormat";

type AddMode = "manual" | "material_hashes" | "material_takedown";

interface TakedownAddFormProps {
  onAuthError: (message: string) => void;
  onSuccess: () => void;
}

const MODE_OPTIONS: { key: AddMode; label: string }[] = [
  { key: "manual", label: "Вручную (SHA/dHash)" },
  { key: "material_hashes", label: "По material_id (только хеши)" },
  { key: "material_takedown", label: "Takedown материала + MinIO" },
];

export default function TakedownAddForm({ onAuthError, onSuccess }: TakedownAddFormProps) {
  const toast = useToast();
  const [addMode, setAddMode] = useState<AddMode>("manual");
  const [sha256Input, setSha256Input] = useState("");
  const [dhashInput, setDhashInput] = useState("");
  const [filenameInput, setFilenameInput] = useState("");
  const [materialIdInput, setMaterialIdInput] = useState("");
  const [reasonInput, setReasonInput] = useState("");
  const [confirmTakedown, setConfirmTakedown] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const reason = reasonInput.trim();
    if (!reason) {
      toast.error("Укажите причину блокировки.");
      return;
    }

    if (addMode === "manual") {
      const sha = sha256Input.trim();
      const dh = dhashInput.trim();
      if (!sha && !dh) {
        toast.error("Укажите SHA-256 или dHash.");
        return;
      }
      if (sha && !/^[0-9a-fA-F]{64}$/.test(sha)) {
        toast.error("SHA-256 должен состоять ровно из 64 hex-символов.");
        return;
      }
      if (dh && !/^[0-9a-fA-F]{16}$/.test(dh)) {
        toast.error("dHash должен состоять ровно из 16 hex-символов.");
        return;
      }
      setSubmitting(true);
      try {
        const res = await createTakedownHash({
          sha256: sha || null,
          dhash: dh || null,
          original_filename: filenameInput.trim() || null,
          reason,
          added_by: "admin-web",
        });
        toast.success(`Добавлено записей в реестр: ${res.added}.`);
        setSha256Input("");
        setDhashInput("");
        setFilenameInput("");
        setReasonInput("");
        onSuccess();
      } catch (err) {
        if (err instanceof AdminAuthError) {
          onAuthError(err.message);
          return;
        }
        toast.error(extractErrorMessage(err, "Ошибка добавления хеша."));
      } finally {
        setSubmitting(false);
      }
      return;
    }

    const rawMaterialId = materialIdInput.trim();
    if (!/^\d+$/.test(rawMaterialId)) {
      toast.error("Укажите корректный положительный числовой material_id.");
      return;
    }
    const materialId = Number.parseInt(rawMaterialId, 10);
    if (!Number.isSafeInteger(materialId) || materialId <= 0) {
      toast.error("Укажите корректный положительный material_id.");
      return;
    }
    if (addMode === "material_takedown" && !confirmTakedown) {
      setConfirmTakedown(true);
      return;
    }

    setSubmitting(true);
    try {
      if (addMode === "material_hashes") {
        const res = await createTakedownHash({
          material_id: materialId,
          reason,
          added_by: "admin-web",
        });
        toast.success(`Извлечено хешей из материала #${materialId}: ${res.added}.`);
      } else {
        const res = await takedownMaterial(materialId, { reason, added_by: "admin-web" });
        toast.success(
          `Takedown #${materialId}: хешей ${res.added_hashes}, удалений MinIO ${res.enqueued_deletes}.`,
        );
      }
      setMaterialIdInput("");
      setReasonInput("");
      setConfirmTakedown(false);
      onSuccess();
    } catch (err) {
      if (err instanceof AdminAuthError) {
        onAuthError(err.message);
        return;
      }
      toast.error(extractErrorMessage(err, "Ошибка обработки материала."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="tech-panel space-y-3 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="tech-kicker text-[#38BDF8]">DMCA / 152-ФЗ // HTTP 451</p>
          <h2 className="mt-0.5 text-sm font-semibold text-ink">
            Добавить в реестр takedown_hashes
          </h2>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {MODE_OPTIONS.map((opt) => (
            <button
              key={opt.key}
              type="button"
              onClick={() => {
                setAddMode(opt.key);
                setConfirmTakedown(false);
              }}
              className={`rounded-[3px] border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                addMode === opt.key
                  ? opt.key === "material_takedown"
                    ? "border-signal-red/60 bg-signal-red/15 text-signal-red"
                    : "border-[#0EA5E9] bg-[#0EA5E9]/15 text-[#38BDF8]"
                  : "border-line bg-[#060C16] text-ink-muted hover:text-ink"
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      {addMode === "manual" ? (
        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
          <input
            type="text"
            value={sha256Input}
            onChange={(e) => setSha256Input(e.target.value)}
            placeholder="SHA-256 (64 hex-символа)"
            className="tech-input py-2 font-mono text-xs"
          />
          <input
            type="text"
            value={dhashInput}
            onChange={(e) => setDhashInput(e.target.value)}
            placeholder="dHash (16 hex-символов)"
            className="tech-input py-2 font-mono text-xs"
          />
          <input
            type="text"
            value={filenameInput}
            onChange={(e) => setFilenameInput(e.target.value)}
            placeholder="Имя файла (опционально)"
            className="tech-input py-2 text-xs"
          />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
          <input
            type="number"
            min={1}
            value={materialIdInput}
            onChange={(e) => {
              setMaterialIdInput(e.target.value);
              setConfirmTakedown(false);
            }}
            placeholder="ID материала (например 1234)"
            className="tech-input py-2 font-mono text-xs"
          />
          <p className="self-center text-xs text-ink-muted sm:col-span-2">
            {addMode === "material_hashes"
              ? "Извлечёт SHA-256/dHash всех файлов материала без скрытия и удаления из MinIO."
              : "Запишет хеши в реестр, переведёт материал в rejected и поставит удаление объектов MinIO в Outbox."}
          </p>
        </div>
      )}

      <div className="flex flex-col gap-2.5 sm:flex-row">
        <input
          type="text"
          value={reasonInput}
          onChange={(e) => {
            setReasonInput(e.target.value);
            setConfirmTakedown(false);
          }}
          placeholder="Основание блокировки (обязательно)"
          className="tech-input flex-1 py-2 text-xs"
        />
        <button
          type="submit"
          disabled={submitting}
          className={`inline-flex shrink-0 items-center justify-center gap-1.5 rounded-[3px] px-4 py-2 text-xs font-semibold transition-colors disabled:opacity-50 ${
            addMode === "material_takedown"
              ? "bg-signal-red text-white hover:opacity-90"
              : "bg-[#0EA5E9] text-[#05080E] hover:bg-[#38BDF8]"
          }`}
        >
          {addMode === "material_takedown" ? <ShieldBan size={14} /> : <Plus size={14} />}
          {addMode === "material_takedown"
            ? confirmTakedown
              ? "Подтвердить Takedown + удаление MinIO"
              : "Выполнить Takedown"
            : "Добавить в реестр"}
        </button>
        {confirmTakedown && (
          <button
            type="button"
            onClick={() => setConfirmTakedown(false)}
            className="tech-btn-ghost shrink-0 px-3 py-2 text-xs"
          >
            Отмена
          </button>
        )}
      </div>
    </form>
  );
}
