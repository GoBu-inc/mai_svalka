import { ChevronRight } from "lucide-react";
import type { StructureInstitute } from "../../api";

interface TreeBreadcrumbsProps {
  institute: StructureInstitute | null;
  groupCode: string | null;
  subjectName: string | null;
  onRoot: () => void;
  onInstitute: () => void;
  onGroup: () => void;
}

function instituteLabel(institute: StructureInstitute): string {
  return institute.short_name || `И${institute.number}`;
}

/**
 * Хлебные крошки дерева: `МАИ / И8 / М8О-202БВ-25 / Дифференциальные уравнения`.
 * Состояние шага живёт в URL, поэтому крошки кликабельны и работают с «Назад».
 */
export default function TreeBreadcrumbs({
  institute,
  groupCode,
  subjectName,
  onRoot,
  onInstitute,
  onGroup,
}: TreeBreadcrumbsProps) {
  const crumbClass = "transition-colors";
  return (
    <nav
      aria-label="Путь в дереве МАИ"
      className="mt-5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-ink-dim"
    >
      <button
        type="button"
        onClick={onRoot}
        className={`${crumbClass} ${institute ? "hover:text-cyan" : "text-cyan"}`}
      >
        МАИ
      </button>

      {institute && (
        <>
          <ChevronRight size={11} className="text-ink-dim" />
          <button
            type="button"
            onClick={onInstitute}
            title={institute.name}
            className={`${crumbClass} ${groupCode ? "hover:text-cyan" : "text-cyan"}`}
          >
            {instituteLabel(institute)}
          </button>
        </>
      )}

      {groupCode && (
        <>
          <ChevronRight size={11} className="text-ink-dim" />
          <button
            type="button"
            onClick={onGroup}
            className={`${crumbClass} ${subjectName ? "hover:text-cyan" : "text-cyan"} normal-case`}
          >
            {groupCode}
          </button>
        </>
      )}

      {subjectName && (
        <>
          <ChevronRight size={11} className="text-ink-dim" />
          <span className="max-w-[18rem] truncate text-cyan">{subjectName}</span>
        </>
      )}
    </nav>
  );
}
