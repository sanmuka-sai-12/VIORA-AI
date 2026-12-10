import test from "node:test";
import assert from "node:assert/strict";
import {
  formatMathFallbackText,
  renderKatexSafely,
} from "./latexRenderer.ts";
import {
  parseAcademicBlocks,
  parseInlineSegments,
} from "./richContentParser.ts";

test("parseAcademicBlocks extracts headings (including h4-h6 and malformed), math blocks, code fences, dividers, and lists cleanly", () => {
  const sample = [
    "# Chain Rule",
    "#### Subheading Level 4",
    "##Compact Heading##",
    "###",
    "Section Title",
    "---",
    "",
    "When differentiating $f(g(x))$, multiply outer and inner derivatives:",
    "",
    "$$",
    "\\frac{d}{dx} f(g(x)) = f'(g(x)) \\cdot g'(x)",
    "$$",
    "",
    "```python",
    "def f(x):",
    "    return (3*x + 1)**2",
    "```",
    "",
    "---",
    "",
    "- Step 1: Differentiate outer function",
    "- Step 2: Multiply by inner derivative",
  ].join("\n");

  const blocks = parseAcademicBlocks(sample);
  assert.deepEqual(
    blocks.map((b) => b.kind),
    [
      "heading",
      "heading",
      "heading",
      "heading",
      "paragraph",
      "math_block",
      "code",
      "divider",
      "ul",
    ],
  );
  if (blocks[1].kind === "heading") {
    assert.equal(blocks[1].level, 3);
    assert.equal(blocks[1].text, "Subheading Level 4");
  }
  if (blocks[2].kind === "heading") {
    assert.equal(blocks[2].text, "Compact Heading");
  }
  if (blocks[3].kind === "heading") {
    assert.equal(blocks[3].level, 2);
    assert.equal(blocks[3].text, "Section Title");
  }
  if (blocks[5].kind === "math_block") {
    assert.ok(blocks[5].latex.includes("f'(g(x))"));
  }
  if (blocks[6].kind === "code") {
    assert.equal(blocks[6].language, "python");
    assert.ok(blocks[6].code.includes("def f(x):"));
  }
});

test("parseInlineSegments extracts inline $...$, inline $$...$$, inline code, and bold text cleanly", () => {
  const segments = parseInlineSegments(
    "Binary search runs in $O(\\log n)$ or $$T(n) = T(n/2) + O(1)$$ using `mid = (lo + hi) // 2` for **sorted** arrays.",
  );
  assert.equal(
    segments.some((s) => s.kind === "math_inline" && s.latex === "O(\\log n)"),
    true,
  );
  assert.equal(
    segments.some(
      (s) => s.kind === "math_inline" && s.latex === "T(n) = T(n/2) + O(1)",
    ),
    true,
  );
  assert.equal(
    segments.some((s) => s.kind === "code" && s.text === "mid = (lo + hi) // 2"),
    true,
  );
  assert.equal(
    segments.some((s) => s.kind === "bold" && s.text === "sorted"),
    true,
  );
});

test("parseAcademicBlocks handles bracketed LaTeX and environment blocks without misparsing plain citations", () => {
  const blocks = parseAcademicBlocks(
    [
      "[ x = \\frac{-b \\pm \\sqrt{b^2 - 4ac}}{2a} ]",
      "",
      "\\begin{aligned}",
      "a &= b + c \\\\",
      "d &= 2a",
      "\\end{aligned}",
      "",
      "[Source: notes.pdf, p. 2]",
    ].join("\n"),
  );
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["math_block", "math_block", "paragraph"],
  );
  if (blocks[0].kind === "math_block") {
    assert.ok(blocks[0].latex.includes("\\frac{-b"));
  }
  if (blocks[1].kind === "math_block") {
    assert.ok(blocks[1].latex.includes("\\begin{aligned}"));
  }
});

test("parseInlineSegments supports spaced inline math while leaving currency prose intact", () => {
  const mathSegs = parseInlineSegments("Compute $ x = \\frac{1}{2} $ and $ y + 1 $.");
  assert.equal(
    mathSegs.some((s) => s.kind === "math_inline" && s.latex === "x = \\frac{1}{2}"),
    true,
  );
  assert.equal(
    mathSegs.some((s) => s.kind === "math_inline" && s.latex === "y + 1"),
    true,
  );

  const currencySegs = parseInlineSegments("The notebook costs $5 and the pen costs $10.");
  assert.equal(
    currencySegs.every((s) => s.kind !== "math_inline"),
    true,
  );
});

test("renders aligned, text, frac, sum, matrices, integrals, and Greek symbols cleanly with KaTeX", () => {
  const expressions = [
    String.raw`\begin{aligned} L(\theta) &= -\frac{1}{N} \sum_{i=1}^{N} y_i \log(\hat{y}_i) \\ \nabla_{\theta} J(\theta) &\rightarrow \mathbf{0} \end{aligned}`,
    String.raw`\begin{pmatrix} \alpha & \beta \\ \gamma & \sigma^2 \end{pmatrix} \cdot \int_{0}^{\infty} e^{-\lambda x} \, dx`,
    String.raw`\text{95% confidence: } \hat{\mu} = \frac{1}{n} \sum_{i=1}^{n} x_i`,
  ];
  for (const tex of expressions) {
    const res = renderKatexSafely(tex, true);
    assert.equal(res.ok, true, `Expected KaTeX success for: ${tex}`);
    if (res.ok) {
      assert.match(res.html, /katex/);
      assert.equal(res.html.includes("katex-error"), false);
    }
  }
});

test("repairs truncated aligned math block without losing content and handles genuine code/malformed math safely", () => {
  const truncatedCnn = [
    "$$",
    String.raw`\begin{aligned}`,
    String.raw`& \text{Input: } x \\`,
    String.raw`& \text{Convolutional Layer 1: } x \rightarrow \text{ReLU}(\text{conv}_1(x)) \\`,
    String.raw`& \text{Fully Connected Layer 1: } \text{flatten}`,
  ].join("\n");

  const blocks = parseAcademicBlocks(truncatedCnn);
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].kind, "math_block");
  if (blocks[0].kind === "math_block") {
    const rendered = renderKatexSafely(blocks[0].latex, true);
    assert.equal(rendered.ok, true);
    if (rendered.ok) {
      assert.match(rendered.html, /katex/);
    }
  }

  // Malformed brace/command does not crash and preserves original meaning in fallback
  const bad = renderKatexSafely(String.raw`\nonexistentmacro{\frac{a}{b}}`, false);
  assert.equal(bad.ok, false);
  if (!bad.ok) {
    assert.ok(bad.fallback.includes("(a)/(b)"));
  }
  assert.ok(formatMathFallbackText(String.raw`\sum_{i=1}^n x_i \rightarrow y`).includes("Σ"));
});

test("parses fenced latex math blocks, multiline [ ... ] blocks, trailing-text $$, and markdown tables while preserving code blocks", () => {
  const md = [
    "```latex",
    String.raw`\frac{\partial L}{\partial w} = \sum_{i=1}^n x_i`,
    "```",
    "",
    "```python",
    String.raw`print("path\\n", "$HOME")`,
    "```",
    "",
    "$$x = \\frac{1}{2}$$ where $x > 0$.",
    "",
    "| Metric | Formula |",
    "| :--- | :--- |",
    "| MSE | $\\frac{1}{n}\\sum (y - \\hat{y})^2$ |",
  ].join("\n");

  const blocks = parseAcademicBlocks(md);
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["math_block", "code", "math_block", "paragraph", "table"],
  );
  if (blocks[1].kind === "code") {
    assert.equal(blocks[1].language, "python");
    assert.ok(blocks[1].code.includes('"$HOME"'));
  }
  if (blocks[3].kind === "paragraph") {
    assert.ok(blocks[3].text.includes("where $x > 0$."));
  }
  if (blocks[4].kind === "table") {
    assert.deepEqual(blocks[4].headers, ["Metric", "Formula"]);
    assert.equal(blocks[4].rows.length, 1);
  }

  // Double-wrapped delimiters (e.g., MindMap key_formula already containing $...$)
  const wrapped = renderKatexSafely(String.raw`$W_{\text{eff}} = \min(cwnd, rwnd)$`, true);
  assert.equal(wrapped.ok, true);
  if (wrapped.ok) {
    assert.ok(wrapped.html.includes("katex"));
  }
});
