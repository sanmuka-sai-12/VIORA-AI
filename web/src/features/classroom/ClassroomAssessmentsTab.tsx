import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { components } from "../../api/generated";
import { useAuth } from "../../auth/AuthContext";
import { ErrorState, LoadingSpinner } from "../../components/common/FeedbackStates";
import {
  ConfirmDialog,
  FormField,
  ModalDialog,
  SectionCard,
  StatusBadge,
} from "../../components/common/UiPrimitives";
import { useActionFeedback } from "../common/useActionFeedback";
import { escapeHtml } from "../../utils/exportUtils";
import {
  exportAcademicPdf,
  renderMarkdownMathToHtml,
} from "../../utils/pdfExport";
import { AssessmentEvaluationPanel } from "./AssessmentEvaluationPanel";
import { OfficialAttemptRunner } from "./OfficialAttemptRunner";

type OfficialAssessmentSummary = components["schemas"]["OfficialAssessmentSummary"];
type OfficialAssessmentDetail = components["schemas"]["OfficialAssessmentDetail"];
type OfficialAttemptDetail = components["schemas"]["OfficialAttemptDetail"];
type StudentPublishedResultDetail =
  components["schemas"]["StudentPublishedResultDetail"];
type AssessmentQuestionInput = components["schemas"]["AssessmentQuestionInput"];
type AssessmentQuestionStudentView =
  components["schemas"]["AssessmentQuestionStudentView"];
type AssessmentKind = "quiz" | "examination";
type AssessmentQuestionType = "mcq" | "short_answer" | "descriptive";

interface EditableQuestion {
  question_id: string;
  order_index: number;
  question_type: AssessmentQuestionType;
  prompt: string;
  marks: string;
  options: Array<{ option_id: string; text: string }>;
  correct_option_id: string;
  answer_key: string;
  explanation: string;
}

function emptyQuestion(index: number): EditableQuestion {
  return {
    question_id: `q${Date.now()}_${index}`,
    order_index: index,
    question_type: "mcq",
    prompt: "",
    marks: "2",
    options: [
      { option_id: "a", text: "" },
      { option_id: "b", text: "" },
    ],
    correct_option_id: "a",
    answer_key: "",
    explanation: "",
  };
}

function toEditable(q: AssessmentQuestionInput, idx: number): EditableQuestion {
  return {
    question_id: q.question_id,
    order_index: idx,
    question_type: q.question_type,
    prompt: q.prompt,
    marks: String(q.marks),
    options: (q.options ?? []).map((o) => ({ option_id: o.option_id, text: o.text })),
    correct_option_id: q.correct_option_id ?? q.options?.[0]?.option_id ?? "",
    answer_key: q.answer_key ?? "",
    explanation: q.explanation ?? "",
  };
}

function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(
    d.getHours(),
  )}:${pad(d.getMinutes())}`;
}

function toIsoOrNull(localVal: string): string | null {
  if (!localVal.trim()) return null;
  const d = new Date(localVal);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "Not scheduled";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function ClassroomAssessmentsTab({
  tenantId,
  offeringId,
  isTeacherView,
  readOnlySupervisor = false,
}: {
  tenantId: string;
  offeringId: string;
  isTeacherView: boolean;
  readOnlySupervisor?: boolean;
}) {
  const { apiClient, controller: authController } = useAuth();
  const feedback = useActionFeedback();

  const [items, setItems] = useState<OfficialAssessmentSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Builder state (teacher)
  const [showBuilder, setShowBuilder] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingMeta, setEditingMeta] = useState<OfficialAssessmentDetail | null>(
    null,
  );
  const [kind, setKind] = useState<AssessmentKind>("quiz");
  const [title, setTitle] = useState("");
  const [instructions, setInstructions] = useState("");
  const [durationMinutes, setDurationMinutes] = useState("45");
  const [availableFrom, setAvailableFrom] = useState("");
  const [availableUntil, setAvailableUntil] = useState("");
  const [questions, setQuestions] = useState<EditableQuestion[]>([
    emptyQuestion(0),
  ]);

  // Preview / Detail modal
  const [previewDetail, setPreviewDetail] =
    useState<OfficialAssessmentDetail | null>(null);
  const [previewShowKeys, setPreviewShowKeys] = useState(false);
  const [deletingDraft, setDeletingDraft] =
    useState<OfficialAssessmentSummary | null>(null);

  // Student active attempt runner & published result
  const [activeAttempt, setActiveAttempt] =
    useState<OfficialAttemptDetail | null>(null);
  const [evaluatingAssessmentId, setEvaluatingAssessmentId] = useState<
    string | null
  >(null);
  const [studentResult, setStudentResult] =
    useState<StudentPublishedResultDetail | null>(null);

  const loadAssessments = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/assessments",
          {
            params: { path: { tenant_id: tenantId, offering_id: offeringId } },
          },
        ),
      );
      if (res.data) {
        setItems(res.data.items ?? []);
      } else {
        setError("Unable to load classroom assessments.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, offeringId, tenantId]);

  useEffect(() => {
    void loadAssessments();
  }, [loadAssessments]);

  const openNewBuilder = () => {
    setEditingId(null);
    setEditingMeta(null);
    setKind("quiz");
    setTitle("");
    setInstructions("");
    setDurationMinutes("45");
    setAvailableFrom("");
    setAvailableUntil("");
    setQuestions([emptyQuestion(0)]);
    setShowBuilder(true);
  };

  const openEditBuilder = async (assessmentId: string) => {
    setBusy(true);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/assessments/{assessment_id}", {
          params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
        }),
      );
      if (res.data) {
        const d = res.data;
        setEditingId(d.id);
        setEditingMeta(d);
        setKind(d.kind);
        setTitle(d.title);
        setInstructions(d.instructions ?? "");
        setDurationMinutes(d.duration_minutes ? String(d.duration_minutes) : "");
        setAvailableFrom(toLocalInput(d.available_from));
        setAvailableUntil(toLocalInput(d.available_until));
        setQuestions(
          d.draft_questions.length > 0
            ? d.draft_questions.map(toEditable)
            : [emptyQuestion(0)],
        );
        setShowBuilder(true);
      }
    } finally {
      setBusy(false);
    }
  };

  const openPreview = async (assessmentId: string) => {
    setBusy(true);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/assessments/{assessment_id}", {
          params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
        }),
      );
      if (res.data) {
        setPreviewShowKeys(false);
        setPreviewDetail(res.data);
      }
    } finally {
      setBusy(false);
    }
  };

  const buildPayloadQuestions = (): AssessmentQuestionInput[] | null => {
    const built: AssessmentQuestionInput[] = [];
    for (let i = 0; i < questions.length; i += 1) {
      const q = questions[i];
      if (!q.prompt.trim()) {
        feedback.setValidationError(`Question ${i + 1} prompt is required.`);
        return null;
      }
      const marksNum = Number(q.marks);
      if (!Number.isFinite(marksNum) || marksNum <= 0) {
        feedback.setValidationError(
          `Question ${i + 1} marks must be greater than 0.`,
        );
        return null;
      }
      if (q.question_type === "mcq") {
        const cleanOpts = q.options
          .map((o) => ({ option_id: o.option_id, text: o.text.trim() }))
          .filter((o) => o.text.length > 0);
        if (cleanOpts.length < 2) {
          feedback.setValidationError(
            `Question ${i + 1} (MCQ) needs at least 2 non-empty options.`,
          );
          return null;
        }
        if (!cleanOpts.some((o) => o.option_id === q.correct_option_id)) {
          feedback.setValidationError(
            `Question ${i + 1} (MCQ) must select a valid correct option.`,
          );
          return null;
        }
        built.push({
          question_id: q.question_id,
          order_index: i,
          question_type: "mcq",
          prompt: q.prompt.trim(),
          marks: marksNum,
          options: cleanOpts,
          correct_option_id: q.correct_option_id,
          answer_key: null,
          explanation: q.explanation.trim() || null,
        });
      } else {
        built.push({
          question_id: q.question_id,
          order_index: i,
          question_type: q.question_type,
          prompt: q.prompt.trim(),
          marks: marksNum,
          options: [],
          correct_option_id: null,
          answer_key: q.answer_key.trim() || null,
          explanation: q.explanation.trim() || null,
        });
      }
    }
    return built;
  };

  const handleSaveDraft = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) {
      feedback.setValidationError("Assessment title is required.");
      return;
    }
    const parsedQuestions = buildPayloadQuestions();
    if (!parsedQuestions) return;

    const dur = durationMinutes.trim() ? Number(durationMinutes) : null;
    if (dur !== null && (!Number.isInteger(dur) || dur <= 0)) {
      feedback.setValidationError("Duration must be a positive whole number.");
      return;
    }
    const fromIso = toIsoOrNull(availableFrom);
    const untilIso = toIsoOrNull(availableUntil);
    if (fromIso && untilIso && new Date(untilIso) <= new Date(fromIso)) {
      feedback.setValidationError("Available Until must be after Available From.");
      return;
    }

    const body = {
      kind,
      title: title.trim(),
      instructions: instructions.trim() || null,
      duration_minutes: dur,
      available_from: fromIso,
      available_until: untilIso,
      questions: parsedQuestions,
    };

    if (editingId) {
      await feedback.runApiAction({
        setBusy,
        call: () =>
          apiClient.PATCH(
            "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}",
            {
              params: { path: { tenant_id: tenantId, assessment_id: editingId } },
              body,
            },
          ),
        fallbackError: "Unable to update assessment draft.",
        onSuccess: () => {
          feedback.setActionSuccess("Assessment draft updated.");
          setShowBuilder(false);
          void loadAssessments();
        },
      });
    } else {
      await feedback.runApiAction({
        setBusy,
        call: () =>
          apiClient.POST(
            "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/assessments",
            {
              params: { path: { tenant_id: tenantId, offering_id: offeringId } },
              body,
            },
          ),
        fallbackError: "Unable to create assessment draft.",
        onSuccess: () => {
          feedback.setActionSuccess("Assessment draft created.");
          setShowBuilder(false);
          void loadAssessments();
        },
      });
    }
  };

  const handlePublish = async (assessmentId: string) => {
    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/publish",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
          },
        ),
      fallbackError: "Unable to publish assessment.",
      onSuccess: () => {
        feedback.setActionSuccess(
          "Assessment published with an immutable question version.",
        );
        void loadAssessments();
      },
    });
  };

  const handleWithdraw = async (assessmentId: string) => {
    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/withdraw",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
          },
        ),
      fallbackError: "Unable to withdraw assessment.",
      onSuccess: () => {
        feedback.setActionSuccess("Assessment withdrawn from students.");
        void loadAssessments();
      },
    });
  };

  const handleDeleteDraft = async () => {
    if (!deletingDraft) return;
    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.DELETE(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}",
          {
            params: {
              path: { tenant_id: tenantId, assessment_id: deletingDraft.id },
            },
          },
        ),
      fallbackError: "Unable to delete draft assessment.",
      onSuccess: () => {
        setDeletingDraft(null);
        feedback.setActionSuccess("Draft assessment deleted.");
        void loadAssessments();
      },
    });
  };

  const handleOpenStudentAttempt = async (assessmentId: string) => {
    setBusy(true);
    try {
      const existing = await authController.runWithFreshToken(() =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/my-attempt",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
          },
        ),
      );
      if (existing.data) {
        setActiveAttempt(existing.data);
        return;
      }
      await feedback.runApiAction({
        setBusy,
        call: () =>
          apiClient.POST(
            "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/attempts/start",
            {
              params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
            },
          ),
        fallbackError: "Unable to start official assessment.",
        onSuccess: (started) => {
          setActiveAttempt(started);
        },
      });
    } finally {
      setBusy(false);
    }
  };

  const handleOpenStudentResult = async (assessmentId: string) => {
    await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/assessments/{assessment_id}/my-result",
          {
            params: { path: { tenant_id: tenantId, assessment_id: assessmentId } },
          },
        ),
      fallbackError: "Unable to load published result.",
      onSuccess: (res) => {
        setStudentResult(res);
      },
    });
  };

  const draftTotalMarks = questions.reduce(
    (sum, q) => sum + (Number.isFinite(Number(q.marks)) ? Number(q.marks) : 0),
    0,
  );

  if (evaluatingAssessmentId && isTeacherView) {
    return (
      <AssessmentEvaluationPanel
        tenantId={tenantId}
        assessmentId={evaluatingAssessmentId}
        onBack={() => {
          setEvaluatingAssessmentId(null);
          void loadAssessments();
        }}
      />
    );
  }

  if (activeAttempt && !isTeacherView) {
    return (
      <OfficialAttemptRunner
        tenantId={tenantId}
        initialAttempt={activeAttempt}
        onAttemptUpdated={setActiveAttempt}
        onBack={() => {
          setActiveAttempt(null);
          void loadAssessments();
        }}
      />
    );
  }

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      {feedback.alerts}

      <SectionCard
        title={
          isTeacherView
            ? "Official Quizzes & Examinations"
            : "Published Quizzes & Examinations"
        }
        subtitle={
          isTeacherView
            ? "Create, preview, publish, and withdraw official classroom assessments. Published versions remain immutable."
            : "Official scheduled quizzes and examinations published by your subject teacher."
        }
        actions={
          isTeacherView ? (
            <button
              type="button"
              className="viora-btn viora-btn-primary"
              onClick={openNewBuilder}
            >
              Create Assessment
            </button>
          ) : undefined
        }
      >
        {loading && <LoadingSpinner message="Loading classroom assessments…" />}
        {error && <ErrorState message={error} />}
        {!loading && !error && items.length === 0 && (
          <p className="viora-field-hint">
            {isTeacherView
              ? "No official assessments yet. Create a quiz or examination draft to get started."
              : "No official quizzes or examinations have been published for this subject yet."}
          </p>
        )}

        {!loading && items.length > 0 && (
          <div style={{ display: "grid", gap: "0.75rem" }}>
            {items.map((item) => (
              <div
                key={item.id}
                style={{
                  border: "1px solid var(--color-border-subtle)",
                  borderRadius: "var(--radius-md)",
                  padding: "0.9rem 1rem",
                  background: "var(--color-surface)",
                  display: "grid",
                  gap: "0.5rem",
                }}
              >
                <div
                  className="viora-row"
                  style={{ justifyContent: "space-between", flexWrap: "wrap" }}
                >
                  <div className="viora-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
                    <strong>{item.title}</strong>
                    <StatusBadge tone="brand">
                      {item.kind === "quiz" ? "Quiz" : "Examination"}
                    </StatusBadge>
                    {isTeacherView && (
                      <StatusBadge
                        tone={
                          item.status === "published"
                            ? "success"
                            : item.status === "withdrawn"
                              ? "warning"
                              : "neutral"
                        }
                      >
                        {item.status}
                      </StatusBadge>
                    )}
                    {item.latest_published_version > 0 && (
                      <StatusBadge tone="neutral">
                        {`v${item.latest_published_version}`}
                      </StatusBadge>
                    )}
                  </div>
                  <span className="viora-field-hint">
                    {item.question_count} questions · {item.total_marks} marks
                    {item.duration_minutes ? ` · ${item.duration_minutes} min` : ""}
                  </span>
                </div>

                {item.instructions && (
                  <p style={{ margin: 0, fontSize: "0.9rem" }}>{item.instructions}</p>
                )}

                <div className="viora-field-hint">
                  Window: {formatDateTime(item.available_from)} —{" "}
                  {formatDateTime(item.available_until)}
                </div>

                <div className="viora-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    disabled={busy}
                    onClick={() => void openPreview(item.id)}
                  >
                    {isTeacherView ? "Preview" : "View Details"}
                  </button>
                  {!isTeacherView && !readOnlySupervisor && (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm viora-btn-primary"
                      disabled={busy}
                      onClick={() => void handleOpenStudentAttempt(item.id)}
                    >
                      Start / Resume Attempt
                    </button>
                  )}
                  {!isTeacherView && !readOnlySupervisor && item.latest_result_version > 0 && (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      disabled={busy}
                      onClick={() => void handleOpenStudentResult(item.id)}
                    >
                      View Published Result
                    </button>
                  )}
                  {isTeacherView && item.latest_published_version > 0 && (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      disabled={busy}
                      onClick={() => setEvaluatingAssessmentId(item.id)}
                    >
                      Evaluate & Results
                    </button>
                  )}
                  {isTeacherView && (
                    <>
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm"
                        disabled={busy}
                        onClick={() => void openEditBuilder(item.id)}
                      >
                        Edit Draft
                      </button>
                      {item.status !== "published" && (
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm viora-btn-primary"
                          disabled={busy || item.question_count === 0}
                          onClick={() => void handlePublish(item.id)}
                        >
                          Publish
                        </button>
                      )}
                      {item.status === "published" && (
                        <>
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm viora-btn-primary"
                            disabled={busy}
                            onClick={() => void handlePublish(item.id)}
                          >
                            Publish New Version
                          </button>
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm"
                            disabled={busy}
                            onClick={() => void handleWithdraw(item.id)}
                          >
                            Withdraw
                          </button>
                        </>
                      )}
                      {item.latest_published_version === 0 && (
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm viora-btn-danger"
                          disabled={busy}
                          onClick={() => setDeletingDraft(item)}
                        >
                          Delete Draft
                        </button>
                      )}
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </SectionCard>

      {showBuilder && isTeacherView && (
        <ModalDialog
          open={showBuilder}
          title={editingId ? "Edit Assessment Draft" : "Create Official Assessment"}
          onClose={() => setShowBuilder(false)}
        >
          <form onSubmit={(e) => void handleSaveDraft(e)} style={{ display: "grid", gap: "0.9rem" }}>
            {editingMeta?.status === "published" && (
              <p className="viora-field-hint" style={{ margin: 0 }}>
                Currently published as v{editingMeta.latest_published_version}. Editing this draft will not alter the published version until you click Publish New Version.
              </p>
            )}

            <div className="viora-form-grid">
              <FormField label="Assessment Type">
                <select
                  className="viora-select"
                  aria-label="Assessment Type"
                  value={kind}
                  onChange={(e) => setKind(e.target.value as AssessmentKind)}
                >
                  <option value="quiz">Quiz</option>
                  <option value="examination">Examination</option>
                </select>
              </FormField>
              <FormField label="Title">
                <input
                  className="viora-input"
                  aria-label="Assessment Title"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="e.g., Midterm Examination"
                />
              </FormField>
              <FormField label="Duration (minutes)">
                <input
                  className="viora-input"
                  aria-label="Duration (minutes)"
                  type="number"
                  min={1}
                  max={600}
                  value={durationMinutes}
                  onChange={(e) => setDurationMinutes(e.target.value)}
                />
              </FormField>
              <FormField label="Available From">
                <input
                  className="viora-input"
                  aria-label="Available From"
                  type="datetime-local"
                  value={availableFrom}
                  onChange={(e) => setAvailableFrom(e.target.value)}
                />
              </FormField>
              <FormField label="Available Until">
                <input
                  className="viora-input"
                  aria-label="Available Until"
                  type="datetime-local"
                  value={availableUntil}
                  onChange={(e) => setAvailableUntil(e.target.value)}
                />
              </FormField>
            </div>

            <FormField label="Instructions">
              <textarea
                className="viora-textarea"
                aria-label="Instructions"
                rows={2}
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                placeholder="Instructions shown to students before and during the assessment…"
              />
            </FormField>

            <div
              className="viora-row"
              style={{ justifyContent: "space-between", alignItems: "center" }}
            >
              <strong>
                Questions ({questions.length}) · Total Marks: {draftTotalMarks}
              </strong>
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() =>
                  setQuestions((prev) => [...prev, emptyQuestion(prev.length)])
                }
              >
                + Add Question
              </button>
            </div>

            <div style={{ display: "grid", gap: "0.75rem", maxHeight: "48vh", overflowY: "auto" }}>
              {questions.map((q, idx) => (
                <div
                  key={q.question_id}
                  style={{
                    border: "1px solid var(--color-border-subtle)",
                    borderRadius: "var(--radius-md)",
                    padding: "0.75rem",
                    display: "grid",
                    gap: "0.6rem",
                  }}
                >
                  <div
                    className="viora-row"
                    style={{ justifyContent: "space-between", flexWrap: "wrap" }}
                  >
                    <strong>Question {idx + 1}</strong>
                    <div className="viora-row" style={{ gap: "0.5rem" }}>
                      <select
                        className="viora-select"
                        aria-label={`Question ${idx + 1} type`}
                        value={q.question_type}
                        onChange={(e) => {
                          const nextType = e.target.value as AssessmentQuestionType;
                          setQuestions((prev) =>
                            prev.map((item, i) =>
                              i === idx ? { ...item, question_type: nextType } : item,
                            ),
                          );
                        }}
                      >
                        <option value="mcq">MCQ</option>
                        <option value="short_answer">Short Answer</option>
                        <option value="descriptive">Descriptive</option>
                      </select>
                      <input
                        className="viora-input"
                        type="number"
                        step="0.5"
                        min="0.5"
                        style={{ width: "5.5rem" }}
                        value={q.marks}
                        onChange={(e) =>
                          setQuestions((prev) =>
                            prev.map((item, i) =>
                              i === idx ? { ...item, marks: e.target.value } : item,
                            ),
                          )
                        }
                        aria-label="Marks"
                      />
                      {questions.length > 1 && (
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm viora-btn-danger"
                          onClick={() =>
                            setQuestions((prev) => prev.filter((_, i) => i !== idx))
                          }
                        >
                          Remove
                        </button>
                      )}
                    </div>
                  </div>

                  <textarea
                    className="viora-textarea"
                    aria-label={`Question ${idx + 1} prompt`}
                    rows={2}
                    placeholder="Question prompt…"
                    value={q.prompt}
                    onChange={(e) =>
                      setQuestions((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, prompt: e.target.value } : item,
                        ),
                      )
                    }
                  />

                  {q.question_type === "mcq" ? (
                    <div style={{ display: "grid", gap: "0.4rem" }}>
                      {q.options.map((opt, oIdx) => (
                        <div key={opt.option_id} className="viora-row" style={{ gap: "0.5rem" }}>
                          <input
                            type="radio"
                            name={`correct_${q.question_id}`}
                            checked={q.correct_option_id === opt.option_id}
                            onChange={() =>
                              setQuestions((prev) =>
                                prev.map((item, i) =>
                                  i === idx
                                    ? { ...item, correct_option_id: opt.option_id }
                                    : item,
                                ),
                              )
                            }
                            aria-label={`Correct option ${oIdx + 1}`}
                          />
                          <input
                            className="viora-input"
                            aria-label={`Question ${idx + 1} option ${oIdx + 1}`}
                            placeholder={`Option ${oIdx + 1}`}
                            value={opt.text}
                            onChange={(e) =>
                              setQuestions((prev) =>
                                prev.map((item, i) =>
                                  i === idx
                                    ? {
                                        ...item,
                                        options: item.options.map((o, oi) =>
                                          oi === oIdx ? { ...o, text: e.target.value } : o,
                                        ),
                                      }
                                    : item,
                                ),
                              )
                            }
                          />
                          {q.options.length > 2 && (
                            <button
                              type="button"
                              className="viora-btn viora-btn-sm"
                              onClick={() =>
                                setQuestions((prev) =>
                                  prev.map((item, i) =>
                                    i === idx
                                      ? {
                                          ...item,
                                          options: item.options.filter(
                                            (_, oi) => oi !== oIdx,
                                          ),
                                        }
                                      : item,
                                  ),
                                )
                              }
                            >
                              ×
                            </button>
                          )}
                        </div>
                      ))}
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm"
                        style={{ justifySelf: "start" }}
                        onClick={() =>
                          setQuestions((prev) =>
                            prev.map((item, i) =>
                              i === idx
                                ? {
                                    ...item,
                                    options: [
                                      ...item.options,
                                      {
                                        option_id: `opt_${Date.now()}_${item.options.length}`,
                                        text: "",
                                      },
                                    ],
                                  }
                                : item,
                            ),
                          )
                        }
                      >
                        + Add Option
                      </button>
                    </div>
                  ) : (
                    <textarea
                      className="viora-textarea"
                      aria-label={`Question ${idx + 1} answer key`}
                      rows={2}
                      placeholder="Protected answer key / marking rubric (never visible to students)…"
                      value={q.answer_key}
                      onChange={(e) =>
                        setQuestions((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, answer_key: e.target.value } : item,
                          ),
                        )
                      }
                    />
                  )}
                </div>
              ))}
            </div>

            <div className="viora-row" style={{ justifyContent: "flex-end", gap: "0.5rem" }}>
              <button
                type="button"
                className="viora-btn"
                onClick={() => setShowBuilder(false)}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="viora-btn viora-btn-primary"
                disabled={busy}
              >
                {busy ? "Saving…" : "Save Draft"}
              </button>
            </div>
          </form>
        </ModalDialog>
      )}

      {previewDetail && (
        <ModalDialog
          open={Boolean(previewDetail)}
          title={previewDetail.title}
          onClose={() => setPreviewDetail(null)}
        >
          <div style={{ display: "grid", gap: "0.75rem" }}>
            <div className="viora-row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
              <span className="viora-field-hint">
                {previewDetail.kind === "quiz" ? "Quiz" : "Examination"} ·{" "}
                {previewDetail.total_marks} marks
                {previewDetail.duration_minutes
                  ? ` · ${previewDetail.duration_minutes} minutes`
                  : ""}
              </span>
              {isTeacherView && (
                <div className="viora-row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => setPreviewShowKeys((v) => !v)}
                  >
                    {previewShowKeys ? "Hide Answer Keys" : "Show Answer Keys"}
                  </button>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => {
                      const exportPaper = (includeKeys: boolean) => {
                        const questions = previewDetail.draft_questions;
                        const instrHtml = previewDetail.instructions
                          ? `<p><strong>Instructions:</strong> ${escapeHtml(previewDetail.instructions)}</p>`
                          : "";
                        const qHtml = questions
                          .map((q, idx) => {
                            const optsHtml =
                              q.options && q.options.length > 0
                                ? `<ul>${q.options
                                    .map(
                                      (o) =>
                                        `<li>${escapeHtml(o.text)}${
                                          includeKeys && q.correct_option_id === o.option_id
                                            ? " <strong>(Correct)</strong>"
                                            : ""
                                        }</li>`,
                                    )
                                    .join("")}</ul>`
                                : "";
                            const keyHtml =
                              includeKeys && q.answer_key
                                ? `<p><strong>Answer Key:</strong> ${renderMarkdownMathToHtml(q.answer_key)}</p>`
                                : "";
                            return `<div class="qa-card">
                              <div class="qa-head"><span>Q${idx + 1}. (${escapeHtml(
                                q.question_type.replace("_", " "),
                              )})</span><span>${q.marks} marks</span></div>
                              <div>${renderMarkdownMathToHtml(q.prompt)}</div>
                              ${optsHtml}
                              ${keyHtml}
                            </div>`;
                          })
                          .join("");
                        exportAcademicPdf({
                          title: previewDetail.title,
                          subtitle: includeKeys
                            ? "Faculty Question Paper & Answer Key"
                            : "Official Question Paper",
                          metadata: [
                            { label: "Type", value: previewDetail.kind === "quiz" ? "Quiz" : "Examination" },
                            { label: "Total Marks", value: String(previewDetail.total_marks) },
                            {
                              label: "Duration",
                              value: previewDetail.duration_minutes
                                ? `${previewDetail.duration_minutes} minutes`
                                : "Untimed",
                            },
                            { label: "Status", value: previewDetail.status },
                          ],
                          bodyHtml: `${instrHtml}${qHtml}`,
                        });
                      };
                      exportPaper(previewShowKeys);
                    }}
                  >
                    {previewShowKeys ? "Export Paper + Keys (PDF)" : "Export Question Paper (PDF)"}
                  </button>
                </div>
              )}
            </div>

            {previewDetail.instructions && (
              <p style={{ margin: 0 }}>{previewDetail.instructions}</p>
            )}

            <div className="viora-field-hint">
              Available: {formatDateTime(previewDetail.available_from)} —{" "}
              {formatDateTime(previewDetail.available_until)}
            </div>

            {(isTeacherView
              ? previewDetail.draft_questions
              : previewDetail.published_questions
            ).map((q, idx) => {
              const teacherQ = q as AssessmentQuestionInput;
              const studentQ = q as AssessmentQuestionStudentView;
              return (
                <div
                  key={q.question_id}
                  style={{
                    border: "1px solid var(--color-border-subtle)",
                    borderRadius: "var(--radius-md)",
                    padding: "0.75rem",
                    display: "grid",
                    gap: "0.4rem",
                  }}
                >
                  <div className="viora-row" style={{ justifyContent: "space-between" }}>
                    <strong>
                      Q{idx + 1}. ({q.question_type.replace("_", " ")})
                    </strong>
                    <span className="viora-field-hint">{q.marks} marks</span>
                  </div>
                  <p style={{ margin: 0 }}>{q.prompt}</p>
                  {studentQ.options && studentQ.options.length > 0 && (
                    <ul style={{ margin: 0, paddingLeft: "1.25rem" }}>
                      {studentQ.options.map((o) => (
                        <li key={o.option_id}>
                          {o.text}
                          {isTeacherView &&
                            previewShowKeys &&
                            teacherQ.correct_option_id === o.option_id && (
                              <strong style={{ marginLeft: "0.5rem" }}>
                                (Correct)
                              </strong>
                            )}
                        </li>
                      ))}
                    </ul>
                  )}
                  {isTeacherView && previewShowKeys && teacherQ.answer_key && (
                    <div className="viora-field-hint">
                      Answer key: {teacherQ.answer_key}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </ModalDialog>
      )}

      <ConfirmDialog
        open={Boolean(deletingDraft)}
        title="Delete Draft Assessment"
        message={
          deletingDraft
            ? `Delete draft "${deletingDraft.title}"? This cannot be undone.`
            : ""
        }
        confirmLabel="Delete Draft"
        danger
        busy={busy}
        onConfirm={() => void handleDeleteDraft()}
        onCancel={() => setDeletingDraft(null)}
      />

      {studentResult && (
        <ModalDialog
          open={Boolean(studentResult)}
          title={`Published Result: ${studentResult.title}`}
          onClose={() => setStudentResult(null)}
        >
          <div style={{ display: "grid", gap: "0.75rem" }}>
            <div className="viora-row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
              <div>
                <strong>
                  Score: {studentResult.awarded_total_marks} /{" "}
                  {studentResult.max_total_marks}
                </strong>
                <div className="viora-field-hint">
                  Result v{studentResult.result_version} · Published{" "}
                  {new Date(studentResult.published_at).toLocaleString()}
                </div>
              </div>
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() => {
                  const ovHtml = studentResult.overall_feedback
                    ? `<p><strong>Overall Feedback:</strong> ${escapeHtml(
                        studentResult.overall_feedback,
                      )}</p>`
                    : "";
                  const qHtml = studentResult.questions
                    .map((q, idx) => {
                      const ansText =
                        q.question_type === "mcq"
                          ? q.options.find((o) => o.option_id === q.selected_option_id)
                              ?.text ?? "No answer"
                          : q.text_response || "No response";
                      return `<div class="qa-card">
                        <div class="qa-head"><span>Question ${idx + 1}</span><span>${
                          q.awarded_marks
                        } / ${q.max_marks} marks</span></div>
                        <div>${renderMarkdownMathToHtml(q.prompt)}</div>
                        <p><strong>Your Response:</strong> ${escapeHtml(ansText)}</p>
                        ${
                          q.feedback
                            ? `<p><strong>Faculty Feedback:</strong> ${escapeHtml(q.feedback)}</p>`
                            : ""
                        }
                      </div>`;
                    })
                    .join("");
                  exportAcademicPdf({
                    title: studentResult.title,
                    subtitle: "Official Published Student Result",
                    metadata: [
                      {
                        label: "Total Score",
                        value: `${studentResult.awarded_total_marks} / ${studentResult.max_total_marks}`,
                      },
                      { label: "Result Version", value: `v${studentResult.result_version}` },
                      {
                        label: "Published",
                        value: new Date(studentResult.published_at).toLocaleString(),
                      },
                    ],
                    bodyHtml: `${ovHtml}${qHtml}`,
                  });
                }}
              >
                Export Result (PDF)
              </button>
            </div>
            {studentResult.overall_feedback && (
              <p style={{ margin: 0 }}>
                <strong>Overall Feedback:</strong> {studentResult.overall_feedback}
              </p>
            )}
            <div style={{ display: "grid", gap: "0.6rem", maxHeight: "50vh", overflowY: "auto" }}>
              {studentResult.questions.map((q, idx) => (
                <div
                  key={q.question_id}
                  style={{
                    border: "1px solid var(--color-border-subtle)",
                    borderRadius: "var(--radius-md)",
                    padding: "0.7rem",
                    display: "grid",
                    gap: "0.35rem",
                  }}
                >
                  <div className="viora-row" style={{ justifyContent: "space-between" }}>
                    <strong>Q{idx + 1}</strong>
                    <span>
                      {q.awarded_marks} / {q.max_marks} marks
                    </span>
                  </div>
                  <p style={{ margin: 0 }}>{q.prompt}</p>
                  {q.question_type === "mcq" ? (
                    <div className="viora-field-hint">
                      Your answer:{" "}
                      {q.options.find((o) => o.option_id === q.selected_option_id)
                        ?.text ?? "No answer"}
                    </div>
                  ) : (
                    <div className="viora-field-hint">
                      Your response: {q.text_response || "No response"}
                    </div>
                  )}
                  {q.feedback && (
                    <div className="viora-field-hint">Feedback: {q.feedback}</div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </ModalDialog>
      )}
    </div>
  );
}
