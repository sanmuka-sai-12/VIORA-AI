import assert from "node:assert/strict";
import test from "node:test";
import {
  buildCsvContent,
  escapeHtml,
  safeFilename,
  sanitizeCsvCell,
} from "./exportUtils.ts";

test("sanitizeCsvCell neutralizes spreadsheet formula injection prefixes", () => {
  assert.equal(sanitizeCsvCell("=CMD('calc')"), "'=CMD('calc')");
  assert.equal(sanitizeCsvCell("+1+2"), "'+1+2");
  assert.equal(sanitizeCsvCell("-10*2"), "'-10*2");
  assert.equal(sanitizeCsvCell("@SUM(A1:A5)"), "'@SUM(A1:A5)");
  assert.equal(sanitizeCsvCell("\t=1+1"), "'\t=1+1");
  assert.equal(
    sanitizeCsvCell('  =HYPERLINK("http://evil")'),
    '"\'  =HYPERLINK(""http://evil"")"',
  );
});

test("buildCsvContent quotes commas, quotes, newlines and includes UTF-8 BOM", () => {
  const csv = buildCsvContent(
    ["Rank", "Student Name", "Remarks"],
    [
      [1, "Aarav, Sharma", 'Said "Hello"\nLine 2'],
      [2, "=malicious", 85.5],
    ],
  );
  assert.ok(csv.startsWith("\uFEFF"));
  const lines = csv.slice(1).split("\r\n");
  assert.equal(lines[0], "Rank,Student Name,Remarks");
  assert.equal(lines[1], '1,"Aarav, Sharma","Said ""Hello""\nLine 2"');
  assert.equal(lines[2], "2,'=malicious,85.5");
});

test("escapeHtml escapes dangerous HTML characters", () => {
  assert.equal(
    escapeHtml('<script>alert("x")</script> & \'y\''),
    "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#39;y&#39;",
  );
});

test("safeFilename normalizes filenames cleanly", () => {
  assert.equal(safeFilename("Midterm Quiz #1 (CSE-A)", "pdf"), "midterm-quiz-1-cse-a.pdf");
  assert.equal(safeFilename("   ", ".csv"), "viora-export.csv");
});
