import { useCallback, useEffect, useRef, useState } from "react";
import type { components } from "../../api/generated";
import { useAuth } from "../../auth/AuthContext";
import { RichAcademicContent } from "../../components/common/RichAcademicContent";
import {
  ConfirmDialog,
  SectionCard,
  StatusBadge,
} from "../../components/common/UiPrimitives";
import { useActionFeedback } from "../common/useActionFeedback";
import { AttemptAutosave, autosaveDelayMs } from "./attemptAutosave";

type OfficialAttemptDetail = components["schemas"]["OfficialAttemptDetail"];
type StudentQuestionResponse = components["schemas"]["StudentQuestionResponse"];

function formatClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const hrs = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  if (hrs > 0) {
    return `${String(hrs).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(
      secs,
    ).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function hasAnswer(resp: StudentQuestionResponse | undefined): boolean {
  if (!resp) return false;
  return Boolean(
    resp.selected_option_id || (resp.text_response && resp.text_response.trim()),
  );
}

export function OfficialAttemptRunner({
  tenantId,
  initialAttempt,
  onAttemptUpdated,
  onBack,
}: {
  tenantId: string;
  initialAttempt: OfficialAttemptDetail;
  onAttemptUpdated?: (attempt: OfficialAttemptDetail) => void;
  onBack: () => void;
}) {
  const { apiClient } = useAuth();
  const feedback = useActionFeedback();

  const [attempt, setAttempt] = useState<OfficialAttemptDetail>(initialAttempt);
  const [responses, setResponses] = useState<Record<string, StudentQuestionResponse>>(
    () => initialAttempt.responses ?? {},
  );
  const [marked, setMarked] = useState<string[]>(
    () => initialAttempt.marked_for_review ?? [],
  );
  const [currentIdx, setCurrentIdx] = useState(0);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(
    () => initialAttempt.remaining_seconds ?? null,
  );
  const [confirmSubmit, setConfirmSubmit] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const autosaveRef = useRef(new AttemptAutosave({
    responses: initialAttempt.responses ?? {},
    marked_for_review: [...(initialAttempt.marked_for_review ?? [])],
  }));
  const attemptIdRef = useRef(initialAttempt.attempt_id);
  const autosaveTimerRef = useRef<number | null>(null);
  const autoExpiredCheckRef = useRef(false);
  const responsesRef = useRef(responses);
  const markedRef = useRef(marked);
  responsesRef.current = responses;
  markedRef.current = marked;

  const deadlineMsRef = useRef<number | null>(null);
  const clockOffsetMsRef = useRef(0);

  useEffect(() => {
    setAttempt(initialAttempt);
    if (attemptIdRef.current !== initialAttempt.attempt_id) {
      attemptIdRef.current = initialAttempt.attempt_id;
      setResponses(initialAttempt.responses ?? {});
      setMarked(initialAttempt.marked_for_review ?? []);
      autosaveRef.current = new AttemptAutosave({
        responses: initialAttempt.responses ?? {},
        marked_for_review: [...(initialAttempt.marked_for_review ?? [])],
      });
      setSaveState("idle");
    }
    if (initialAttempt.expires_at && initialAttempt.status === "in_progress") {
      const serverNowMs = Date.parse(initialAttempt.server_now);
      const expiresMs = Date.parse(initialAttempt.expires_at);
      clockOffsetMsRef.current = Number.isNaN(serverNowMs)
        ? 0
        : serverNowMs - Date.now();
      deadlineMsRef.current = Number.isNaN(expiresMs)
        ? Date.now() + (initialAttempt.remaining_seconds ?? 0) * 1000
        : expiresMs;
      setRemainingSeconds(initialAttempt.remaining_seconds ?? 0);
    } else {
      deadlineMsRef.current = null;
      setRemainingSeconds(initialAttempt.remaining_seconds ?? null);
    }
  }, [initialAttempt]);

  const { setActionError } = feedback;
  const flushAutosave = useCallback(async (): Promise<boolean> => {
    if (attempt.status !== "in_progress") return !autosaveRef.current.pending;
    setSaveState("saving");
    const run = autosaveRef.current.flush(async (payload) => {
      if (deadlineMsRef.current !== null &&
          Date.now() + clockOffsetMsRef.current >= deadlineMsRef.current) {
        throw new Error("The deadline has passed. Unsaved changes could not be persisted.");
      }
      const res = await apiClient.PATCH(
        "/api/v1/tenants/{tenant_id}/assessment-attempts/{attempt_id}/responses",
        {
          params: { path: { tenant_id: tenantId, attempt_id: attempt.attempt_id } },
          body: payload,
        },
      );
      if (!res.data) throw new Error("Unable to save responses. Please retry before the deadline.");
      setAttempt(res.data);
      onAttemptUpdated?.(res.data);
    });
    try {
      await run;
      setSaveState("saved");
      setActionError(null);
      return true;
    } catch (error: unknown) {
      setSaveState("idle");
      setActionError({
        status: 0,
        code: "answer_save_failed",
        message: error instanceof Error ? error.message : "Unable to save responses. Please retry.",
      });
      return false;
    }
  }, [apiClient, attempt.attempt_id, attempt.status, onAttemptUpdated, setActionError, tenantId]);

  const queueAutosave = () => {
    autosaveRef.current.update({
      responses: responsesRef.current,
      marked_for_review: markedRef.current,
    });
    setSaveState("idle");
    if (autosaveDelayMs(deadlineMsRef.current, Date.now() + clockOffsetMsRef.current) === 0) {
      void flushAutosave();
    }
  };

  // Debounced autosave when responses or marked flags change
  useEffect(() => {
    if (attempt.status !== "in_progress") return;
    if (autosaveTimerRef.current !== null) {
      window.clearTimeout(autosaveTimerRef.current);
    }
    autosaveTimerRef.current = window.setTimeout(() => {
      autosaveTimerRef.current = null;
      if (autosaveRef.current.pending) {
        void flushAutosave();
      }
    }, autosaveDelayMs(deadlineMsRef.current, Date.now() + clockOffsetMsRef.current));
    return () => {
      if (autosaveTimerRef.current !== null) {
        window.clearTimeout(autosaveTimerRef.current);
        autosaveTimerRef.current = null;
      }
    };
  }, [attempt.status, flushAutosave, marked, responses]);

  // Server-authoritative countdown timer + automatic expiry finalization
  useEffect(() => {
    if (attempt.status !== "in_progress" || deadlineMsRef.current === null) {
      return;
    }
    autoExpiredCheckRef.current = false;
    const interval = window.setInterval(() => {
      if (deadlineMsRef.current === null) return;
      const serverNow = Date.now() + clockOffsetMsRef.current;
      const rem = Math.max(0, Math.ceil((deadlineMsRef.current - serverNow) / 1000));
      setRemainingSeconds(rem);
      if (rem === 0 && !autoExpiredCheckRef.current) {
        autoExpiredCheckRef.current = true;
        void (async () => {
          await flushAutosave();
          try {
            const refresh = await apiClient.GET(
              "/api/v1/tenants/{tenant_id}/assessment-attempts/{attempt_id}",
              {
                params: { path: { tenant_id: tenantId, attempt_id: attempt.attempt_id } },
              },
            );
            if (refresh.data) {
              setAttempt(refresh.data);
              onAttemptUpdated?.(refresh.data);
            } else {
              throw new Error("Unable to confirm assessment expiry. Refresh to check its status.");
            }
          } catch {
            setActionError({ status: 0, code: "expiry_refresh_failed", message: "Unable to confirm assessment expiry. Refresh to check its status." });
            autoExpiredCheckRef.current = false;
          }
        })();
      }
    }, 1000);
    return () => window.clearInterval(interval);
  }, [apiClient, attempt.attempt_id, attempt.status, flushAutosave, onAttemptUpdated, setActionError, tenantId]);

  const handleConfirmSubmit = async () => {
    if (autosaveTimerRef.current !== null) {
      window.clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    setSubmitting(true);
    if (!(await flushAutosave())) {
      setSubmitting(false);
      return;
    }
    await feedback.runApiAction({
      setBusy: setSubmitting,
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/assessment-attempts/{attempt_id}/submit",
          {
            params: {
              path: { tenant_id: tenantId, attempt_id: attempt.attempt_id },
            },
            body: {
              responses: responsesRef.current,
              marked_for_review: markedRef.current,
            },
          },
        ),
      fallbackError: "Unable to submit official assessment.",
      onSuccess: (updated) => {
        setConfirmSubmit(false);
        setAttempt(updated);
        onAttemptUpdated?.(updated);
        feedback.setActionSuccess(
          "Your official assessment responses have been submitted.",
        );
      },
    });
  };

  const questions = attempt.questions;
  const activeQ = questions[currentIdx] ?? null;
  const isEditable = attempt.status === "in_progress" && !submitting && (remainingSeconds === null || remainingSeconds > 0);
  const answeredCount = questions.filter((q) => hasAnswer(responses[q.question_id])).length;
  const markedSet = new Set(marked);

  const toggleMark = (qid: string) => {
    if (!isEditable) return;
    const next = markedRef.current.includes(qid)
      ? markedRef.current.filter((id) => id !== qid)
      : [...markedRef.current, qid];
    markedRef.current = next;
    setMarked(next);
    queueAutosave();
  };

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      {feedback.alerts}

      <SectionCard
        title={attempt.title}
        subtitle={`${attempt.kind === "quiz" ? "Official Quiz" : "Official Examination"} · Version ${attempt.version_number} · ${attempt.total_marks} marks`}
        actions={
          <div className="viora-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
            <StatusBadge
              tone={
                attempt.status === "submitted"
                  ? "success"
                  : attempt.status === "expired"
                    ? "warning"
                    : "brand"
              }
            >
              {attempt.status.replace("_", " ")}
            </StatusBadge>
            {remainingSeconds !== null && (
              <StatusBadge tone={remainingSeconds <= 120 ? "danger" : "neutral"}>
                {`Time left: ${formatClock(remainingSeconds)}`}
              </StatusBadge>
            )}
            <button type="button" className="viora-btn viora-btn-sm" onClick={onBack}>
              Back to Assessments
            </button>
          </div>
        }
      >
        {attempt.instructions && (
          <p style={{ marginTop: 0 }}>{attempt.instructions}</p>
        )}

        {attempt.status !== "in_progress" && (
          <div
            style={{
              padding: "0.75rem 1rem",
              borderRadius: "var(--radius-md)",
              background: "var(--color-surface-subtle)",
              marginBottom: "0.75rem",
            }}
          >
            <strong>
              {attempt.status === "submitted"
                ? `Submitted on ${attempt.submitted_at ? new Date(attempt.submitted_at).toLocaleString() : "record"}.`
                : "Time expired. Your saved responses have been preserved and locked."}
            </strong>
            <p className="viora-field-hint" style={{ margin: "0.25rem 0 0" }}>
              Official results and answer keys are not released here.
            </p>
          </div>
        )}

        {/* Question palette */}
        <div
          className="viora-row"
          style={{ gap: "0.4rem", flexWrap: "wrap", marginBottom: "1rem" }}
        >
          {questions.map((q, idx) => {
            const isCurr = idx === currentIdx;
            const isAns = hasAnswer(responses[q.question_id]);
            const isMarked = markedSet.has(q.question_id);
            return (
              <button
                key={q.question_id}
                type="button"
                className={`viora-btn viora-btn-sm ${
                  isCurr ? "viora-btn-primary" : ""
                }`}
                style={{
                  borderColor: isMarked
                    ? "var(--color-warning)"
                    : isAns
                      ? "var(--color-success)"
                      : undefined,
                }}
                onClick={() => setCurrentIdx(idx)}
              >
                {idx + 1}
                {isMarked ? " ★" : isAns ? " ✓" : ""}
              </button>
            );
          })}
        </div>

        {activeQ && (
          <div
            style={{
              border: "1px solid var(--color-border-subtle)",
              borderRadius: "var(--radius-md)",
              padding: "1rem",
              display: "grid",
              gap: "0.85rem",
            }}
          >
            <div
              className="viora-row"
              style={{ justifyContent: "space-between", flexWrap: "wrap" }}
            >
              <strong>
                Question {currentIdx + 1} of {questions.length} ·{" "}
                {activeQ.question_type.replace("_", " ")} ({activeQ.marks} marks)
              </strong>
              {isEditable && (
                <button
                  type="button"
                  className="viora-btn viora-btn-sm"
                  onClick={() => toggleMark(activeQ.question_id)}
                >
                  {markedSet.has(activeQ.question_id)
                    ? "Unmark Review"
                    : "Mark for Review"}
                </button>
              )}
            </div>

            <RichAcademicContent content={activeQ.prompt} />

            {activeQ.question_type === "mcq" ? (
              <div style={{ display: "grid", gap: "0.5rem" }}>
                {(activeQ.options ?? []).map((opt) => {
                  const selected =
                    responses[activeQ.question_id]?.selected_option_id ===
                    opt.option_id;
                  return (
                    <label
                      key={opt.option_id}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: "0.6rem",
                        padding: "0.6rem 0.75rem",
                        border: "1px solid var(--color-border-subtle)",
                        borderRadius: "var(--radius-sm)",
                        cursor: isEditable ? "pointer" : "default",
                        background: selected
                          ? "var(--color-surface-subtle)"
                          : undefined,
                      }}
                    >
                      <input
                        type="radio"
                        name={`q_${activeQ.question_id}`}
                        disabled={!isEditable}
                        checked={selected}
                        onChange={() => {
                          const next = {
                            ...responsesRef.current,
                            [activeQ.question_id]: {
                              selected_option_id: opt.option_id,
                              text_response: null,
                            },
                          };
                          responsesRef.current = next;
                          setResponses(next);
                          queueAutosave();
                        }}
                      />
                      <span>{opt.text}</span>
                    </label>
                  );
                })}
              </div>
            ) : (
              <textarea
                className="viora-textarea"
                aria-label={`Response for question ${activeQ.order_index + 1}`}
                rows={activeQ.question_type === "descriptive" ? 6 : 3}
                disabled={!isEditable}
                placeholder="Type your response here…"
                value={responses[activeQ.question_id]?.text_response ?? ""}
                onChange={(e) => {
                  const val = e.target.value;
                  const next = {
                    ...responsesRef.current,
                    [activeQ.question_id]: {
                      selected_option_id: null,
                      text_response: val,
                    },
                  };
                  responsesRef.current = next;
                  setResponses(next);
                  queueAutosave();
                }}
              />
            )}

            <div
              className="viora-row"
              style={{ justifyContent: "space-between", flexWrap: "wrap" }}
            >
              <div className="viora-row" style={{ gap: "0.5rem" }}>
                <button
                  type="button"
                  className="viora-btn viora-btn-sm"
                  disabled={currentIdx === 0}
                  onClick={() => setCurrentIdx((i) => Math.max(0, i - 1))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="viora-btn viora-btn-sm"
                  disabled={currentIdx >= questions.length - 1}
                  onClick={() =>
                    setCurrentIdx((i) => Math.min(questions.length - 1, i + 1))
                  }
                >
                  Next
                </button>
              </div>

              {isEditable && (
                <div className="viora-row" style={{ gap: "0.6rem" }}>
                  <span className="viora-field-hint">
                    {saveState === "saving"
                      ? "Saving…"
                      : saveState === "saved"
                        ? "Saved"
                        : `${answeredCount}/${questions.length} answered`}
                  </span>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => {
                      void flushAutosave();
                    }}
                  >
                    Save Progress
                  </button>
                  <button
                    type="button"
                    className="viora-btn viora-btn-primary"
                    disabled={submitting}
                    onClick={() => setConfirmSubmit(true)}
                  >
                    Submit Assessment
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </SectionCard>

      <ConfirmDialog
        open={confirmSubmit}
        title="Confirm Assessment Submission"
        message={`You have answered ${answeredCount} of ${questions.length} questions (${marked.length} marked for review). Once submitted, your responses cannot be modified.`}
        confirmLabel="Submit Final Responses"
        busy={submitting}
        onConfirm={() => void handleConfirmSubmit()}
        onCancel={() => setConfirmSubmit(false)}
      />
    </div>
  );
}
