import { useEffect } from "react";
import { ExternalLink, Scale, ShieldAlert, X } from "lucide-react";
import { CONTACT_URL, TG_BOT_URL } from "../lib/env";

interface LegalModalProps {
  open: boolean;
  onClose: () => void;
}

const RULES: { title: string; body: string }[] = [
  {
    title: "Что такое STUDENT DUMP",
    body: "Неофициальная студенческая площадка с пользовательскими учебными материалами (UGC): конспектами, методичками, лабораторными и отзывами. Ресурс не является официальным сайтом МАИ и не аффилирован с университетом.",
  },
  {
    title: "Как пожаловаться на материал",
    body: "На карточке материала нажмите «Пожаловаться» и выберите причину: мусор, неверные метаданные, личные данные, дубль или битый файл. Жалоба попадает администратору и в автоматический триаж: битые файлы уходят в карантин, запрещённый контент скрывается, контакты маскируются.",
  },
  {
    title: "Личные данные (ПДн)",
    body: "E-mail, телефоны, ники и ссылки на личные профили маскируются автоматически. Если вы нашли свою персональную информацию и хотите её удалить — отправьте жалобу с причиной «Личные данные / контакты» и укажите ссылку на страницу: запись будет скрыта.",
  },
  {
    title: "Правообладателям",
    body: "Если вы автор или правообладатель и не согласны с размещением материала, отправьте жалобу на карточке (в комментарии укажите, что вы правообладатель) или напишите администратору: материал будет снят с публикации, а при необходимости — удалён с хранением.",
  },
];

/** Пакет G: краткие правила площадки и порядок обращений по ПДн/авторским правам. */
export default function LegalModal({ open, onClose }: LegalModalProps) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = prevOverflow;
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Правила и правообладателям"
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-canvas/80 px-4 py-8 backdrop-blur-sm sm:items-center"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-[620px] border border-line-strong bg-surface p-5 shadow-[0_24px_80px_rgba(0,0,0,0.6)] sm:p-6">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="tech-kicker inline-flex items-center gap-1.5">
              <Scale size={12} /> Правила площадки
            </p>
            <h2 className="mt-1.5 text-lg font-bold leading-snug text-ink">
              Правила и правообладателям
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть окно правил"
            className="grid h-8 w-8 shrink-0 place-items-center border border-line text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
          >
            <X size={14} />
          </button>
        </div>

        <div className="mt-4 space-y-3">
          {RULES.map((rule) => (
            <section key={rule.title} className="border border-line bg-surface-2 p-3.5">
              <h3 className="flex items-center gap-1.5 text-sm font-semibold text-ink">
                <ShieldAlert size={13} className="shrink-0 text-cyan" />
                {rule.title}
              </h3>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{rule.body}</p>
            </section>
          ))}
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4">
          <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-dim">
            Связаться с администратором:
          </span>
          {CONTACT_URL && (
            <a
              href={CONTACT_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="tech-btn-ghost text-xs"
            >
              Контакт администратора
              <ExternalLink size={12} />
            </a>
          )}
          {TG_BOT_URL && (
            <a
              href={TG_BOT_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="tech-btn-ghost text-xs"
            >
              Telegram-бот
              <ExternalLink size={12} />
            </a>
          )}
          {!CONTACT_URL && !TG_BOT_URL && (
            <span className="text-xs leading-relaxed text-ink-muted">
              используйте кнопку «Пожаловаться» на карточке материала — обращение увидит
              администратор.
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
