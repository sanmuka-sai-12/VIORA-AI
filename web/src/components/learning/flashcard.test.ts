import test from "node:test";
import assert from "node:assert/strict";
import type { FlashcardItem, PersonalLearningSourceRef } from "../../api/client.ts";
import {
  computeCardTransitionAfterMark,
  computeDeckStats,
  filterDeckCards,
  groupUniqueSources,
  shouldIgnoreCardShortcut,
} from "./flashcardHelpers.ts";

function makeCard(
  id: string,
  status: FlashcardItem["status"],
): FlashcardItem {
  return {
    card_id: id,
    front: `Question ${id}`,
    back: `Answer ${id}`,
    hint: null,
    status,
  };
}

test("computeDeckStats distinguishes known, needs-review, and unseen cards accurately", () => {
  const stats = computeDeckStats([
    makeCard("1", "known"),
    makeCard("2", "known"),
    makeCard("3", "unknown"),
    makeCard("4", "unseen"),
  ]);
  assert.equal(stats.total, 4);
  assert.equal(stats.known, 2);
  assert.equal(stats.unknown, 1);
  assert.equal(stats.unseen, 1);
  assert.equal(stats.unmastered, 2);
  assert.equal(stats.masteryPct, 50);
  assert.equal(stats.reviewPct, 25);
});

test("groupUniqueSources deduplicates identical document+page citations while preserving excerpts", () => {
  const citations: PersonalLearningSourceRef[] = [
    {
      attachment_id: "att-1",
      title: "Unit 1 Notes.pdf",
      kind: "pdf",
      page_start: 4,
      page_end: 4,
      excerpt: "Stack follows LIFO order.",
    },
    {
      attachment_id: "att-1",
      title: "Unit 1 Notes.pdf",
      kind: "pdf",
      page_start: 4,
      page_end: 4,
      excerpt: "Push and pop operate in O(1).",
    },
    {
      attachment_id: "att-1",
      title: "Unit 1 Notes.pdf",
      kind: "pdf",
      page_start: 7,
      page_end: 8,
      excerpt: "Queue follows FIFO.",
    },
  ];
  const grouped = groupUniqueSources(citations);
  assert.equal(grouped.length, 2);
  assert.equal(grouped[0].pageLabel, "p. 4");
  assert.equal(grouped[0].occurrenceCount, 2);
  assert.deepEqual(grouped[0].excerpts, [
    "Stack follows LIFO order.",
    "Push and pop operate in O(1).",
  ]);
  assert.equal(grouped[1].pageLabel, "pp. 7-8");
});

test("filterDeckCards and computeCardTransitionAfterMark handle unmastered review and completion", () => {
  const cards = [
    makeCard("1", "known"),
    makeCard("2", "unknown"),
    makeCard("3", "unseen"),
  ];
  const filtered = filterDeckCards(cards, true);
  assert.deepEqual(
    filtered.map((c) => c.card_id),
    ["2", "3"],
  );
  assert.deepEqual(computeCardTransitionAfterMark(0, 2, "unknown"), {
    nextIndex: 1,
    completed: false,
  });
  assert.deepEqual(computeCardTransitionAfterMark(1, 2, "known"), {
    nextIndex: 1,
    completed: true,
  });
});

test("shouldIgnoreCardShortcut protects input controls and editable regions", () => {
  assert.equal(shouldIgnoreCardShortcut({ tagName: "INPUT" } as unknown as EventTarget), true);
  assert.equal(shouldIgnoreCardShortcut({ tagName: "TEXTAREA" } as unknown as EventTarget), true);
  assert.equal(shouldIgnoreCardShortcut({ tagName: "SELECT" } as unknown as EventTarget), true);
  assert.equal(
    shouldIgnoreCardShortcut({ tagName: "DIV", isContentEditable: true } as unknown as EventTarget),
    true,
  );
  assert.equal(shouldIgnoreCardShortcut({ tagName: "DIV" } as unknown as EventTarget), false);
});
