import { ExternalLink, Scale, ShieldAlert } from "lucide-react";
import { CONTACT_URL, TG_BOT_URL } from "../lib/env";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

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

/** Краткие правила площадки и порядок обращений по ПДн/авторским правам. */
export default function LegalModal({ open, onClose }: LegalModalProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) onClose();
      }}
    >
      <DialogContent className="max-w-[620px]" closeLabel="Закрыть окно правил">
        <DialogHeader>
          <p className="tech-kicker inline-flex items-center gap-1.5">
            <Scale size={12} /> Правила площадки
          </p>
          <DialogTitle>Правила и правообладателям</DialogTitle>
          <DialogDescription>
            Статус площадки (UGC), маскирование ПДн и порядок обращений правообладателей.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-4 space-y-3">
          {RULES.map((rule) => (
            <section key={rule.title} className="rounded-[2px] border border-line bg-surface-2 p-3.5">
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
      </DialogContent>
    </Dialog>
  );
}
