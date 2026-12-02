import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SRC_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

function readSrc(relPath: string): string {
  return fs.readFileSync(path.join(SRC_ROOT, relPath), "utf8");
}

test("AppShell suppresses duplicate Sign in button on login route", () => {
  const appShell = readSrc("components/layout/AppShell.tsx");
  assert.match(appShell, /currentRoute\s*!==\s*"login"/);
  assert.match(appShell, /defaultRouteForRoles\(\s*selectedInstitution\?\.roles\s*\?\?\s*\[\],\s*selectedInstitution\s*!==\s*null,\s*responsibilities,?\s*\)/);
});

test("DataTable and CSS support accessible mobile directory actions and un-cramped onboarding forms", () => {
  const primitives = readSrc("components/common/UiPrimitives.tsx");
  assert.match(primitives, /data-label=\{/);

  const css = readSrc("styles/app.css");
  assert.match(css, /\.viora-grid-3\s*\{[^}]*minmax\(240px,\s*1fr\)/);
  assert.match(css, /@media\s*\(max-width:\s*640px\)/);
  assert.match(css, /\.viora-table\s+td\[data-label="Actions"\]/);
});

test("Interactive form controls in assessment and learning views have accessible labels", () => {
  const files = [
    "features/classroom/OfficialAttemptRunner.tsx",
    "features/classroom/AssessmentEvaluationPanel.tsx",
    "features/classroom/ClassroomAssessmentsTab.tsx",
    "features/learning/StudentLearningPage.tsx",
  ];
  for (const file of files) {
    const src = readSrc(file);
    assert.match(src, /aria-label=/, `${file} must declare accessible aria-label attributes`);
  }
});
