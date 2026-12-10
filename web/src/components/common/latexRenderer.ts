import katex from "katex";

export type KatexRenderResult =
  | { ok: true; html: string }
  | { ok: false; fallback: string };

const DISPLAY_ONLY_ENVS =
  /\\begin\{(?:aligned|align\*?|gather\*?|gathered|equation\*?|eqnarray\*?|split|cases|matrix|pmatrix|bmatrix|Bmatrix|vmatrix|Vmatrix)\}/;

const LATEX_FALLBACK_SYMBOLS: ReadonlyArray<[RegExp, string]> = [
  [/\\begin\{(?:aligned|align\*?|gather\*?|gathered|equation\*?|eqnarray\*?|split)\}/g, ""],
  [/\\end\{(?:aligned|align\*?|gather\*?|gathered|equation\*?|eqnarray\*?|split)\}/g, ""],
  [/\\\\/g, "\n"],
  [/\s*&\s*/g, " "],
  [/\\text\{([^{}]*)\}/g, "$1"],
  [/\\mathrm\{([^{}]*)\}/g, "$1"],
  [/\\operatorname\{([^{}]*)\}/g, "$1"],
  [/\\cdot(?![a-zA-Z])/g, " · "],
  [/\\times(?![a-zA-Z])/g, " × "],
  [/\\div(?![a-zA-Z])/g, " ÷ "],
  [/\\pm(?![a-zA-Z])/g, " ± "],
  [/\\leq?(?![a-zA-Z])/g, " ≤ "],
  [/\\geq?(?![a-zA-Z])/g, " ≥ "],
  [/\\neq?(?![a-zA-Z])/g, " ≠ "],
  [/\\approx(?![a-zA-Z])/g, " ≈ "],
  [/\\rightarrow(?![a-zA-Z])|\\to(?![a-zA-Z])/g, " → "],
  [/\\Rightarrow(?![a-zA-Z])/g, " ⇒ "],
  [/\\sum(?![a-zA-Z])/g, "Σ"],
  [/\\prod(?![a-zA-Z])/g, "Π"],
  [/\\int(?![a-zA-Z])/g, "∫"],
  [/\\nabla(?![a-zA-Z])/g, "∇"],
  [/\\partial(?![a-zA-Z])/g, "∂"],
  [/\\infty(?![a-zA-Z])/g, "∞"],
  [/\\left\s*/g, ""],
  [/\\right\s*/g, ""],
];

/**
 * Formats LaTeX into readable plain notation if KaTeX cannot parse an expression.
 */
export function formatMathFallbackText(latex: string): string {
  let clean = latex.trim();
  for (let pass = 0; pass < 3; pass += 1) {
    clean = clean.replace(/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, "($1)/($2)");
    clean = clean.replace(/\\sqrt\{([^{}]+)\}/g, "√($1)");
  }
  for (const [pattern, replacement] of LATEX_FALLBACK_SYMBOLS) {
    clean = clean.replace(pattern, replacement);
  }
  return clean
    .split("\n")
    .map((line) => line.replace(/\s{2,}/g, " ").trim())
    .filter(Boolean)
    .join("\n");
}

/**
 * Safely normalizes common LLM LaTeX idioms to KaTeX-compatible equivalents
 * without changing mathematical meaning.
 */
export function normalizeLatexForKatex(latex: string): string {
  let out = latex.trim();
  // Unwrap redundant outer math delimiters if accidentally nested inside an environment/fence
  for (let pass = 0; pass < 2; pass += 1) {
    if (out.startsWith("$$") && out.endsWith("$$") && out.length > 4) {
      out = out.slice(2, -2).trim();
    } else if (out.startsWith("\\[") && out.endsWith("\\]") && out.length > 4) {
      out = out.slice(2, -2).trim();
    } else if (out.startsWith("\\(") && out.endsWith("\\)") && out.length > 4) {
      out = out.slice(2, -2).trim();
    } else if (
      out.startsWith("$") &&
      out.endsWith("$") &&
      !out.startsWith("$$") &&
      out.length > 2 &&
      !/[^\\]\$/.test(out.slice(1, -1))
    ) {
      out = out.slice(1, -1).trim();
    } else {
      break;
    }
  }

  // Convert legacy LaTeX environments unsupported by KaTeX into aligned/gathered
  out = out.replace(/\\begin\{eqnarray\*?\}/g, "\\begin{aligned}");
  out = out.replace(/\\end\{eqnarray\*?\}/g, "\\end{aligned}");

  // Common ML paper macros mapped safely to standard KaTeX macros
  out = out.replace(/\\bm\b/g, "\\boldsymbol");
  out = out.replace(/\\mathbbm\{/g, "\\mathbb{");

  // Escape unescaped `%` so percentages inside \text{95% confidence} do not truncate braces
  out = out.replace(/(^|[^\\])%/g, "$1\\%");

  return out;
}

/**
 * Repairs structurally truncated/unclosed LaTeX (e.g., token-limit truncation mid-\begin{aligned})
 * without discarding any complete mathematical terms.
 */
export function repairTruncatedLatex(latex: string): string {
  let out = normalizeLatexForKatex(latex);

  // Strip trailing orphan backslash or trailing empty line break `\\` right at EOF
  out = out.replace(/\\\\\s*$/, "").replace(/(?<!\\)\\\s*$/, "").trim();

  // Balance unclosed curly braces caused by mid-expression truncation
  let braceDepth = 0;
  let i = 0;
  while (i < out.length) {
    const ch = out[i];
    if (ch === "\\") {
      i += 2;
      continue;
    }
    if (ch === "{") {
      braceDepth += 1;
    } else if (ch === "}" && braceDepth > 0) {
      braceDepth -= 1;
    }
    i += 1;
  }
  if (braceDepth > 0) {
    out += "}".repeat(braceDepth);
  }

  // Append missing closing \end{env} tags in LIFO order for any unclosed environments
  const openEnvs: string[] = [];
  const envRe = /\\(begin|end)\{([a-zA-Z*]+)\}/g;
  let match: RegExpExecArray | null;
  while ((match = envRe.exec(out)) !== null) {
    if (match[1] === "begin") {
      openEnvs.push(match[2]);
    } else {
      const idx = openEnvs.lastIndexOf(match[2]);
      if (idx !== -1) {
        openEnvs.splice(idx, 1);
      }
    }
  }
  while (openEnvs.length > 0) {
    const env = openEnvs.pop()!;
    out = `${out}\n\\end{${env}}`;
  }

  return out.trim();
}

export function requiresDisplayMode(latex: string): boolean {
  return DISPLAY_ONLY_ENVS.test(latex);
}

/**
 * Renders LaTeX reliably using KaTeX. Tries strict verbatim rendering first,
 * then safe LLM normalization + truncated-environment repair, then readable fallback.
 */
export function renderKatexSafely(
  latex: string,
  displayMode: boolean,
  output: "html" | "htmlAndMathml" = "html",
): KatexRenderResult {
  const trimmed = latex.trim();
  if (!trimmed) {
    return { ok: false, fallback: "" };
  }

  const effectiveDisplay = displayMode || requiresDisplayMode(trimmed);
  const tryStrict = (expr: string): string | null => {
    try {
      const html = katex.renderToString(expr, {
        displayMode: effectiveDisplay,
        throwOnError: true,
        strict: "ignore",
        output,
      });
      if (!html || html.includes("katex-error")) {
        return null;
      }
      return html;
    } catch {
      return null;
    }
  };

  // 1. Try verbatim
  const direct = tryStrict(trimmed);
  if (direct) {
    return { ok: true, html: direct };
  }

  // 2. Try safe LLM macro / percentage normalization
  const normalized = normalizeLatexForKatex(trimmed);
  if (normalized !== trimmed) {
    const normHtml = tryStrict(normalized);
    if (normHtml) {
      return { ok: true, html: normHtml };
    }
  }

  // 3. Try structural repair for truncated environments/braces
  const repaired = repairTruncatedLatex(trimmed);
  if (repaired !== normalized) {
    const repairedHtml = tryStrict(repaired);
    if (repairedHtml) {
      return { ok: true, html: repairedHtml };
    }
  }

  return { ok: false, fallback: formatMathFallbackText(trimmed) };
}
