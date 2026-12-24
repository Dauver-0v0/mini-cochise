import {
  Fragment,
  memo,
  useEffect,
  useId,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { Icon } from "./ui";

/**
 * Small dependency-free Markdown renderer for reports.
 * Everything is rendered as React elements (no dangerouslySetInnerHTML), and
 * links are restricted to http(s) / mailto URLs.
 */

export type EvidenceHandler = (eventId: string) => void;

function renderInline(
  text: string,
  keyPrefix: string,
  onEvidence?: EvidenceHandler,
): ReactNode[] {
  const nodes: ReactNode[] = [];
  // Underscore emphasis is intentionally not parsed: report text is full of
  // identifiers such as stop_reason / status_code, and a naive `_..._` rule
  // swallowed the underscores and everything between them.
  const pattern =
    /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\((?:https?:\/\/|mailto:)[^)\s]+\)|\*[^*\n]+\*|#E\d+)/g;
  let lastIndex = 0;
  let index = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(
        <Fragment key={`${keyPrefix}-t-${index++}`}>
          {text.slice(lastIndex, match.index)}
        </Fragment>,
      );
    }
    const token = match[0];
    const key = `${keyPrefix}-m-${index++}`;
    if (token.startsWith("`") && token.endsWith("`") && token.length > 1) {
      nodes.push(<code key={key}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("**") && token.endsWith("**") && token.length > 3) {
      nodes.push(
        <strong key={key}>
          {renderInline(token.slice(2, -2), `${key}-b`, onEvidence)}
        </strong>,
      );
    } else if (token.startsWith("[")) {
      const linkMatch = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
      if (linkMatch && /^(https?:\/\/|mailto:)/i.test(linkMatch[2])) {
        nodes.push(
          <a
            key={key}
            href={linkMatch[2]}
            target="_blank"
            rel="noreferrer noopener"
          >
            {renderInline(linkMatch[1], `${key}-l`, onEvidence)}
          </a>,
        );
      } else {
        nodes.push(<Fragment key={key}>{linkMatch ? linkMatch[1] : token}</Fragment>);
      }
    } else if (token.startsWith("*") && token.endsWith("*") && token.length > 2) {
      nodes.push(
        <em key={key}>
          {renderInline(token.slice(1, -1), `${key}-e`, onEvidence)}
        </em>,
      );
    } else if (token.startsWith("#E") && onEvidence) {
      const eventId = token.slice(1);
      nodes.push(
        <button
          key={key}
          type="button"
          className="evidence-ref"
          title={`查看证据回放 ${token}`}
          aria-label={`查看证据 ${token}`}
          onClick={() => onEvidence(eventId)}
        >
          {token}
        </button>,
      );
    } else {
      nodes.push(<Fragment key={key}>{token}</Fragment>);
    }
    lastIndex = match.index + token.length;
  }
  if (lastIndex < text.length) {
    nodes.push(
      <Fragment key={`${keyPrefix}-t-end`}>{text.slice(lastIndex)}</Fragment>,
    );
  }
  return nodes;
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  return (
    trimmed.includes("|") &&
    trimmed.includes("-") &&
    /^[\s|:\-]+$/.test(trimmed)
  );
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.trim());
}

function isHeading(line: string): boolean {
  return /^#{1,6}\s+/.test(line);
}

function isHorizontalRule(line: string): boolean {
  return /^\s*([-*_])(\s*\1){2,}\s*$/.test(line);
}

function isFence(line: string): boolean {
  return /^\s*```/.test(line);
}

function isUnorderedItem(line: string): boolean {
  return /^\s*[-*+]\s+/.test(line);
}

function isOrderedItem(line: string): boolean {
  return /^\s*\d+[.)]\s+/.test(line);
}

function isBlockquote(line: string): boolean {
  return /^\s*>\s?/.test(line);
}

function startsBlock(lines: string[], index: number): boolean {
  const line = lines[index];
  if (line === undefined) return true;
  if (line.trim() === "") return true;
  if (isHeading(line) || isFence(line) || isHorizontalRule(line)) return true;
  if (isUnorderedItem(line) || isOrderedItem(line) || isBlockquote(line)) {
    return true;
  }
  if (
    line.includes("|") &&
    index + 1 < lines.length &&
    isTableSeparator(lines[index + 1])
  ) {
    return true;
  }
  return false;
}

function renderListText(text: string): string {
  return text
    .replace(/^\[ \]\s+/, "☐ ")
    .replace(/^\[[xX]\]\s+/, "☑ ");
}

function renderBlocks(
  lines: string[],
  keyPrefix: string,
  onEvidence?: EvidenceHandler,
): ReactNode[] {
  const blocks: ReactNode[] = [];
  let index = 0;
  let key = 0;

  while (index < lines.length) {
    const line = lines[index];

    if (line.trim() === "") {
      index += 1;
      continue;
    }

    /* fenced code */
    if (isFence(line)) {
      const language = line.trim().replace(/^```/, "").trim();
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !isFence(lines[index])) {
        codeLines.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1; /* closing fence */
      blocks.push(
        <pre className="md-pre" key={`${keyPrefix}-b-${key++}`}>
          {language ? <span className="md-pre__lang">{language}</span> : null}
          <code>{codeLines.join("\n")}</code>
        </pre>,
      );
      continue;
    }

    /* heading */
    const headingMatch = /^(#{1,6})\s+(.*)$/.exec(line);
    if (headingMatch) {
      const level = Math.min(headingMatch[1].length, 6);
      const content = headingMatch[2].replace(/\s+#+\s*$/, "");
      const headings = ["h1", "h2", "h3", "h4", "h5", "h6"] as const;
      const Tag = headings[level - 1];
      blocks.push(
        <Tag key={`${keyPrefix}-b-${key++}`}>
          {renderInline(content, `${keyPrefix}-h-${key}`, onEvidence)}
        </Tag>,
      );
      index += 1;
      continue;
    }

    /* horizontal rule */
    if (isHorizontalRule(line)) {
      blocks.push(<hr key={`${keyPrefix}-b-${key++}`} />);
      index += 1;
      continue;
    }

    /* table */
    if (
      line.includes("|") &&
      index + 1 < lines.length &&
      isTableSeparator(lines[index + 1])
    ) {
      const header = splitTableRow(line);
      const rows: string[][] = [];
      index += 2;
      while (index < lines.length && lines[index].trim() !== "" && lines[index].includes("|")) {
        rows.push(splitTableRow(lines[index]));
        index += 1;
      }
      blocks.push(
        <div className="md-table-wrap" key={`${keyPrefix}-b-${key++}`}>
          <table>
            <thead>
              <tr>
                {header.map((cell, cellIndex) => (
                  <th key={cellIndex}>
                    {renderInline(cell, `${keyPrefix}-th-${cellIndex}`, onEvidence)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {header.map((_, cellIndex) => (
                    <td key={cellIndex}>
                      {renderInline(
                        row[cellIndex] ?? "",
                        `${keyPrefix}-td-${rowIndex}-${cellIndex}`,
                        onEvidence,
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    /* blockquote */
    if (isBlockquote(line)) {
      const quoteLines: string[] = [];
      while (index < lines.length && isBlockquote(lines[index])) {
        quoteLines.push(lines[index].replace(/^\s*>\s?/, ""));
        index += 1;
      }
      blocks.push(
        <blockquote key={`${keyPrefix}-b-${key++}`}>
          {renderInline(quoteLines.join("\n"), `${keyPrefix}-q-${key}`, onEvidence)}
        </blockquote>,
      );
      continue;
    }

    /* unordered list */
    if (isUnorderedItem(line)) {
      const items: string[] = [];
      while (index < lines.length && isUnorderedItem(lines[index])) {
        items.push(lines[index].replace(/^\s*[-*+]\s+/, ""));
        index += 1;
      }
      blocks.push(
        <ul key={`${keyPrefix}-b-${key++}`}>
          {items.map((item, itemIndex) => (
            <li key={itemIndex}>
              {renderInline(
                renderListText(item),
                `${keyPrefix}-ul-${key}-${itemIndex}`,
                onEvidence,
              )}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    /* ordered list */
    if (isOrderedItem(line)) {
      const items: string[] = [];
      const startMatch = /^\s*(\d+)[.)]\s+/.exec(line);
      const start = startMatch ? Number(startMatch[1]) : 1;
      while (index < lines.length && isOrderedItem(lines[index])) {
        items.push(lines[index].replace(/^\s*\d+[.)]\s+/, ""));
        index += 1;
      }
      blocks.push(
        <ol key={`${keyPrefix}-b-${key++}`} start={start}>
          {items.map((item, itemIndex) => (
            <li key={itemIndex}>
              {renderInline(
                renderListText(item),
                `${keyPrefix}-ol-${key}-${itemIndex}`,
                onEvidence,
              )}
            </li>
          ))}
        </ol>,
      );
      continue;
    }

    /* paragraph: consume until a blank line or another block starts */
    const paragraphLines: string[] = [line];
    index += 1;
    while (index < lines.length && !startsBlock(lines, index)) {
      paragraphLines.push(lines[index]);
      index += 1;
    }
    blocks.push(
      <p key={`${keyPrefix}-b-${key++}`}>
        {renderInline(paragraphLines.join("\n"), `${keyPrefix}-p-${key}`, onEvidence)}
      </p>,
    );
  }
  return blocks;
}

interface MarkdownSection {
  key: string;
  heading: string;
  lines: string[];
}

function splitSections(lines: string[]): {
  intro: string[];
  sections: MarkdownSection[];
} {
  const intro: string[] = [];
  const sections: Array<{ key: string; heading: string; lines: string[] }> = [];
  let current: { key: string; heading: string; lines: string[] } | null = null;
  let inFence = false;
  for (const line of lines) {
    if (isFence(line)) {
      inFence = !inFence;
      (current ? current.lines : intro).push(line);
      continue;
    }
    const headingMatch = !inFence ? /^##\s+(.*)$/.exec(line) : null;
    if (headingMatch) {
      const heading = headingMatch[1].replace(/\s+#+\s*$/, "");
      current = {
        key: `section-${sections.length}`,
        heading,
        lines: [],
      };
      sections.push(current);
      continue;
    }
    (current ? current.lines : intro).push(line);
  }
  return { intro, sections };
}

function plainHeading(text: string): string {
  return text.replace(/[`*_~]/g, "").replace(/\s+/g, " ").trim();
}

/**
 * Parsing is pure and proportional to the report size; memo keeps keystrokes
 * in sibling review/ask forms from re-parsing a long report on every render.
 * Every level-2 chapter gets its own expand/collapse control while the raw
 * Markdown source (and downloads) stay unchanged.
 */
export const Markdown = memo(function Markdown({
  source,
  onEvidence,
}: {
  source: string;
  onEvidence?: EvidenceHandler;
}) {
  const instanceId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const lines = useMemo(
    () => (source ?? "").replace(/\r\n/g, "\n").split("\n"),
    [source],
  );
  const { intro, sections } = useMemo(() => splitSections(lines), [lines]);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    setCollapsed(new Set());
  }, [source]);

  const toggleSection = (key: string) => {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  if (sections.length === 0) {
    return (
      <div className="report-markdown">
        {renderBlocks(lines, "md", onEvidence)}
      </div>
    );
  }

  const allCollapsed = sections.every((section) => collapsed.has(section.key));

  return (
    <div className="report-markdown md-chapters">
      {intro.some((line) => line.trim() !== "") ? (
        <div className="md-chapters__intro">
          {renderBlocks(intro, "intro", onEvidence)}
        </div>
      ) : null}
      <div className="md-chapters__toolbar" role="group" aria-label="报告章节展开与收起">
        <span className="md-chapters__meta">
          <Icon name="layers" size={15} aria-hidden="true" />
          {sections.length} 个章节
          <em>点击各章节右侧按钮可单独收起或展开</em>
        </span>
        <span className="md-chapters__actions">
          <button
            type="button"
            className="md-mini-btn"
            onClick={() =>
              setCollapsed(new Set(sections.map((section) => section.key)))
            }
            disabled={allCollapsed}
          >
            全部收起
          </button>
          <button
            type="button"
            className="md-mini-btn"
            onClick={() => setCollapsed(new Set())}
            disabled={collapsed.size === 0}
          >
            全部展开
          </button>
        </span>
      </div>
      <div className="md-chapters__list">
        {sections.map((section, sectionIndex) => {
          const isCollapsed = collapsed.has(section.key);
          const headingId = `${instanceId}-md-heading-${sectionIndex}`;
          const panelId = `${instanceId}-md-panel-${sectionIndex}`;
          const title = plainHeading(section.heading);
          return (
            <section
              key={section.key}
              className={`md-section${isCollapsed ? " is-collapsed" : ""}`}
              aria-labelledby={headingId}
            >
              <div className="md-section__head">
                <h2 id={headingId}>
                  {renderInline(
                    section.heading,
                    `${instanceId}-h2-${sectionIndex}`,
                    onEvidence,
                  )}
                </h2>
                <button
                  type="button"
                  className="md-section__toggle"
                  aria-expanded={!isCollapsed}
                  aria-controls={panelId}
                  aria-label={`${isCollapsed ? "展开" : "收起"}章节：${title}`}
                  title={isCollapsed ? `展开：${title}` : `收起：${title}`}
                  onClick={() => toggleSection(section.key)}
                >
                  <Icon name="chevron" size={15} aria-hidden="true" />
                  <span>{isCollapsed ? "展开" : "收起"}</span>
                </button>
              </div>
              <div
                id={panelId}
                className="md-section__body"
                hidden={isCollapsed}
              >
                {renderBlocks(section.lines, `md-${sectionIndex}`, onEvidence)}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
});
