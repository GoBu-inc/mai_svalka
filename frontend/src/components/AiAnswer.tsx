import { Fragment } from "react";
import { Link } from "react-router-dom";
import { ExternalLink, FileText, UserRound } from "lucide-react";
import type { AiArticleRef, AiContext, AiSourceItem, AiTeacherRef } from "../api";
import { materialTypeMeta } from "../lib/labels";

/**
 * Общий рендер ответа ИИ: безопасный Markdown без dangerouslySetInnerHTML,
 * кликабельные цитаты `[N]`, источники (`source_items` → `/m/:id`) и
 * преподаватели (`teachers` → `/teachers/:id`).
 */

const CONTEXT_LABELS: Record<string, string> = {
  institute_id: "Институт",
  subject_id: "Предмет",
  teacher_id: "Преподаватель",
  material_type: "Тип материала",
};

const FALLBACK_LABELS: Record<string, string> = {
  without_type: "контекст расширен: без фильтра по типу",
  without_institute: "контекст расширен: без фильтра по институту",
  teacher_only: "контекст сужен до преподавателя",
  subject_only: "контекст сужен до предмета",
  global: "контекст расширен до всей библиотеки",
};

export interface AiContextDisplayLabels {
  institute?: string;
  subject?: string;
  teacher?: string;
}

/** Разрешает только безопасные `http:` и `https:` ссылки. */
export function isSafeHttpUrl(rawUrl?: string | null): boolean {
  if (!rawUrl || !rawUrl.trim()) return false;
  try {
    const parsed = new URL(rawUrl.trim());
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

/** Безопасный разбор inline Markdown: `**жирный**`, `*курсив*`, `` `код` ``, `[текст](url)`, цитаты `[N]`. */
function InlineText({
  text,
  sourceItems = [],
}: {
  text: string;
  sourceItems?: AiSourceItem[];
}) {
  const tokenRegex =
    /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]]+\]\([^)\s]+\)|\[\d{1,2}\]|\*[^*\n]+\*)/g;
  const parts = text.split(tokenRegex).filter((part) => part !== "");

  return (
    <>
      {parts.map((part, index) => {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
          return (
            <strong key={index} className="font-semibold text-ink">
              {part.slice(2, -2)}
            </strong>
          );
        }
        if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
          return (
            <code
              key={index}
              className="rounded-[2px] border border-line bg-surface-2 px-1 py-0.5 font-mono text-[12px] text-cyan"
            >
              {part.slice(1, -1)}
            </code>
          );
        }
        if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
          return (
            <em key={index} className="italic text-slate-200">
              {part.slice(1, -1)}
            </em>
          );
        }
        const linkMatch = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(part);
        if (linkMatch) {
          const [, label, href] = linkMatch;
          if (isSafeHttpUrl(href)) {
            return (
              <a
                key={index}
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-cyan underline underline-offset-2 hover:text-ink"
              >
                {label}
              </a>
            );
          }
          return <span key={index}>{label}</span>;
        }
        const citeMatch = /^\[(\d{1,2})\]$/.exec(part);
        if (citeMatch) {
          const citeIdx = Number.parseInt(citeMatch[1], 10);
          const source = citeIdx >= 1 ? sourceItems[citeIdx - 1] : undefined;
          if (source) {
            return (
              <Link
                key={index}
                to={`/m/${source.id}`}
                title={source.title}
                className="mx-0.5 inline-flex items-center rounded-[2px] border border-cyan/35 bg-cyan/10 px-1 py-0 align-baseline font-mono text-[10px] leading-tight text-cyan transition-colors hover:border-cyan hover:text-ink"
              >
                [{citeIdx}]
              </Link>
            );
          }
        }
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </>
  );
}

function parseTableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.trim());
}

function isTableSeparatorLine(line: string): boolean {
  const cells = parseTableCells(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
}

/** Безопасный рендер блоков Markdown: заголовки, списки, fenced code, таблицы, абзацы. */
export function RichText({
  text,
  sourceItems = [],
}: {
  text: string;
  sourceItems?: AiSourceItem[];
}) {
  const normalized = (text ?? "").replace(/\r\n/g, "\n");
  if (!normalized.trim()) return null;

  // Разделяем fenced code blocks (```...```), чтобы не ломать переносы внутри кода.
  const segments = normalized.split(/(```[\s\S]*?```)/g).filter((segment) => segment !== "");

  return (
    <div className="space-y-3 text-sm leading-relaxed text-ink">
      {segments.map((segment, segIndex) => {
        if (segment.startsWith("```") && segment.endsWith("```") && segment.length >= 6) {
          const inner = segment.slice(3, -3);
          const firstNewline = inner.indexOf("\n");
          const code =
            firstNewline >= 0 && /^[a-z0-9_+-]+$/i.test(inner.slice(0, firstNewline).trim())
              ? inner.slice(firstNewline + 1)
              : inner;
          return (
            <pre
              key={`code-${segIndex}`}
              className="overflow-x-auto rounded-[2px] border border-line bg-canvas p-3 font-mono text-xs leading-relaxed text-slate-200"
            >
              <code>{code.trimEnd()}</code>
            </pre>
          );
        }

        const blocks = segment
          .split(/\n{2,}/)
          .map((block) => block.trim())
          .filter(Boolean);

        return (
          <Fragment key={`seg-${segIndex}`}>
            {blocks.map((block, blockIndex) => {
              const key = `${segIndex}-${blockIndex}`;
              if (/^#{1,6}\s+/.test(block)) {
                return (
                  <p
                    key={key}
                    className="pt-1 font-mono text-[11px] uppercase tracking-[0.12em] text-cyan"
                  >
                    <InlineText
                      text={block.replace(/^#{1,6}\s+/, "")}
                      sourceItems={sourceItems}
                    />
                  </p>
                );
              }

              const lines = block
                .split("\n")
                .map((line) => line.trim())
                .filter(Boolean);

              if (
                lines.length >= 2 &&
                lines[0].includes("|") &&
                isTableSeparatorLine(lines[1])
              ) {
                const headers = parseTableCells(lines[0]);
                const bodyRows = lines.slice(2).filter((line) => line.includes("|"));
                return (
                  <div key={key} className="overflow-x-auto border border-line">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead className="bg-surface-2 font-mono text-[10px] uppercase tracking-[0.08em] text-cyan">
                        <tr>
                          {headers.map((header, hi) => (
                            <th key={hi} className="border-b border-line px-3 py-2 font-medium">
                              <InlineText text={header} sourceItems={sourceItems} />
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {bodyRows.map((rowLine, ri) => (
                          <tr key={ri} className="border-t border-line/60 odd:bg-canvas/40">
                            {parseTableCells(rowLine).map((cell, ci) => (
                              <td key={ci} className="px-3 py-2 text-ink-muted">
                                <InlineText text={cell} sourceItems={sourceItems} />
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                );
              }

              const isList =
                lines.length > 0 && lines.every((line) => /^([-*•]|\d+[.)])\s+/.test(line));
              if (isList) {
                return (
                  <ul key={key} className="list-disc space-y-1 pl-5 marker:text-cyan">
                    {lines.map((line, lineIndex) => (
                      <li key={lineIndex}>
                        <InlineText
                          text={line.replace(/^([-*•]|\d+[.)])\s+/, "")}
                          sourceItems={sourceItems}
                        />
                      </li>
                    ))}
                  </ul>
                );
              }

              return (
                <p key={key} className="whitespace-pre-wrap">
                  <InlineText text={block} sourceItems={sourceItems} />
                </p>
              );
            })}
          </Fragment>
        );
      })}
    </div>
  );
}

/** Источники ответа: с `id` — ссылки на `/m/:id`, без — просто плашки с названием. */
export function SourceChips({
  items,
  titles = [],
}: {
  items?: AiSourceItem[];
  titles?: string[];
}) {
  const linked = items ?? [];

  if (linked.length === 0 && titles.length === 0) return null;

  return (
    <div>
      <p className="tech-kicker mb-2">Источники</p>
      <div className="flex flex-wrap gap-2">
        {linked.length > 0
          ? linked.map((item, idx) => (
              <Link
                key={item.id}
                to={`/m/${item.id}`}
                className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted transition-colors hover:border-cyan/50 hover:text-cyan"
                title={item.title}
              >
                <span className="shrink-0 font-mono text-[10px] text-cyan">[{idx + 1}]</span>
                <FileText size={12} className="shrink-0" />
                <span className="min-w-0 max-w-[22rem] truncate normal-case">{item.title}</span>
              </Link>
            ))
          : titles.map((title) => (
              <span
                key={title}
                className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted"
                title={title}
              >
                <FileText size={12} className="shrink-0" />
                <span className="min-w-0 max-w-[22rem] truncate normal-case">{title}</span>
              </span>
            ))}
      </div>
    </div>
  );
}

/** Преподаватели из ответа: кликабельные чипсы с кодом кафедры. */
export function TeacherChips({ teachers }: { teachers: AiTeacherRef[] }) {
  if (teachers.length === 0) return null;

  return (
    <div>
      <p className="tech-kicker mb-2">Найденные преподаватели</p>
      <div className="flex flex-wrap gap-2">
        {teachers.map((teacher) => (
          <Link
            key={teacher.id}
            to={`/teachers/${teacher.id}`}
            className="tech-badge min-w-0 max-w-full border-ai/40 bg-ai/10 text-ink transition-colors hover:border-ai/80 hover:bg-ai/15"
            title={
              teacher.aliases.length > 0 ? `Прозвища: ${teacher.aliases.join(", ")}` : undefined
            }
          >
            <UserRound size={12} className="shrink-0 text-ai" />
            <span className="min-w-0 truncate normal-case">{teacher.full_name}</span>
            {teacher.department_code && (
              <span className="shrink-0 normal-case text-ink-dim">· Каф. {teacher.department_code}</span>
            )}
            {teacher.aliases.length > 0 && (
              <span className="shrink-0 normal-case text-ai">«{teacher.aliases[0]}»</span>
            )}
          </Link>
        ))}
      </div>
    </div>
  );
}

/** Статьи базы знаний (только безопасные http/https ссылки). */
export function KnowledgeArticleChips({ articles }: { articles: AiArticleRef[] }) {
  const safeArticles = articles.filter((article) => isSafeHttpUrl(article.url));
  if (safeArticles.length === 0) return null;

  return (
    <div>
      <p className="tech-kicker mb-2">Статьи базы знаний</p>
      <div className="flex flex-wrap gap-2">
        {safeArticles.map((article) => (
          <a
            key={article.id}
            href={article.url}
            target="_blank"
            rel="noopener noreferrer"
            className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted transition-colors hover:border-cyan/50 hover:text-cyan"
          >
            <ExternalLink size={11} className="shrink-0" />
            <span className="min-w-0 max-w-[22rem] truncate normal-case">{article.title}</span>
          </a>
        ))}
      </div>
    </div>
  );
}

/** Провайдер LLM скрыт из публичного интерфейса (W4-02 P2-25). */
export function ProviderBadge({ provider: _provider }: { provider?: string | null }) {
  return null;
}

/** Применённый контекст + индикатор расширения (`context_fallback`). */
export function ContextBadges({
  applied,
  fallback,
  contextLabels,
}: {
  applied?: AiContext;
  fallback?: string;
  contextLabels?: AiContextDisplayLabels;
}) {
  const chips = Object.entries(applied ?? {}).filter(
    ([, value]) => value !== null && value !== undefined && value !== "",
  ) as [string, string | number][];
  const fallbackLabel = fallback && fallback !== "none" ? FALLBACK_LABELS[fallback] : null;

  if (chips.length === 0 && !fallbackLabel) return null;

  const formatValue = (key: string, value: string | number): string => {
    if (key === "institute_id") return contextLabels?.institute || `№${value}`;
    if (key === "subject_id") return contextLabels?.subject || "выбранный";
    if (key === "teacher_id") return contextLabels?.teacher || "выбранный";
    if (key === "material_type") return materialTypeMeta(String(value)).label;
    return String(value);
  };

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {chips.map(([key, value]) => (
        <span key={key} className="tech-badge min-w-0 max-w-full border-line bg-surface-2 text-ink-muted">
          <span className="shrink-0 normal-case">{CONTEXT_LABELS[key] ?? key}:</span>
          <span className="min-w-0 truncate normal-case text-cyan">{formatValue(key, value)}</span>
        </span>
      ))}
      {fallbackLabel && (
        <span className="tech-badge min-w-0 max-w-full border-signal-amber/40 bg-signal-amber/10 text-signal-amber">
          <span className="normal-case">{fallbackLabel}</span>
        </span>
      )}
    </div>
  );
}
