import { renderKatexSafely } from "../components/common/latexRenderer";
import {
  parseAcademicBlocks,
  parseInlineSegments,
} from "../components/common/richContentParser";
import { escapeHtml } from "./exportUtils";

function renderKatexHtml(latex: string, displayMode: boolean): string {
  const rendered = renderKatexSafely(latex, displayMode, "htmlAndMathml");
  if (rendered.ok) {
    return rendered.html;
  }
  return `<code>${escapeHtml(rendered.fallback)}</code>`;
}

function renderInlineHtml(text: string): string {
  const segments = parseInlineSegments(text);
  return segments
    .map((seg) => {
      if (seg.kind === "math_inline") {
        return renderKatexHtml(seg.latex, Boolean(seg.display));
      }
      if (seg.kind === "code") {
        return `<code class="inline-code">${escapeHtml(seg.text)}</code>`;
      }
      if (seg.kind === "bold") {
        return `<strong>${escapeHtml(seg.text)}</strong>`;
      }
      if (seg.kind === "italic") {
        return `<em>${escapeHtml(seg.text)}</em>`;
      }
      return escapeHtml(seg.text);
    })
    .join("");
}

export function renderMarkdownMathToHtml(markdown: string): string {
  if (!markdown.trim()) return "";
  const blocks = parseAcademicBlocks(markdown);
  return blocks
    .map((block) => {
      if (block.kind === "heading") {
        const level = Math.min(4, Math.max(1, block.level));
        return `<h${level}>${renderInlineHtml(block.text)}</h${level}>`;
      }
      if (block.kind === "math_block") {
        return `<div class="math-block">${renderKatexHtml(block.latex, true)}</div>`;
      }
      if (block.kind === "table") {
        const ths = block.headers
          .map((h) => `<th>${renderInlineHtml(h)}</th>`)
          .join("");
        const trs = block.rows
          .map(
            (row) =>
              `<tr>${row.map((c) => `<td>${renderInlineHtml(c)}</td>`).join("")}</tr>`,
          )
          .join("");
        return `<table class="academic-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`;
      }
      if (block.kind === "code") {
        return `<pre class="code-block"><code>${escapeHtml(block.code)}</code></pre>`;
      }
      if (block.kind === "divider") {
        return "<hr />";
      }
      if (block.kind === "blockquote") {
        return `<blockquote>${renderInlineHtml(block.text)}</blockquote>`;
      }
      if (block.kind === "ul" || block.kind === "ol") {
        const tag = block.kind;
        const items = block.items
          .map((item) => `<li>${renderInlineHtml(item)}</li>`)
          .join("");
        return `<${tag}>${items}</${tag}>`;
      }
      return `<p>${renderInlineHtml(block.text)}</p>`;
    })
    .join("\n");
}

export interface PdfExportOptions {
  title: string;
  subtitle?: string;
  metadata?: ReadonlyArray<{ label: string; value: string }>;
  bodyHtml: string;
  sources?: ReadonlyArray<{ label: string; detail?: string }>;
}

export function exportAcademicPdf(options: PdfExportOptions): boolean {
  const headStyles = Array.from(
    document.head.querySelectorAll('link[rel="stylesheet"], style'),
  )
    .map((node) => node.outerHTML)
    .join("\n");

  const metaHtml =
    options.metadata && options.metadata.length > 0
      ? `<div class="meta-grid">${options.metadata
          .map(
            (m) =>
              `<div class="meta-item"><span class="meta-label">${escapeHtml(
                m.label,
              )}:</span> <strong>${escapeHtml(m.value)}</strong></div>`,
          )
          .join("")}</div>`
      : "";

  const sourcesHtml =
    options.sources && options.sources.length > 0
      ? `<section class="sources-section"><h3>Source References</h3><ul>${options.sources
          .map(
            (s) =>
              `<li><strong>${escapeHtml(s.label)}</strong>${
                s.detail ? ` — ${escapeHtml(s.detail)}` : ""
              }</li>`,
          )
          .join("")}</ul></section>`
      : "";

  const html = `<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>${escapeHtml(options.title)}</title>
  ${headStyles}
  <style>
    @page { margin: 16mm; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      color: #0f172a;
      background: #ffffff;
      line-height: 1.55;
      margin: 0;
      padding: 1.5rem 2rem;
    }
    .doc-header {
      border-bottom: 2px solid #1e3a8a;
      padding-bottom: 0.75rem;
      margin-bottom: 1.25rem;
    }
    .doc-brand {
      font-size: 0.75rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: #1e3a8a;
      font-weight: 700;
    }
    .doc-title {
      margin: 0.25rem 0 0;
      font-size: 1.45rem;
      color: #0f172a;
    }
    .doc-subtitle {
      margin: 0.25rem 0 0;
      font-size: 0.92rem;
      color: #475569;
    }
    .meta-grid {
      display: flex;
      flex-wrap: wrap;
      gap: 0.6rem 1.5rem;
      margin-top: 0.75rem;
      font-size: 0.86rem;
      color: #334155;
    }
    .meta-label { color: #64748b; }
    .doc-body h1, .doc-body h2, .doc-body h3, .doc-body h4 {
      color: #0f172a;
      margin-top: 1.15rem;
      margin-bottom: 0.4rem;
    }
    .math-block {
      margin: 0.75rem 0;
      overflow-x: auto;
    }
    .academic-table {
      width: 100%;
      border-collapse: collapse;
      margin: 0.75rem 0;
      font-size: 0.88rem;
    }
    .academic-table th, .academic-table td {
      border: 1px solid #cbd5e1;
      padding: 0.45rem 0.65rem;
      text-align: left;
    }
    .academic-table th {
      background: #f1f5f9;
      font-weight: 600;
    }
    .code-block {
      background: #f8fafc;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
      padding: 0.75rem;
      font-size: 0.85rem;
      white-space: pre-wrap;
    }
    .inline-code {
      background: #f1f5f9;
      padding: 0.1rem 0.3rem;
      border-radius: 4px;
      font-size: 0.88em;
    }
    .qa-card {
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 0.85rem 1rem;
      margin-bottom: 0.85rem;
      page-break-inside: avoid;
    }
    .qa-head {
      display: flex;
      justify-content: space-between;
      font-weight: 600;
      margin-bottom: 0.4rem;
    }
    .sources-section {
      margin-top: 1.5rem;
      padding-top: 0.75rem;
      border-top: 1px solid #cbd5e1;
      font-size: 0.86rem;
      color: #334155;
    }
    @media print {
      body { padding: 0; }
    }
  </style>
</head>
<body>
  <header class="doc-header">
    <div class="doc-brand">VIORA-AI Academic Export</div>
    <h1 class="doc-title">${escapeHtml(options.title)}</h1>
    ${options.subtitle ? `<p class="doc-subtitle">${escapeHtml(options.subtitle)}</p>` : ""}
    ${metaHtml}
  </header>
  <main class="doc-body">${options.bodyHtml}</main>
  ${sourcesHtml}
</body>
</html>`;

  const win = window.open("", "_blank", "width=900,height=720");
  if (win) {
    win.document.open();
    win.document.write(html);
    win.document.close();
    win.focus();
    window.setTimeout(() => {
      win.print();
    }, 250);
    return true;
  }

  const iframe = document.createElement("iframe");
  iframe.style.position = "fixed";
  iframe.style.right = "0";
  iframe.style.bottom = "0";
  iframe.style.width = "0";
  iframe.style.height = "0";
  iframe.style.border = "0";
  document.body.appendChild(iframe);
  const doc = iframe.contentWindow?.document;
  if (!doc || !iframe.contentWindow) {
    document.body.removeChild(iframe);
    return false;
  }
  doc.open();
  doc.write(html);
  doc.close();
  window.setTimeout(() => {
    iframe.contentWindow?.focus();
    iframe.contentWindow?.print();
    window.setTimeout(() => {
      if (iframe.parentNode) document.body.removeChild(iframe);
    }, 2000);
  }, 250);
  return true;
}

