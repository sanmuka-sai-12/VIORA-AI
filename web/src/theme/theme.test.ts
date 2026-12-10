import test from "node:test";
import assert from "node:assert/strict";
import {
  THEME_STORAGE_KEY,
  normalizeThemePreference,
  readStoredThemePreference,
  resolveTheme,
  writeStoredThemePreference,
} from "./themeState.ts";

test("normalizeThemePreference accepts light, dark, system and falls back to system", () => {
  assert.equal(normalizeThemePreference("light"), "light");
  assert.equal(normalizeThemePreference("dark"), "dark");
  assert.equal(normalizeThemePreference("system"), "system");
  assert.equal(normalizeThemePreference("sepia"), "system");
  assert.equal(normalizeThemePreference(null), "system");
});

test("resolveTheme honors explicit preference or falls back to system media query", () => {
  assert.equal(resolveTheme("light", true), "light");
  assert.equal(resolveTheme("dark", false), "dark");
  assert.equal(resolveTheme("system", true), "dark");
  assert.equal(resolveTheme("system", false), "light");
});

test("readStoredThemePreference and writeStoredThemePreference persist cleanly", () => {
  const store = new Map<string, string>();
  const mockStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => {
      store.set(k, v);
    },
  };
  assert.equal(readStoredThemePreference(mockStorage), "system");
  writeStoredThemePreference("dark", mockStorage);
  assert.equal(store.get(THEME_STORAGE_KEY), "dark");
  assert.equal(readStoredThemePreference(mockStorage), "dark");
  writeStoredThemePreference("light", mockStorage);
  assert.equal(readStoredThemePreference(mockStorage), "light");
});
