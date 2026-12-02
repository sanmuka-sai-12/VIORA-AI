import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { components } from "../../api/generated";
import { useAuth } from "../../auth/AuthContext";
import { ErrorState, LoadingSpinner } from "../../components/common/FeedbackStates";
import {
  DataTable,
  FormField,
  ModalDialog,
  SectionCard,
  StatusBadge,
} from "../../components/common/UiPrimitives";
import { useActionFeedback } from "../common/useActionFeedback";

type AssessmentEvaluationDashboardResponse =
  components["schemas"]["AssessmentEvaluationDashboardResponse"];
type AttemptEvaluationDetail = components["schemas"]["AttemptEvaluationDetail"];
type AttemptEvaluationSummary = components["schemas"]["AttemptEvaluationSummary"];

export function AssessmentEvaluationPanel({
  tenantId,
  assessmentId,
  onBack,
}: {
  tenantId: string;
  assessmentId: string;
  onBack: () => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const feedback = useActionFeedback();

  const [dashboard, setDashboard] =
    useState<AssessmentEvaluationDashboardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [selectedAttempt, setSelectedAttempt] =
    useState<AttemptEvaluationDetail | null>(null);
  const [marksDraft, setMarksDraft] = useState<
    Record<string, { awarded: string; feedback: string }>
  >({});
  const [overallFeedback, setOverallFeedback] = useState("");
  const [correctionReason, setCorrectionReason] = useState("");

  const [showPublishModal, setShowPublishModal] = useState(false);
  const [publishReason, setPublishReason] = useState("");

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/evaluations",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
          },
        ),
      );
      if (res.data) {
        setDashboard(res.data);
      } else {
        setError("Unable to load evaluation dashboard.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, assessmentId, authController, tenantId]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const openAttemptEvaluation = async (attemptId: string) => {
    setBusy(true);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/assessment-attempts/{attempt_id}/evaluation",
          {
            params: { path: { tenant_id: tenantId, attempt_id: attemptId } },
          },
        ),
      );
      if (res.data) {
        const d = res.data;
        setSelectedAttempt(d);
        const init: Record<string, { awarded: string; feedback: string }> = {};
        for (const q of d.questions) {
          init[q.question_id] = {
            awarded:
              q.awarded_marks !== null && q.awarded_marks !== undefined
                ? String(q.awarded_marks)
                : "",
            feedback: q.feedback ?? "",
          };
        }
        setMarksDraft(init);
        setOverallFeedback(d.overall_feedback ?? "");
        setCorrectionReason("");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSaveEvaluation = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedAttempt) return;
    const questionMarks: Record<
      string,
      { awarded_marks: number; feedback: string | null }
    > = {};

    for (const q of selectedAttempt.questions) {
      const entry = marksDraft[q.question_id];
      if (q.question_type === "mcq") {
        questionMarks[q.question_id] = {
          awarded_marks: q.awarded_marks ?? 0,
          feedback: entry?.feedback.trim() || null,
        };
      } else if (entry && entry.awarded.trim() !== "") {
        const val = Number(entry.awarded);
        if (!Number.isFinite(val) || val < 0 || val > q.max_marks) {
          feedback.setValidationError(
            `Marks for Q${q.order_index + 1} must be between 0 and ${q.max_marks}.`,
          );
          return;
        }
        questionMarks[q.question_id] = {
          awarded_marks: val,
          feedback: entry.feedback.trim() || null,
        };
      }
    }

    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.PUT(
          "/api/v1/tenants/{tenant_id}/assessment-attempts/{attempt_id}/evaluation",
          {
            params: {
              path: {
                tenant_id: tenantId,
                attempt_id: selectedAttempt.attempt_id,
              },
            },
            body: {
              question_marks: questionMarks,
              overall_feedback: overallFeedback.trim() || null,
              correction_reason: correctionReason.trim() || null,
            },
          },
        ),
      fallbackError: "Unable to save evaluation.",
      onSuccess: (updated) => {
        setSelectedAttempt(updated);
        feedback.setActionSuccess("Student evaluation saved.");
        void loadDashboard();
      },
    });
  };

  const handlePublishResults = async (e: FormEvent) => {
    e.preventDefault();
    if (!dashboard) return;
    if (dashboard.latest_result_version > 0 && !publishReason.trim()) {
      feedback.setValidationError(
        "A correction reason is required when republishing results.",
      );
      return;
    }
    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/results/publish",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
            body: { correction_reason: publishReason.trim() || null },
          },
        ),
      fallbackError: "Unable to publish official results.",
      onSuccess: () => {
        setShowPublishModal(false);
        setPublishReason("");
        feedback.setActionSuccess("Official results published to students.");
        void loadDashboard();
      },
    });
  };

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      {feedback.alerts}

      <SectionCard
        title={
          dashboard
            ? `Evaluation: ${dashboard.title}`
            : "Assessment Evaluation & Results"
        }
        subtitle={
          dashboard
            ? `${dashboard.completed_evaluations} of ${dashboard.total_attempts} attempts evaluated · Result version: v${dashboard.latest_result_version}`
            : "Review deterministic MCQ scoring, grade descriptive responses, and publish official results."
        }
        actions={
          <div className="viora-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
            {dashboard && (
              <button
                type="button"
                className="viora-btn viora-btn-primary"
                disabled={busy || !dashboard.can_publish_results}
                onClick={() => setShowPublishModal(true)}
              >
                {dashboard.latest_result_version > 0
                  ? "Publish Revised Results"
                  : "Publish Results"}
              </button>
            )}
            <button type="button" className="viora-btn" onClick={onBack}>
              Back to Assessments
            </button>
          </div>
        }
      >
        {loading && <LoadingSpinner message="Loading student submissions…" />}
        {error && <ErrorState message={error} />}

        {dashboard && dashboard.publish_block_reason && (
          <p className="viora-field-hint" style={{ marginTop: 0 }}>
            Result publication status: {dashboard.publish_block_reason}
          </p>
        )}

        {dashboard && (
          <DataTable<AttemptEvaluationSummary>
            rows={dashboard.attempts}
            rowKey={(row) => row.attempt_id}
            emptyTitle="No student attempts recorded yet."
            columns={[
              {
                key: "student",
                header: "Student",
                render: (r) => (
                  <div>
                    <strong>{r.student_name}</strong>
                    {r.roll_number && (
                      <div className="viora-field-hint">{r.roll_number}</div>
                    )}
                  </div>
                ),
              },
              {
                key: "attempt",
                header: "Attempt",
                render: (r) => (
                  <StatusBadge
                    tone={
                      r.attempt_status === "submitted"
                        ? "success"
                        : r.attempt_status === "expired"
                          ? "warning"
                          : "brand"
                    }
                  >
                    {r.attempt_status.replace("_", " ")}
                  </StatusBadge>
                ),
              },
              {
                key: "eval",
                header: "Evaluation",
                render: (r) => (
                  <StatusBadge
                    tone={
                      r.evaluation_status === "completed"
                        ? "success"
                        : r.evaluation_status === "in_progress"
                          ? "warning"
                          : "neutral"
                    }
                  >
                    {r.evaluation_status.replace("_", " ")}
                  </StatusBadge>
                ),
              },
              {
                key: "marks",
                header: "Score",
                render: (r) => `${r.awarded_total_marks} / ${r.max_total_marks}`,
              },
              {
                key: "actions",
                header: "Actions",
                render: (r) => (
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    disabled={busy || r.attempt_status === "in_progress"}
                    onClick={() => void openAttemptEvaluation(r.attempt_id)}
                  >
                    {r.attempt_status === "in_progress"
                      ? "In Progress"
                      : "Grade / Review"}
                  </button>
                ),
              },
            ]}
          />
        )}
      </SectionCard>

      {selectedAttempt && (
        <ModalDialog
          open={Boolean(selectedAttempt)}
          title={`Evaluate: ${selectedAttempt.student_name}`}
          onClose={() => setSelectedAttempt(null)}
        >
          <form onSubmit={(e) => void handleSaveEvaluation(e)} style={{ display: "grid", gap: "0.85rem" }}>
            <div className="viora-field-hint">
              Attempt v{selectedAttempt.version_number} · Status:{" "}
              {selectedAttempt.attempt_status} · Current Score:{" "}
              {selectedAttempt.awarded_total_marks} / {selectedAttempt.max_total_marks}
            </div>

            <div style={{ display: "grid", gap: "0.75rem", maxHeight: "52vh", overflowY: "auto" }}>
              {selectedAttempt.questions.map((q, idx) => {
                const draft = marksDraft[q.question_id] ?? {
                  awarded: "",
                  feedback: "",
                };
                return (
                  <div
                    key={q.question_id}
                    style={{
                      border: "1px solid var(--color-border-subtle)",
                      borderRadius: "var(--radius-md)",
                      padding: "0.75rem",
                      display: "grid",
                      gap: "0.45rem",
                    }}
                  >
                    <div className="viora-row" style={{ justifyContent: "space-between" }}>
                      <strong>
                        Q{idx + 1} ({q.question_type.replace("_", " ")})
                      </strong>
                      <span className="viora-field-hint">Max: {q.max_marks}</span>
                    </div>
                    <p style={{ margin: 0 }}>{q.prompt}</p>

                    {q.question_type === "mcq" ? (
                      <div className="viora-field-hint">
                        Student selected:{" "}
                        {q.options.find((o) => o.option_id === q.selected_option_id)
                          ?.text ?? "No answer"}{" "}
                        · Correct:{" "}
                        {q.options.find((o) => o.option_id === q.correct_option_id)
                          ?.text ?? "—"}{" "}
                        · Auto-scored: <strong>{q.awarded_marks ?? 0}</strong> /{" "}
                        {q.max_marks}
                      </div>
                    ) : (
                      <>
                        <div
                          style={{
                            padding: "0.5rem",
                            borderRadius: "var(--radius-sm)",
                            background: "var(--color-surface-subtle)",
                          }}
                        >
                          <div className="viora-field-hint">Student Response:</div>
                          <div>{q.text_response || "No response submitted."}</div>
                        </div>
                        {q.answer_key && (
                          <div className="viora-field-hint">
                            Answer Key / Rubric: {q.answer_key}
                          </div>
                        )}
                        <FormField label={`Awarded Marks (0 - ${q.max_marks})`}>
                          <input
                            className="viora-input"
                            aria-label={`Awarded Marks (0 - ${q.max_marks})`}
                            type="number"
                            step="0.5"
                            min={0}
                            max={q.max_marks}
                            value={draft.awarded}
                            onChange={(e) =>
                              setMarksDraft((prev) => ({
                                ...prev,
                                [q.question_id]: {
                                  ...draft,
                                  awarded: e.target.value,
                                },
                              }))
                            }
                          />
                        </FormField>
                      </>
                    )}

                    <FormField label="Question Feedback (optional)">
                      <input
                        className="viora-input"
                        aria-label={`Feedback for question ${q.order_index + 1}`}
                        value={draft.feedback}
                        onChange={(e) =>
                          setMarksDraft((prev) => ({
                            ...prev,
                            [q.question_id]: {
                              ...draft,
                              feedback: e.target.value,
                            },
                          }))
                        }
                      />
                    </FormField>
                  </div>
                );
              })}
            </div>

            <FormField label="Overall Feedback">
              <textarea
                className="viora-textarea"
                aria-label="Overall Feedback"
                rows={2}
                value={overallFeedback}
                onChange={(e) => setOverallFeedback(e.target.value)}
              />
            </FormField>

            {selectedAttempt.latest_result_version > 0 && (
              <FormField label="Correction Reason (required if marks change post-publication)">
                <input
                  className="viora-input"
                  aria-label="Correction Reason"
                  value={correctionReason}
                  onChange={(e) => setCorrectionReason(e.target.value)}
                  placeholder="Reason for post-publication mark adjustment…"
                />
              </FormField>
            )}

            <div className="viora-row" style={{ justifyContent: "flex-end", gap: "0.5rem" }}>
              <button
                type="button"
                className="viora-btn"
                onClick={() => setSelectedAttempt(null)}
              >
                Close
              </button>
              <button
                type="submit"
                className="viora-btn viora-btn-primary"
                disabled={busy}
              >
                {busy ? "Saving…" : "Save Evaluation"}
              </button>
            </div>
          </form>
        </ModalDialog>
      )}

      {showPublishModal && dashboard && (
        <ModalDialog
          open={showPublishModal}
          title={
            dashboard.latest_result_version > 0
              ? "Publish Revised Official Results"
              : "Publish Official Results"
          }
          onClose={() => setShowPublishModal(false)}
        >
          <form onSubmit={(e) => void handlePublishResults(e)} style={{ display: "grid", gap: "0.85rem" }}>
            <p style={{ margin: 0 }}>
              Publishing creates an immutable result version (v
              {dashboard.latest_result_version + 1}) visible only to each student
              for their own score and feedback.
            </p>
            {dashboard.latest_result_version > 0 && (
              <FormField label="Correction Reason">
                <input
                  className="viora-input"
                  aria-label="Publish Correction Reason"
                  value={publishReason}
                  onChange={(e) => setPublishReason(e.target.value)}
                  placeholder="Describe why results are being republished…"
                />
              </FormField>
            )}
            <div className="viora-row" style={{ justifyContent: "flex-end", gap: "0.5rem" }}>
              <button
                type="button"
                className="viora-btn"
                onClick={() => setShowPublishModal(false)}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="viora-btn viora-btn-primary"
                disabled={busy}
              >
                {busy ? "Publishing…" : "Confirm Publication"}
              </button>
            </div>
          </form>
        </ModalDialog>
      )}
    </div>
  );
}
