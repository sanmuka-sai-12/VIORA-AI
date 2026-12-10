import type {
  FlashcardItem,
  FlashcardStatus,
  PersonalLearningSourceRef,
} from "../../api/client";

export interface DeckProgressStats {
  total: number;
  known: number;
  unknown: number;
  unseen: number;
  unmastered: number;
  masteryPct: number;
  reviewPct: number;
}

export function computeDeckStats(
  cards: readonly FlashcardItem[],
): DeckProgressStats {
  let known = 0;
  let unknown = 0;
  let unseen = 0;
  for (const card of cards) {
    if (card.status === "known") {
      known += 1;
    } else if (card.status === "unknown") {
      unknown += 1;
    } else {
      unseen += 1;
    }
  }
  const total = cards.length;
  return {
    total,
    known,
    unknown,
    unseen,
    unmastered: total - known,
    masteryPct: total > 0 ? Math.round((known / total) * 100) : 0,
    reviewPct: total > 0 ? Math.round((unknown / total) * 100) : 0,
  };
}

export interface GroupedSourceReference {
  key: string;
  attachmentId: string;
  title: string;
  pageLabel: string;
  excerpts: string[];
  occurrenceCount: number;
}

export function formatCitationPageRange(src: Pick<PersonalLearningSourceRef, "page_start" | "page_end">): string {
  return src.page_start === src.page_end
    ? `p. ${src.page_start}`
    : `pp. ${src.page_start}-${src.page_end}`;
}

export function groupUniqueSources(
  sources: readonly PersonalLearningSourceRef[] | undefined,
): GroupedSourceReference[] {
  if (!sources || sources.length === 0) return [];
  const groups = new Map<string, GroupedSourceReference>();
  for (const src of sources) {
    const pageLabel = formatCitationPageRange(src);
    const key = `${src.attachment_id}:${src.page_start}-${src.page_end}`;
    const existing = groups.get(key);
    const trimmedExcerpt = src.excerpt?.trim();
    if (existing) {
      existing.occurrenceCount += 1;
      if (trimmedExcerpt && !existing.excerpts.includes(trimmedExcerpt)) {
        existing.excerpts.push(trimmedExcerpt);
      }
    } else {
      groups.set(key, {
        key,
        attachmentId: src.attachment_id,
        title: src.title,
        pageLabel,
        excerpts: trimmedExcerpt ? [trimmedExcerpt] : [],
        occurrenceCount: 1,
      });
    }
  }
  return Array.from(groups.values());
}

export function filterDeckCards(
  cards: readonly FlashcardItem[],
  unmasteredOnly: boolean,
): FlashcardItem[] {
  if (!unmasteredOnly) return [...cards];
  const filtered = cards.filter((c) => c.status !== "known");
  return filtered.length > 0 ? filtered : [];
}

export function shouldIgnoreCardShortcut(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as {
    tagName?: string;
    isContentEditable?: boolean;
  };
  if (el.isContentEditable) return true;
  const tag = (el.tagName ?? "").toUpperCase();
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    tag === "OPTION"
  );
}

export function computeCardTransitionAfterMark(
  currentIndex: number,
  visibleCount: number,
  _nextStatus: FlashcardStatus,
): { nextIndex: number; completed: boolean } {
  if (visibleCount <= 0) {
    return { nextIndex: 0, completed: true };
  }
  if (currentIndex + 1 < visibleCount) {
    return { nextIndex: currentIndex + 1, completed: false };
  }
  return { nextIndex: currentIndex, completed: true };
}
