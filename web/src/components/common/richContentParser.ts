export type ContentBlock =
  | { kind: "heading"; level: 1 | 2 | 3; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "blockquote"; text: string }
  | { kind: "divider" }
  | { kind: "code"; language: string; code: string }
  | { kind: "math_block"; latex: string }
  | { kind: "table"; headers: string[]; rows: string[][] }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] };

export type InlineSegment =
  | { kind: "text"; text: string }
  | { kind: "bold"; text: string }
  | { kind: "italic"; text: string }
  | { kind: "code"; text: string }
  | { kind: "math_inline"; latex: string; display?: boolean };

const MATH_FENCE_LANGS = new Set(["latex", "math", "tex", "katex"]);

const LATEX_COMMAND_HINT_RE =
  /\\(?:begin|end|frac|dfrac|tfrac|sqrt|sum|int|prod|lim|alpha|beta|gamma|delta|epsilon|theta|lambda|mu|pi|sigma|omega|phi|psi|pm|cdot|times|leq|geq|neq|approx|equiv|to|rightarrow|Rightarrow|infty|partial|nabla|vec|hat|bar|tilde|mathbf|mathbb|mathcal|text|mathrm|left|right|log|exp|sin|cos|tan)\b/;

const ENV_BLOCK_NAMES =
  "(?:aligned|align\\*?|gather\\*?|gathered|equation\\*?|eqnarray\\*?|split|cases|matrix|pmatrix|bmatrix|Bmatrix|vmatrix|Vmatrix)";

function matchHeading(line: string): { level: 1 | 2 | 3; text: string } | null {
  const match =
    line.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/) ??
    line.match(/^(#{2,6})([^\s#].*?)\s*#*\s*$/);
  if (!match) {
    return null;
  }
  const rawLevel = match[1].length;
  const level = (rawLevel >= 3 ? 3 : rawLevel) as 1 | 2 | 3;
  const text = match[2].trim();
  if (!text) {
    return null;
  }
  return { level, text };
}

function isTableSeparatorLine(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("|")) return false;
  const cells = splitTableRow(trimmed);
  return (
    cells.length >= 2 &&
    cells.every((cell) => /^:?-{2,}:?$/.test(cell.trim()))
  );
}

function splitTableRow(line: string): string[] {
  let clean = line.trim();
  if (clean.startsWith("|")) clean = clean.slice(1);
  if (clean.endsWith("|")) clean = clean.slice(0, -1);
  return clean.split("|").map((cell) => cell.trim());
}

function startsMathDelimiter(trimmed: string): boolean {
  return (
    trimmed.startsWith("$$") ||
    trimmed.startsWith("\\[") ||
    new RegExp(`^\\\\begin\\{${ENV_BLOCK_NAMES}\\}`).test(trimmed)
  );
}

/**
 * Splits raw academic markdown/LaTeX into structured blocks without executing HTML.
 */
export function parseAcademicBlocks(markdown: string): ContentBlock[] {
  const normalized = markdown.replace(/\r\n/g, "\n").trim();
  if (!normalized) {
    return [];
  }

  const lines = normalized.split("\n");
  const blocks: ContentBlock[] = [];
  let i = 0;

  const flushParagraph = (buf: string[]) => {
    const text = buf.join(" ").trim();
    if (text) {
      blocks.push({ kind: "paragraph", text });
    }
    buf.length = 0;
  };

  let paragraphBuf: string[] = [];

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    // Fenced code / explicit math fence ```lang
    if (trimmed.startsWith("```")) {
      flushParagraph(paragraphBuf);
      const lang = trimmed.slice(3).trim();
      const langLower = lang.toLowerCase();
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      const rawBody = codeLines.join("\n");
      if (
        MATH_FENCE_LANGS.has(langLower) &&
        LATEX_COMMAND_HINT_RE.test(rawBody)
      ) {
        let inner = rawBody.trim();
        if (inner.startsWith("$$") && inner.endsWith("$$") && inner.length > 4) {
          inner = inner.slice(2, -2).trim();
        } else if (
          inner.startsWith("\\[") &&
          inner.endsWith("\\]") &&
          inner.length > 4
        ) {
          inner = inner.slice(2, -2).trim();
        }
        if (inner) {
          blocks.push({ kind: "math_block", latex: inner });
        }
      } else {
        blocks.push({
          kind: "code",
          language: lang,
          code: rawBody,
        });
      }
      i += 1;
      continue;
    }

    // Markdown table (header line + | --- | --- | separator)
    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      isTableSeparatorLine(lines[i + 1])
    ) {
      flushParagraph(paragraphBuf);
      const headers = splitTableRow(trimmed);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes("|")) {
          break;
        }
        const cells = splitTableRow(rowLine);
        while (cells.length < headers.length) {
          cells.push("");
        }
        rows.push(cells.slice(0, headers.length));
        i += 1;
      }
      blocks.push({ kind: "table", headers, rows });
      continue;
    }

    // Multi-line bracket math block: "[" on its own line, LaTeX body, "]" on its own line
    if (trimmed === "[") {
      let j = i + 1;
      const innerLines: string[] = [];
      let closed = false;
      while (j < lines.length) {
        if (lines[j].trim() === "]") {
          closed = true;
          break;
        }
        innerLines.push(lines[j]);
        j += 1;
      }
      const joined = innerLines.join("\n").trim();
      if (closed && joined && LATEX_COMMAND_HINT_RE.test(joined)) {
        flushParagraph(paragraphBuf);
        blocks.push({ kind: "math_block", latex: joined });
        i = j + 1;
        continue;
      }
    }

    // Display math block $$...$$, \[...\], \begin{...}...\end{...}, or single-bracket LaTeX equation [ ... ]
    const isBracketBlock = trimmed.startsWith("\\[");
    const isDollarBlock = trimmed.startsWith("$$");
    const envStartMatch = trimmed.match(
      new RegExp(`^\\\\begin\\{(${ENV_BLOCK_NAMES})\\}`),
    );
    const isEnvBlock = envStartMatch !== null;
    const isSquareLatexBlock =
      /^\[[^\]]+\]$/.test(trimmed) && LATEX_COMMAND_HINT_RE.test(trimmed);

    if (isSquareLatexBlock) {
      flushParagraph(paragraphBuf);
      const inner = trimmed.slice(1, -1).trim();
      if (inner) {
        blocks.push({ kind: "math_block", latex: inner });
      }
      i += 1;
      continue;
    }

    if (isDollarBlock || isBracketBlock || isEnvBlock) {
      flushParagraph(paragraphBuf);
      if (isEnvBlock) {
        const envName = envStartMatch[1];
        const endToken = `\\end{${envName}}`;
        const mathLines: string[] = [];
        const endOnSameLine = trimmed.indexOf(endToken);
        if (endOnSameLine !== -1) {
          const expr = trimmed.slice(0, endOnSameLine + endToken.length).trim();
          const remainder = trimmed.slice(endOnSameLine + endToken.length).trim();
          if (expr) {
            blocks.push({ kind: "math_block", latex: expr });
          }
          if (remainder) {
            paragraphBuf.push(remainder);
          }
          i += 1;
          continue;
        }

        mathLines.push(trimmed);
        i += 1;
        while (i < lines.length) {
          const cur = lines[i];
          const curTrim = cur.trim();
          const closeIdx = cur.indexOf(endToken);
          if (closeIdx !== -1) {
            mathLines.push(cur.slice(0, closeIdx + endToken.length));
            const remainder = cur.slice(closeIdx + endToken.length).trim();
            if (remainder && remainder !== "$$" && remainder !== "\\]") {
              paragraphBuf.push(remainder);
            }
            i += 1;
            break;
          }
          // Stop cleanly if a blank line wasn't reached and a new non-math $$ closes cleanly
          if (curTrim === "$$" || curTrim === "\\]") {
            i += 1;
            break;
          }
          mathLines.push(cur);
          i += 1;
        }
        const latex = mathLines.join("\n").trim();
        if (latex) {
          blocks.push({ kind: "math_block", latex });
        }
        continue;
      }

      const openToken = isBracketBlock ? "\\[" : "$$";
      const closeToken = isBracketBlock ? "\\]" : "$$";

      // Check if closing delimiter appears on the SAME line (even with trailing prose!)
      const sameLineCloseIdx = trimmed.indexOf(closeToken, openToken.length);
      if (sameLineCloseIdx !== -1) {
        const inner = trimmed.slice(openToken.length, sameLineCloseIdx).trim();
        const remainder = trimmed
          .slice(sameLineCloseIdx + closeToken.length)
          .trim();
        if (inner) {
          blocks.push({ kind: "math_block", latex: inner });
        }
        if (remainder) {
          paragraphBuf.push(remainder);
        }
        i += 1;
        continue;
      }

      const mathLines: string[] = [trimmed.slice(openToken.length)];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        const closeIdx = cur.indexOf(closeToken);
        if (closeIdx !== -1) {
          mathLines.push(cur.slice(0, closeIdx));
          const remainder = cur.slice(closeIdx + closeToken.length).trim();
          if (remainder) {
            paragraphBuf.push(remainder);
          }
          i += 1;
          break;
        }
        mathLines.push(cur);
        i += 1;
      }
      const latex = mathLines.join("\n").trim();
      if (latex) {
        blocks.push({ kind: "math_block", latex });
      }
      continue;
    }

    // Blank line
    if (!trimmed) {
      flushParagraph(paragraphBuf);
      i += 1;
      continue;
    }

    // Bare empty hash lines (e.g., stray "###")
    if (/^#{1,6}\s*$/.test(trimmed)) {
      flushParagraph(paragraphBuf);
      i += 1;
      continue;
    }

    // Setext heading: single paragraph line followed by === or ---
    if (
      paragraphBuf.length === 1 &&
      (/^[=]{3,}\s*$/.test(trimmed) || /^[-]{3,}\s*$/.test(trimmed))
    ) {
      const headingText = paragraphBuf.pop()!.trim();
      const level = trimmed.startsWith("=") ? 1 : 2;
      blocks.push({ kind: "heading", level, text: headingText });
      i += 1;
      continue;
    }

    // Horizontal divider --- / *** / ___
    if (/^(?:[-*_]\s*){3,}$/.test(trimmed)) {
      flushParagraph(paragraphBuf);
      blocks.push({ kind: "divider" });
      i += 1;
      continue;
    }

    // ATX Headings (# .. ######, with or without space for ##+)
    const heading = matchHeading(trimmed);
    if (heading) {
      flushParagraph(paragraphBuf);
      blocks.push({ kind: "heading", level: heading.level, text: heading.text });
      i += 1;
      continue;
    }

    // Blockquote
    if (trimmed.startsWith("> ")) {
      flushParagraph(paragraphBuf);
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith("> ")) {
        quoteLines.push(lines[i].trim().slice(2));
        i += 1;
      }
      blocks.push({ kind: "blockquote", text: quoteLines.join(" ").trim() });
      continue;
    }

    // Unordered list
    if (/^[-*]\s+/.test(trimmed)) {
      flushParagraph(paragraphBuf);
      const items: string[] = [];
      while (
        i < lines.length &&
        /^[-*]\s+/.test(lines[i].trim()) &&
        !startsMathDelimiter(lines[i].trim())
      ) {
        items.push(lines[i].trim().replace(/^[-*]\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ul", items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      flushParagraph(paragraphBuf);
      const items: string[] = [];
      while (
        i < lines.length &&
        /^\d+\.\s+/.test(lines[i].trim()) &&
        !startsMathDelimiter(lines[i].trim())
      ) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ol", items });
      continue;
    }

    // Handle multi-line display equation appended mid-line: e.g. "Step 1: $$\begin{aligned}"
    const midDollarIdx = trimmed.indexOf("$$");
    const midBracketIdx = trimmed.indexOf("\\[");
    const midEnvMatch = trimmed.match(
      new RegExp(`\\\\begin\\{(${ENV_BLOCK_NAMES})\\}`),
    );
    if (midDollarIdx > 0 || midBracketIdx > 0 || (midEnvMatch && (midEnvMatch.index ?? 0) > 0)) {
      const candidates = [
        midDollarIdx > 0 ? { idx: midDollarIdx, tok: "$$" } : null,
        midBracketIdx > 0 ? { idx: midBracketIdx, tok: "\\[" } : null,
        midEnvMatch && (midEnvMatch.index ?? 0) > 0
          ? { idx: midEnvMatch.index!, tok: midEnvMatch[0] }
          : null,
      ].filter((x): x is { idx: number; tok: string } => x !== null);
      candidates.sort((a, b) => a.idx - b.idx);
      const first = candidates[0];
      const closeTok =
        first.tok === "$$"
          ? "$$"
          : first.tok === "\\["
            ? "\\]"
            : `\\end{${midEnvMatch?.[1] ?? ""}}`;
      const sameClose = trimmed.indexOf(closeTok, first.idx + first.tok.length);
      if (sameClose === -1) {
        // Multi-line equation started mid-line: flush prefix prose and treat rest as math block
        const prefix = trimmed.slice(0, first.idx).trim();
        if (prefix) {
          paragraphBuf.push(prefix);
          flushParagraph(paragraphBuf);
        }
        lines[i] = trimmed.slice(first.idx);
        continue;
      }
    }

    paragraphBuf.push(trimmed);
    i += 1;
  }

  flushParagraph(paragraphBuf);
  return blocks;
}

/**
 * Tokenizes inline markdown and LaTeX math ($$...$$, $...$, \(...\), \[...\], bare \begin{env}...\end{env}) safely.
 */
export function parseInlineSegments(
  text: string,
  allowEmphasis = true,
): InlineSegment[] {
  const segments: InlineSegment[] = [];
  const basePattern =
    `(\\$\\$([\\s\\S]+?)\\$\\$|\\\\\\[([\\s\\S]+?)\\\\\\]|\\\\\\(([\\s\\S]+?)\\\\\\)|(\\\\begin\\{(${ENV_BLOCK_NAMES})\\}[\\s\\S]*?\\\\end\\{\\6\\})|\`([^\`]+)\`|\\$([^\\s$][^$\\n]*?[^\\s$]|[^\\s$])\\$|\\$\\s+([^$\\n]*?[\\\\=^_{}<>+\\-*/|][^$\\n]*?)\\s+\\$`;
  const pattern = allowEmphasis
    ? new RegExp(`${basePattern}|\\*\\*([^*]+)\\*\\*|\\*([^*\n]+)\\*)`, "g")
    : new RegExp(`${basePattern})`, "g");

  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ kind: "text", text: text.slice(lastIndex, match.index) });
    }

    if (match[2] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[2].trim(), display: true });
    } else if (match[3] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[3].trim(), display: true });
    } else if (match[4] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[4].trim(), display: false });
    } else if (match[5] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[5].trim(), display: true });
    } else if (match[7] !== undefined) {
      segments.push({ kind: "code", text: match[7] });
    } else if (match[8] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[8].trim(), display: false });
    } else if (match[9] !== undefined) {
      segments.push({ kind: "math_inline", latex: match[9].trim(), display: false });
    } else if (allowEmphasis && match[10] !== undefined) {
      segments.push({ kind: "bold", text: match[10] });
    } else if (allowEmphasis && match[11] !== undefined) {
      segments.push({ kind: "italic", text: match[11] });
    }

    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < text.length) {
    segments.push({ kind: "text", text: text.slice(lastIndex) });
  }

  return segments;
}
