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
          const source =
            citeIdx >= 1
              ? (sourceItems.find((item) => item.index === citeIdx) ?? sourceItems[citeIdx - 1])
              : undefined;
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

interface MarkdownSegment {
  kind: "text" | "code";
  content: string;
}

/**
 * Разбивает текст на обычные сегменты и fenced code blocks (```...```).
 * Во время стрима незакрытый хвостовой блок кода также оформляется как `code`,
 * чтобы разметка и переносы строк не ломались до прихода закрывающих бэктиков.
 */
function splitMarkdownSegments(normalized: string, isStreaming: boolean): MarkdownSegment[] {
  const segments: MarkdownSegment[] = [];
  let cursor = 0;

  while (cursor < normalized.length) {
    const openIdx = normalized.indexOf("```", cursor);
    if (openIdx === -1) {
      const rest = normalized.slice(cursor);
      if (rest) segments.push({ kind: "text", content: rest });
      break;
    }

    if (openIdx > cursor) {
      segments.push({ kind: "text", content: normalized.slice(cursor, openIdx) });
    }

    const closeIdx = normalized.indexOf("```", openIdx + 3);
    if (closeIdx === -1) {
      const tail = normalized.slice(openIdx);
      if (isStreaming) {
        segments.push({ kind: "code", content: tail.slice(3) });
      } else {
        segments.push({ kind: "text", content: tail });
      }
      break;
    }

    segments.push({ kind: "code", content: normalized.slice(openIdx + 3, closeIdx) });
    cursor = closeIdx + 3;
  }

  return segments;
}

function renderCodeContent(rawInner: string): string {
  const firstNewline = rawInner.indexOf("\n");
  if (firstNewline >= 0 && /^[a-z0-9_+-]+$/i.test(rawInner.slice(0, firstNewline).trim())) {
    return rawInner.slice(firstNewline + 1).trimEnd();
  }
  return rawInner.trimEnd();
}

function padCells(cells: string[], expectedLength: number): string[] {
  if (cells.length >= expectedLength) return cells.slice(0, expectedLength);
  return [...cells, ...Array.from({ length: expectedLength - cells.length }, () => "")];
}

function StreamingCursor() {
  return (
    <span
      className="ml-1 inline-block h-3.5 w-1.5 animate-pulse rounded-[1px] bg-ai align-middle motion-reduce:animate-none"
      aria-hidden="true"
    />
  );
}

/** Безопасный рендер блоков Markdown: заголовки, списки, fenced code, таблицы, абзацы. */
export function RichText({
  text,
  sourceItems = [],
  isStreaming = false,
}: {
  text: string;
  sourceItems?: AiSourceItem[];
  isStreaming?: boolean;
}) {
  const normalized = (text ?? "").replace(/\r\n/g, "\n");
  if (!normalized.trim()) {
    if (!isStreaming) return null;
    return (
      <div className="flex items-center gap-2 text-sm text-ink-dim" aria-live="polite">
        <span
          className="inline-block h-4 w-2 animate-pulse rounded-[1px] bg-ai align-middle motion-reduce:animate-none"
          aria-hidden="true"
        />
        <span className="font-mono text-[11px] uppercase tracking-[0.1em]">Генерирую ответ…</span>
      </div>
    );
  }

  const segments = splitMarkdownSegments(normalized, isStreaming);

  return (
    <div className="space-y-3 text-sm leading-relaxed text-ink">
      {segments.map((segment, segIndex) => {
        const isLastSegment = segIndex === segments.length - 1;
        if (segment.kind === "code") {
          const code = renderCodeContent(segment.content);
          return (
            <pre
              key={`code-${segIndex}`}
              className="overflow-x-auto rounded-[2px] border border-line bg-canvas p-3 font-mono text-xs leading-relaxed text-slate-200"
            >
              <code>
                {code}
                {isStreaming && isLastSegment && <StreamingCursor />}
              </code>
            </pre>
          );
        }

        const blocks = segment.content
          .split(/\n{2,}/)
          .map((block) => block.trim())
          .filter(Boolean);

        return (
          <Fragment key={`seg-${segIndex}`}>
            {blocks.map((block, blockIndex) => {
              const key = `${segIndex}-${blockIndex}`;
              const isLastBlock = isLastSegment && blockIndex === blocks.length - 1;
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
                    {isStreaming && isLastBlock && <StreamingCursor />}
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
                  <Fragment key={key}>
                    <div className="overflow-x-auto border border-line">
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
                              {padCells(parseTableCells(rowLine), headers.length).map((cell, ci) => (
                                <td key={ci} className="px-3 py-2 text-ink-muted">
                                  <InlineText text={cell} sourceItems={sourceItems} />
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {isStreaming && isLastBlock && <StreamingCursor />}
                  </Fragment>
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
                        {isStreaming && isLastBlock && lineIndex === lines.length - 1 && (
                          <StreamingCursor />
                        )}
                      </li>
                    ))}
                  </ul>
                );
              }

              return (
                <p key={key} className="whitespace-pre-wrap">
                  <InlineText text={block} sourceItems={sourceItems} />
                  {isStreaming && isLastBlock && <StreamingCursor />}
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
                <span className="shrink-0 font-mono text-[10px] text-cyan">
                  [{item.index ?? idx + 1}]
                </span>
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
