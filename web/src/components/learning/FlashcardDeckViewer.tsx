import { useEffect, useMemo, useRef, useState } from "react";
import type {
  FlashcardDeck,
  FlashcardStatus,
  PersonalLearningSourceRef,
} from "../../api/client";
import { RichAcademicContent } from "../common/RichAcademicContent";
import { StatusBadge } from "../common/UiPrimitives";
import {
  computeCardTransitionAfterMark,
  computeDeckStats,
  filterDeckCards,
  groupUniqueSources,
  shouldIgnoreCardShortcut,
  type GroupedSourceReference,
} from "./flashcardHelpers";
import {
  AwardIcon,
  BookOpenIcon,
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  FlipIcon,
  LibraryIcon,
  RotateCcwIcon,
} from "./LearningIcons";

export interface FlashcardDeckViewerProps {
  resourceId?: string;
  deck: FlashcardDeck;
  sources?: readonly PersonalLearningSourceRef[];
  busy?: boolean;
  onUpdateStatuses: (statuses: Record<string, FlashcardStatus>) => Promise<void>;
  onBackToSession?: () => void;
  onOpenLibrary?: () => void;
}

export function FlashcardDeckViewer({
  resourceId,
  deck,
  sources,
  busy = false,
  onUpdateStatuses,
  onBackToSession,
  onOpenLibrary,
}: FlashcardDeckViewerProps) {
  const [filterReviewOnly, setFilterReviewOnly] = useState(false);
  const [index, setIndex] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [showHint, setShowHint] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [studiedCardIds, setStudiedCardIds] = useState<string[]>([]);
  const [expandedSourceKey, setExpandedSourceKey] = useState<string | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);

  const stats = useMemo(() => computeDeckStats(deck.cards), [deck.cards]);
  const groupedSources = useMemo(() => groupUniqueSources(sources), [sources]);

  const visibleCards = useMemo(() => {
    const filtered = filterDeckCards(deck.cards, filterReviewOnly);
    if (filterReviewOnly && filtered.length === 0) {
      return [];
    }
    return filtered;
  }, [deck.cards, filterReviewOnly]);

  const safeIndex = Math.min(index, Math.max(0, visibleCards.length - 1));
  const currentCard = visibleCards[safeIndex];

  const deckKey = resourceId ?? `${deck.title}:${deck.cards[0]?.card_id ?? ""}:${deck.cards.length}`;

  useEffect(() => {
    setIndex(0);
    setFlipped(false);
    setShowHint(false);
    setCompleted(false);
    setStudiedCardIds([]);
  }, [deckKey]);

  const goTo = (nextIdx: number) => {
    setCompleted(false);
    setFlipped(false);
    setShowHint(false);
    setIndex(Math.max(0, Math.min(nextIdx, Math.max(0, visibleCards.length - 1))));
  };

  const handleFlip = () => {
    if (!currentCard || completed) return;
    setFlipped((prev) => !prev);
  };

  const handleMark = async (status: FlashcardStatus) => {
    if (!currentCard || busy) return;
    const cardId = currentCard.card_id;
    const wasFilterMode = filterReviewOnly;
    const prevLength = visibleCards.length;

    setStudiedCardIds((prev) =>
      prev.includes(cardId) ? prev : [...prev, cardId],
    );

    await onUpdateStatuses({ [cardId]: status });

    if (wasFilterMode && status === "known") {
      // Filtered unmastered deck shrinks by 1 when marked known.
      const remainingCount = Math.max(0, prevLength - 1);
      if (remainingCount === 0 || safeIndex >= remainingCount) {
        if (remainingCount === 0) {
          setFilterReviewOnly(false);
        }
        setFlipped(false);
        setShowHint(false);
        setCompleted(true);
        return;
      }
      setFlipped(false);
      setShowHint(false);
      return;
    }

    const transition = computeCardTransitionAfterMark(
      safeIndex,
      prevLength,
      status,
    );
    setFlipped(false);
    setShowHint(false);
    if (transition.completed) {
      setCompleted(true);
    } else {
      setIndex(transition.nextIndex);
    }
  };

  const handleResetAll = async () => {
    const resetMap: Record<string, FlashcardStatus> = {};
    for (const card of deck.cards) {
      resetMap[card.card_id] = "unseen";
    }
    setFilterReviewOnly(false);
    setCompleted(false);
    setStudiedCardIds([]);
    setIndex(0);
    setFlipped(false);
    setShowHint(false);
    await onUpdateStatuses(resetMap);
  };

  const handleReviewUnmastered = () => {
    setFilterReviewOnly(true);
    setCompleted(false);
    setIndex(0);
    setFlipped(false);
    setShowHint(false);
  };

  const handleRestartDeck = () => {
    setFilterReviewOnly(false);
    setCompleted(false);
    setIndex(0);
    setFlipped(false);
    setShowHint(false);
  };

  const handleStageKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (shouldIgnoreCardShortcut(e.target)) {
      return;
    }
    if (e.key === " " || e.key === "Enter") {
      // Avoid hijacking Enter/Space if focus is on an inner button like Show Hint.
      if ((e.target as HTMLElement | null)?.tagName === "BUTTON") {
        return;
      }
      e.preventDefault();
      handleFlip();
    } else if (e.key === "ArrowLeft" && safeIndex > 0) {
      e.preventDefault();
      goTo(safeIndex - 1);
    } else if (e.key === "ArrowRight" && safeIndex < visibleCards.length - 1) {
      e.preventDefault();
      goTo(safeIndex + 1);
    }
  };

  const renderGroupedSourcePills = (refs: readonly GroupedSourceReference[]) => {
    if (refs.length === 0) return null;
    const expanded = expandedSourceKey
      ? refs.find((r) => r.key === expandedSourceKey)
      : null;

    return (
      <div
        className="viora-fc-sources"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.stopPropagation()}
      >
        <div className="viora-fc-sources-row">
          <span className="viora-fc-sources-label">Sources</span>
          {refs.map((ref) => {
            const active = expandedSourceKey === ref.key;
            return (
              <button
                key={ref.key}
                type="button"
                className={`viora-source-pill is-interactive${active ? " is-active" : ""}`}
                title={ref.excerpts[0] ?? `${ref.title} (${ref.pageLabel})`}
                onClick={() =>
                  setExpandedSourceKey((prev) =>
                    prev === ref.key ? null : ref.key,
                  )
                }
              >
                <BookOpenIcon width={12} height={12} />
                <span>
                  {ref.title} · {ref.pageLabel}
                </span>
                {ref.occurrenceCount > 1 && (
                  <span className="viora-source-count">×{ref.occurrenceCount}</span>
                )}
              </button>
            );
          })}
        </div>
        {expanded && expanded.excerpts.length > 0 && (
          <div className="viora-fc-source-excerpt">
            <div className="viora-fc-source-excerpt-head">
              <strong>
                {expanded.title} ({expanded.pageLabel})
              </strong>
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() => setExpandedSourceKey(null)}
              >
                Hide excerpt
              </button>
            </div>
            {expanded.excerpts.map((ex, i) => (
              <p key={i} className="viora-fc-source-excerpt-body">
                {ex}
              </p>
            ))}
          </div>
        )}
      </div>
    );
  };

  if (deck.cards.length === 0) {
    return null;
  }

  return (
    <div className="viora-fc-focus-shell" onKeyDown={handleStageKeyDown}>
      {/* Study progress header */}
      <div className="viora-fc-header">
        <div className="viora-fc-stats-row">
          <div className="viora-fc-counter">
            {completed
              ? `Completed (${deck.cards.length} cards)`
              : `Card ${safeIndex + 1} of ${visibleCards.length}`}
          </div>
          <div className="viora-row" style={{ gap: "0.4rem" }}>
            <StatusBadge tone="success">{stats.known} Mastered</StatusBadge>
            <StatusBadge tone="warning">{stats.unknown} Review</StatusBadge>
            <StatusBadge tone="neutral">{stats.unseen} Unseen</StatusBadge>
            <span className="viora-fc-mastery-pct">{stats.masteryPct}% mastery</span>
          </div>
        </div>

        <div className="viora-fc-actions-row">
          <button
            type="button"
            className={`viora-btn viora-btn-sm ${filterReviewOnly ? "viora-btn-primary" : ""}`}
            disabled={busy || stats.unmastered === 0}
            onClick={() => {
              if (filterReviewOnly) {
                handleRestartDeck();
              } else {
                handleReviewUnmastered();
              }
            }}
          >
            {filterReviewOnly
              ? `All Cards (${deck.cards.length})`
              : `Review Unmastered (${stats.unmastered})`}
          </button>
          <button
            type="button"
            className="viora-btn viora-btn-sm"
            disabled={busy || (stats.known === 0 && stats.unknown === 0)}
            onClick={() => void handleResetAll()}
          >
            <RotateCcwIcon width={13} height={13} />
            Reset Progress
          </button>
        </div>
      </div>

      {/* Multi-segment animated mastery progress bar */}
      <div
        className="viora-progress-track viora-fc-progress"
        role="progressbar"
        aria-label="Deck mastery progress"
        aria-valuenow={stats.masteryPct}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className="viora-progress-fill is-mastered"
          style={{ width: `${stats.masteryPct}%` }}
        />
        <div
          className="viora-progress-fill is-review"
          style={{ width: `${stats.reviewPct}%` }}
        />
      </div>

      {/* Completion View or 3D Card Stage */}
      {completed || !currentCard ? (
        <section className="viora-fc-complete-card" aria-label="Study session complete">
          <div className="viora-fc-complete-badge" aria-hidden="true">
            <AwardIcon width={28} height={28} />
          </div>
          <h3 className="viora-fc-complete-title">
            {stats.masteryPct === 100 ? "Deck Mastered" : "Study Pass Complete"}
          </h3>
          <p className="viora-fc-complete-sub">
            {stats.masteryPct === 100
              ? "Every card in this deck is marked known. Great focus."
              : "Review your session breakdown and continue with the cards you still want to reinforce."}
          </p>

          <div className="viora-fc-complete-metrics">
            <div className="viora-fc-metric">
              <span className="viora-fc-metric-label">Cards Studied</span>
              <strong className="viora-fc-metric-value">
                {Math.max(studiedCardIds.length, stats.known + stats.unknown)}
              </strong>
            </div>
            <div className="viora-fc-metric">
              <span className="viora-fc-metric-label">Mastered</span>
              <strong className="viora-fc-metric-value is-success">{stats.known}</strong>
            </div>
            <div className="viora-fc-metric">
              <span className="viora-fc-metric-label">Needs Review</span>
              <strong className="viora-fc-metric-value is-warning">{stats.unknown}</strong>
            </div>
            <div className="viora-fc-metric">
              <span className="viora-fc-metric-label">Mastery</span>
              <strong className="viora-fc-metric-value is-brand">{stats.masteryPct}%</strong>
            </div>
          </div>

          <div className="viora-fc-complete-actions">
            {stats.unmastered > 0 && (
              <button
                type="button"
                className="viora-btn viora-btn-primary"
                disabled={busy}
                onClick={handleReviewUnmastered}
              >
                Review Unmastered ({stats.unmastered})
              </button>
            )}
            <button
              type="button"
              className="viora-btn"
              disabled={busy}
              onClick={handleRestartDeck}
            >
              <RotateCcwIcon width={14} height={14} />
              Restart Deck
            </button>
            {onBackToSession && (
              <button type="button" className="viora-btn" onClick={onBackToSession}>
                Return to Learning Session
              </button>
            )}
            {onOpenLibrary && (
              <button type="button" className="viora-btn" onClick={onOpenLibrary}>
                <LibraryIcon width={14} height={14} />
                My Library
              </button>
            )}
          </div>
        </section>
      ) : (
        <>
          {/* Centered 3D Flip Card Stage */}
          <div className="viora-fc-scene">
            <div
              ref={stageRef}
              className={`viora-fc-card-3d${flipped ? " is-flipped" : ""}`}
              role="button"
              tabIndex={0}
              aria-pressed={flipped}
              aria-label={`Flashcard ${safeIndex + 1} of ${visibleCards.length}. Press Space or click to ${flipped ? "show question" : "reveal answer"}.`}
              onClick={handleFlip}
            >
              {/* FRONT FACE — QUESTION */}
              <div className="viora-fc-face viora-fc-face-front" aria-hidden={flipped}>
                <div className="viora-fc-face-top">
                  <span className="viora-fc-side-tag">Question</span>
                  <StatusBadge
                    tone={
                      currentCard.status === "known"
                        ? "success"
                        : currentCard.status === "unknown"
                          ? "warning"
                          : "neutral"
                    }
                  >
                    {currentCard.status === "known"
                      ? "Mastered"
                      : currentCard.status === "unknown"
                        ? "Review again"
                        : "Unseen"}
                  </StatusBadge>
                </div>

                <div className="viora-fc-face-content">
                  <div className="viora-fc-question-text">
                    <RichAcademicContent content={currentCard.front} />
                  </div>

                  {currentCard.hint && (
                    <div
                      className="viora-fc-hint-area"
                      onClick={(e) => e.stopPropagation()}
                      onKeyDown={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm"
                        onClick={() => setShowHint((prev) => !prev)}
                      >
                        {showHint ? "Hide Hint" : "Show Hint"}
                      </button>
                      {showHint && (
                        <div className="viora-fc-hint-box">
                          <RichAcademicContent content={currentCard.hint} />
                        </div>
                      )}
                    </div>
                  )}
                </div>

                <div className="viora-fc-face-bottom">
                  <span className="viora-fc-kbd-hint">
                    <FlipIcon width={13} height={13} />
                    Click card or press <kbd className="viora-kbd">Space</kbd> to reveal answer
                  </span>
                </div>
              </div>

              {/* BACK FACE — ANSWER */}
              <div className="viora-fc-face viora-fc-face-back" aria-hidden={!flipped}>
                <div className="viora-fc-face-top">
                  <span className="viora-fc-side-tag is-answer">Answer</span>
                  <StatusBadge
                    tone={
                      currentCard.status === "known"
                        ? "success"
                        : currentCard.status === "unknown"
                          ? "warning"
                          : "neutral"
                    }
                  >
                    {currentCard.status === "known"
                      ? "Mastered"
                      : currentCard.status === "unknown"
                        ? "Review again"
                        : "Unseen"}
                  </StatusBadge>
                </div>

                <div className="viora-fc-face-content is-answer-scroll">
                  <div className="viora-fc-answer-text">
                    <RichAcademicContent content={currentCard.back} />
                  </div>
                </div>

                <div className="viora-fc-face-bottom is-answer-bottom">
                  {renderGroupedSourcePills(groupedSources)}
                  <span className="viora-fc-kbd-hint">
                    <FlipIcon width={13} height={13} />
                    Click card or press <kbd className="viora-kbd">Space</kbd> to return to question
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* Dedicated Study Controls */}
          <div className="viora-fc-controls">
            <div className="viora-row" style={{ gap: "0.45rem" }}>
              <button
                type="button"
                className="viora-btn"
                disabled={safeIndex === 0}
                onClick={() => goTo(safeIndex - 1)}
              >
                <ChevronLeftIcon />
                Previous
              </button>
              <button
                type="button"
                className="viora-btn"
                disabled={safeIndex >= visibleCards.length - 1}
                onClick={() => goTo(safeIndex + 1)}
              >
                Next
                <ChevronRightIcon />
              </button>
            </div>

            <div className="viora-row" style={{ gap: "0.5rem" }}>
              <button
                type="button"
                className="viora-btn viora-btn-review"
                disabled={busy}
                onClick={() => void handleMark("unknown")}
              >
                <RotateCcwIcon width={15} height={15} />
                Review again
              </button>
              <button
                type="button"
                className="viora-btn viora-btn-mastered"
                disabled={busy}
                onClick={() => void handleMark("known")}
              >
                <CheckIcon width={15} height={15} />
                I know this
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
