import { Fragment, type ReactNode } from "react";

/**
 * Small dependency-free Markdown renderer for reports.
 * Everything is rendered as React elements (no dangerouslySetInnerHTML), and
 * links are restricted to http(s) / mailto URLs.
 */

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  // Underscore emphasis is intentionally not parsed: report text is full of
  // identifiers such as stop_reason / status_code, and a naive `_..._` rule
  // swallowed the underscores and everything between them.
  const pattern =
    /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\((?:https?:\/\/|mailto:)[^)\s]+\)|\*[^*\n]+\*)/g;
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
        <strong key={key}>{renderInline(token.slice(2, -2), `${key}-b`)}</strong>,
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
            {renderInline(linkMatch[1], `${key}-l`)}
          </a>,
        );
      } else {
        nodes.push(<Fragment key={key}>{linkMatch ? linkMatch[1] : token}</Fragment>);
      }
    } else if (token.startsWith("*") && token.endsWith("*") && token.length > 2) {
      nodes.push(<em key={key}>{renderInline(token.slice(1, -1), `${key}-e`)}</em>);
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

export function Markdown({ source }: { source: string }) {
  const lines = (source ?? "").replace(/\r\n/g, "\n").split("\n");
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
        <pre className="md-pre" key={`b-${key++}`}>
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
      blocks.push(<Tag key={`b-${key++}`}>{renderInline(content, `b-${key}`)}</Tag>);
      index += 1;
      continue;
    }

    /* horizontal rule */
    if (isHorizontalRule(line)) {
      blocks.push(<hr key={`b-${key++}`} />);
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
        <div className="md-table-wrap" key={`b-${key++}`}>
          <table>
            <thead>
              <tr>
                {header.map((cell, cellIndex) => (
                  <th key={cellIndex}>{renderInline(cell, `th-${cellIndex}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {header.map((_, cellIndex) => (
                    <td key={cellIndex}>
                      {renderInline(row[cellIndex] ?? "", `td-${rowIndex}-${cellIndex}`)}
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
        <blockquote key={`b-${key++}`}>{renderInline(quoteLines.join("\n"), `q-${key}`)}</blockquote>,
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
        <ul key={`b-${key++}`}>
          {items.map((item, itemIndex) => (
            <li key={itemIndex}>
              {renderInline(renderListText(item), `ul-${key}-${itemIndex}`)}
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
        <ol key={`b-${key++}`} start={start}>
          {items.map((item, itemIndex) => (
            <li key={itemIndex}>
              {renderInline(renderListText(item), `ol-${key}-${itemIndex}`)}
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
      <p key={`b-${key++}`}>{renderInline(paragraphLines.join("\n"), `p-${key}`)}</p>,
    );
  }

  return <div className="report-markdown">{blocks}</div>;
}
