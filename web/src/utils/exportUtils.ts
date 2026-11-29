const FORMULA_TRIGGER_RE = /^\s*[=+\-@\t\r]/;

export function escapeHtml(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function safeFilename(name: string, ext: string): string {
  const clean = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const base = clean || "viora-export";
  const cleanExt = ext.replace(/^\.+/, "");
  return `${base}.${cleanExt}`;
}

/**
 * Neutralize spreadsheet formula injection (OWASP CSV Injection) and
 * apply RFC 4180 quoting.
 */
export function sanitizeCsvCell(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  let text = String(value);
  if (FORMULA_TRIGGER_RE.test(text)) {
    text = `'${text}`;
  }
  if (/[",\r\n]/.test(text)) {
    return `"${text.replaceAll('"', '""')}"`;
  }
  return text;
}

export function buildCsvContent(
  headers: ReadonlyArray<string>,
  rows: ReadonlyArray<ReadonlyArray<unknown>>,
): string {
  const lines: string[] = [headers.map((h) => sanitizeCsvCell(h)).join(",")];
  for (const row of rows) {
    lines.push(row.map((cell) => sanitizeCsvCell(cell)).join(","));
  }
  return `\uFEFF${lines.join("\r\n")}`;
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function downloadCsv(
  filename: string,
  headers: ReadonlyArray<string>,
  rows: ReadonlyArray<ReadonlyArray<unknown>>,
): void {
  const csv = buildCsvContent(headers, rows);
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  triggerBlobDownload(blob, filename);
}

function serializeMindMapSvg(svgEl: SVGSVGElement): {
  svgText: string;
  width: number;
  height: number;
} {
  const clone = svgEl.cloneNode(true) as SVGSVGElement;
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  const vb = svgEl.viewBox?.baseVal;
  const width = vb && vb.width > 0 ? vb.width : svgEl.clientWidth || 1000;
  const height = vb && vb.height > 0 ? vb.height : svgEl.clientHeight || 700;
  clone.setAttribute("width", String(width));
  clone.setAttribute("height", String(height));
  clone.style.background = "#ffffff";
  const serializer = new XMLSerializer();
  return {
    svgText: `<?xml version="1.0" encoding="UTF-8"?>\n${serializer.serializeToString(clone)}`,
    width,
    height,
  };
}

export function exportSvgElement(svgEl: SVGSVGElement, filename: string): void {
  const { svgText } = serializeMindMapSvg(svgEl);
  const blob = new Blob([svgText], { type: "image/svg+xml;charset=utf-8" });
  triggerBlobDownload(blob, filename);
}

export async function exportSvgElementAsPng(
  svgEl: SVGSVGElement,
  filename: string,
): Promise<void> {
  const { svgText, width, height } = serializeMindMapSvg(svgEl);
  const svgBlob = new Blob([svgText], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(svgBlob);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error("Failed to render SVG to PNG"));
      image.src = url;
    });
    const scale = 2;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas 2D context unavailable");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.scale(scale, scale);
    ctx.drawImage(img, 0, 0, width, height);
    const pngBlob = await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error("PNG encoding failed"));
      }, "image/png");
    });
    triggerBlobDownload(pngBlob, filename);
  } finally {
    URL.revokeObjectURL(url);
  }
}
