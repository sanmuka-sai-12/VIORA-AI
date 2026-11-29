import { useCallback, useEffect, useState } from "react";
import type { components } from "../../api/generated";
import { useAuth } from "../../auth/AuthContext";
import { downloadCsv, safeFilename } from "../../utils/exportUtils";
import { ErrorState, LoadingSpinner } from "../../components/common/FeedbackStates";
import {
  DataTable,
  SectionCard,
  StatusBadge,
} from "../../components/common/UiPrimitives";

type SubjectPerformanceDashboardResponse =
  components["schemas"]["SubjectPerformanceDashboardResponse"];
type AssessmentPerformanceStats =
  components["schemas"]["AssessmentPerformanceStats"];
type StudentSubjectRankingRow =
  components["schemas"]["StudentSubjectRankingRow"];
type ClassPerformanceDashboardResponse =
  components["schemas"]["ClassPerformanceDashboardResponse"];
type ClassSubjectPerformanceSummary =
  components["schemas"]["ClassSubjectPerformanceSummary"];
type ClassStudentPerformanceRow =
  components["schemas"]["ClassStudentPerformanceRow"];
type StudentPersonalPerformanceResponse =
  components["schemas"]["StudentPersonalPerformanceResponse"];
type StudentSubjectPerformanceSummary =
  components["schemas"]["StudentSubjectPerformanceSummary"];
type StudentPerformanceTrendPoint =
  components["schemas"]["StudentPerformanceTrendPoint"];
type InstitutionPerformanceDashboardResponse =
  components["schemas"]["InstitutionPerformanceDashboardResponse"];
type InstitutionOfferingPerformanceRow =
  components["schemas"]["InstitutionOfferingPerformanceRow"];

function formatPct(val: number | null | undefined): string {
  return val === null || val === undefined ? "—" : `${val.toFixed(2)}%`;
}

function RankDisplay({
  rank,
  tied,
}: {
  rank: number | null | undefined;
  tied?: boolean;
}) {
  if (rank === null || rank === undefined) {
    return <span className="viora-muted">—</span>;
  }
  return (
    <span className="viora-row" style={{ gap: "0.35rem" }}>
      <strong>#{rank}</strong>
      {tied && <StatusBadge tone="neutral">Tied</StatusBadge>}
    </span>
  );
}

export function SubjectPerformancePanel({
  tenantId,
  offeringId,
}: {
  tenantId: string;
  offeringId: string;
}) {
  const { apiClient, controller: authController } = useAuth();
  const [data, setData] =
    useState<SubjectPerformanceDashboardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/offerings/{offering_id}/performance", {
          params: { path: { tenant_id: tenantId, offering_id: offeringId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError("Unable to load subject performance.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, offeringId, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) return <LoadingSpinner message="Loading subject performance…" />;
  if (error) return <ErrorState message={error} />;
  if (!data) return null;

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <SectionCard
        title="Subject Performance Summary"
        subtitle={`${data.subject_name} · ${data.section_name}`}
      >
        <div className="viora-grid-3">
          <div>
            <div className="viora-field-hint">Enrolled Students</div>
            <strong>{data.enrolled_count}</strong>
          </div>
          <div>
            <div className="viora-field-hint">Published Assessments</div>
            <strong>{data.published_assessments_count}</strong>
          </div>
          <div>
            <div className="viora-field-hint">Subject Average</div>
            <strong>{formatPct(data.average_percentage)}</strong>
          </div>
        </div>
      </SectionCard>

      <SectionCard title="Assessment Statistics">
        <DataTable<AssessmentPerformanceStats>
          rows={data.assessments}
          rowKey={(r) => r.assessment_id}
          emptyTitle="No published results yet"
          emptyDescription="Assessment statistics appear once official results are published."
          columns={[
            {
              key: "title",
              header: "Assessment",
              render: (r) => (
                <div>
                  <strong>{r.title}</strong>
                  <div className="viora-field-hint">
                    {r.kind} · Result v{r.result_version}
                  </div>
                </div>
              ),
            },
            {
              key: "attendance",
              header: "Present / Absent",
              render: (r) => `${r.present_count} present · ${r.absent_count} absent`,
            },
            {
              key: "avg",
              header: "Average",
              render: (r) =>
                r.average_marks !== null && r.average_marks !== undefined
                  ? `${r.average_marks} / ${r.max_marks} (${formatPct(r.average_percentage)})`
                  : "—",
            },
            {
              key: "range",
              header: "High / Low",
              render: (r) =>
                `${formatPct(r.highest_percentage)} / ${formatPct(r.lowest_percentage)}`,
            },
          ]}
        />
      </SectionCard>

      <SectionCard
        title="Subject Student Rankings"
        actions={
          <button
            type="button"
            className="viora-btn viora-btn-sm"
            disabled={data.rankings.length === 0}
            onClick={() => {
              downloadCsv(
                safeFilename(`${data.subject_name}-${data.section_name}-rankings`, "csv"),
                [
                  "Rank",
                  "Tied",
                  "Student Name",
                  "Roll Number",
                  "Assessments Completed",
                  "Published Assessments",
                  "Absent Count",
                  "Awarded Marks",
                  "Max Marks",
                  "Normalized %",
                ],
                data.rankings.map((r) => [
                  r.rank ?? "Absent",
                  r.tied ? "Yes" : "No",
                  r.student_name,
                  r.roll_number ?? "",
                  r.assessments_completed,
                  r.published_assessments_count,
                  r.absent_count,
                  r.total_awarded_marks,
                  r.total_max_marks,
                  r.percentage ?? "",
                ]),
              );
            }}
          >
            Export Rankings CSV
          </button>
        }
      >
        <DataTable<StudentSubjectRankingRow>
          rows={data.rankings}
          rowKey={(r) => r.student_user_id}
          emptyTitle="No enrolled students"
          columns={[
            {
              key: "rank",
              header: "Rank",
              render: (r) => <RankDisplay rank={r.rank} tied={r.tied} />,
            },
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
              key: "completion",
              header: "Assessments",
              render: (r) =>
                `${r.assessments_completed}/${r.published_assessments_count}${
                  r.absent_count > 0 ? ` (${r.absent_count} absent)` : ""
                }`,
            },
            {
              key: "marks",
              header: "Total Marks",
              render: (r) =>
                r.total_max_marks > 0
                  ? `${r.total_awarded_marks} / ${r.total_max_marks}`
                  : "—",
            },
            {
              key: "pct",
              header: "Normalized %",
              render: (r) => <strong>{formatPct(r.percentage)}</strong>,
            },
          ]}
        />
      </SectionCard>
    </div>
  );
}

export function ClassPerformancePanel({
  tenantId,
  sectionId,
}: {
  tenantId: string;
  sectionId: string;
}) {
  const { apiClient, controller: authController } = useAuth();
  const [data, setData] =
    useState<ClassPerformanceDashboardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/sections/{section_id}/performance", {
          params: { path: { tenant_id: tenantId, section_id: sectionId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError("Unable to load class performance.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, sectionId, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) return <LoadingSpinner message="Loading class performance…" />;
  if (error) return <ErrorState message={error} />;
  if (!data) return null;

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <SectionCard
        title={`Class Performance — ${data.section_name}`}
        subtitle={`${data.published_assessments_count} published assessments · Class Average: ${formatPct(
          data.class_average_percentage,
        )}`}
      >
        <DataTable<ClassSubjectPerformanceSummary>
          rows={data.subjects}
          rowKey={(r) => r.offering_id}
          emptyTitle="No subjects in this section"
          columns={[
            {
              key: "subject",
              header: "Subject",
              render: (r) => <strong>{r.subject_name}</strong>,
            },
            {
              key: "published",
              header: "Published Assessments",
              render: (r) => r.published_assessments_count,
            },
            {
              key: "attendance",
              header: "Result Coverage",
              render: (r) => `${r.present_count} present · ${r.absent_count} absent`,
            },
            {
              key: "avg",
              header: "Average %",
              render: (r) => <strong>{formatPct(r.average_percentage)}</strong>,
            },
          ]}
        />
      </SectionCard>

      <SectionCard
        title="Class Standings Across Subjects"
        actions={
          <button
            type="button"
            className="viora-btn viora-btn-sm"
            disabled={data.rankings.length === 0}
            onClick={() => {
              downloadCsv(
                safeFilename(`${data.section_name}-class-performance`, "csv"),
                [
                  "Rank",
                  "Tied",
                  "Student Name",
                  "Roll Number",
                  "Assessments Completed",
                  "Published Assessments",
                  "Absent Count",
                  "Total Awarded",
                  "Total Max",
                  "Overall %",
                  "Subject Breakdown",
                ],
                data.rankings.map((r) => [
                  r.rank ?? "Absent",
                  r.tied ? "Yes" : "No",
                  r.student_name,
                  r.roll_number ?? "",
                  r.assessments_completed,
                  r.published_assessments_count,
                  r.absent_count,
                  r.total_awarded_marks,
                  r.total_max_marks,
                  r.overall_percentage ?? "",
                  r.subjects
                    .map((s) => `${s.subject_name}: ${formatPct(s.percentage)}`)
                    .join(" | "),
                ]),
              );
            }}
          >
            Export Class CSV
          </button>
        }
      >
        <DataTable<ClassStudentPerformanceRow>
          rows={data.rankings}
          rowKey={(r) => r.student_user_id}
          emptyTitle="No student results available"
          columns={[
            {
              key: "rank",
              header: "Rank",
              render: (r) => <RankDisplay rank={r.rank} tied={r.tied} />,
            },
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
              key: "subjects",
              header: "Subject Breakdown",
              render: (r) =>
                r.subjects.length === 0
                  ? "—"
                  : r.subjects
                      .map((s) => `${s.subject_name}: ${formatPct(s.percentage)}`)
                      .join(" · "),
            },
            {
              key: "overall",
              header: "Overall %",
              render: (r) => <strong>{formatPct(r.overall_percentage)}</strong>,
            },
          ]}
        />
      </SectionCard>
    </div>
  );
}

export function StudentPerformancePanel({ tenantId }: { tenantId: string }) {
  const { apiClient, controller: authController } = useAuth();
  const [data, setData] =
    useState<StudentPersonalPerformanceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/my-performance", {
          params: { path: { tenant_id: tenantId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError("Unable to load your performance summary.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) return <LoadingSpinner message="Loading your performance…" />;
  if (error) return <ErrorState message={error} />;
  if (!data) return null;

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <SectionCard
        title="My Academic Performance"
        subtitle="Calculated strictly from your officially published assessment results."
      >
        <div className="viora-grid-3">
          <div>
            <div className="viora-field-hint">Overall Percentage</div>
            <strong>{formatPct(data.overall_percentage)}</strong>
          </div>
          <div>
            <div className="viora-field-hint">Cumulative Marks</div>
            <strong>
              {data.total_max_marks > 0
                ? `${data.total_awarded_marks} / ${data.total_max_marks}`
                : "—"}
            </strong>
          </div>
          <div>
            <div className="viora-field-hint">Assessments Completed</div>
            <strong>
              {data.assessments_completed} / {data.published_assessments_count}
              {data.absent_count > 0 ? ` (${data.absent_count} absent)` : ""}
            </strong>
          </div>
        </div>
      </SectionCard>

      <SectionCard title="Subject Performance & Individual Rank">
        <DataTable<StudentSubjectPerformanceSummary>
          rows={data.subjects}
          rowKey={(r) => r.offering_id}
          emptyTitle="No enrolled subjects"
          columns={[
            {
              key: "subject",
              header: "Subject",
              render: (r) => (
                <div>
                  <strong>{r.subject_name}</strong>
                  <div className="viora-field-hint">{r.section_name}</div>
                </div>
              ),
            },
            {
              key: "rank",
              header: "Your Rank",
              render: (r) =>
                r.rank !== null && r.rank !== undefined ? (
                  <span className="viora-row" style={{ gap: "0.35rem" }}>
                    <strong>
                      #{r.rank} of {r.cohort_size}
                    </strong>
                    {r.tied && <StatusBadge tone="neutral">Tied</StatusBadge>}
                  </span>
                ) : (
                  "—"
                ),
            },
            {
              key: "marks",
              header: "Marks",
              render: (r) =>
                r.total_max_marks > 0
                  ? `${r.total_awarded_marks} / ${r.total_max_marks}`
                  : "—",
            },
            {
              key: "pct",
              header: "Percentage",
              render: (r) => <strong>{formatPct(r.percentage)}</strong>,
            },
          ]}
        />
      </SectionCard>

      <SectionCard title="Assessment Performance Trends">
        <DataTable<StudentPerformanceTrendPoint>
          rows={data.trends}
          rowKey={(r) => r.assessment_id}
          emptyTitle="No published assessment results yet"
          columns={[
            {
              key: "assessment",
              header: "Assessment",
              render: (r) => (
                <div>
                  <strong>{r.title}</strong>
                  <div className="viora-field-hint">
                    {r.subject_name} · {r.kind} · v{r.result_version}
                  </div>
                </div>
              ),
            },
            {
              key: "status",
              header: "Status",
              render: (r) => (
                <StatusBadge tone={r.status === "present" ? "success" : "warning"}>
                  {r.status}
                </StatusBadge>
              ),
            },
            {
              key: "score",
              header: "Score",
              render: (r) =>
                r.status === "present" && r.awarded_marks !== null
                  ? `${r.awarded_marks} / ${r.max_marks} (${formatPct(r.percentage)})`
                  : `0 / ${r.max_marks} (Absent)`,
            },
          ]}
        />
      </SectionCard>
    </div>
  );
}

export function InstitutionPerformancePanel({ tenantId }: { tenantId: string }) {
  const { apiClient, controller: authController } = useAuth();
  const [data, setData] =
    useState<InstitutionPerformanceDashboardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/institution-performance", {
          params: { path: { tenant_id: tenantId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError("Unable to load institution performance.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) return <LoadingSpinner message="Loading academic performance…" />;
  if (error) return <ErrorState message={error} />;
  if (!data) return null;

  return (
    <SectionCard
      title="Institution Academic Performance"
      subtitle="Summary across all active subject offerings with officially published results."
      actions={
        <button
          type="button"
          className="viora-btn viora-btn-sm"
          disabled={data.offerings.length === 0}
          onClick={() => {
            downloadCsv(
              safeFilename("institution-academic-report", "csv"),
              [
                "Subject",
                "Section",
                "Offering",
                "Enrolled",
                "Published Assessments",
                "Average %",
              ],
              data.offerings.map((o) => [
                o.subject_name,
                o.section_name,
                o.offering_name,
                o.enrolled_count,
                o.published_assessments_count,
                o.average_percentage ?? "",
              ]),
            );
          }}
        >
          Export Report CSV
        </button>
      }
    >
      <div className="viora-grid-3" style={{ marginBottom: "1rem" }}>
        <div>
          <div className="viora-field-hint">Offerings with Results</div>
          <strong>
            {data.offerings_with_results} / {data.total_offerings}
          </strong>
        </div>
        <div>
          <div className="viora-field-hint">Published Assessments</div>
          <strong>{data.total_published_assessments}</strong>
        </div>
        <div>
          <div className="viora-field-hint">Institution Average</div>
          <strong>{formatPct(data.institution_average_percentage)}</strong>
        </div>
      </div>

      <DataTable<InstitutionOfferingPerformanceRow>
        rows={data.offerings}
        rowKey={(r) => r.offering_id}
        emptyTitle="No active subject offerings"
        columns={[
          {
            key: "offering",
            header: "Subject Offering",
            render: (r) => (
              <div>
                <strong>{r.subject_name}</strong>
                <div className="viora-field-hint">{r.section_name}</div>
              </div>
            ),
          },
          {
            key: "enrolled",
            header: "Enrolled",
            render: (r) => r.enrolled_count,
          },
          {
            key: "published",
            header: "Published Assessments",
            render: (r) => r.published_assessments_count,
          },
          {
            key: "avg",
            header: "Average %",
            render: (r) => <strong>{formatPct(r.average_percentage)}</strong>,
          },
        ]}
      />
    </SectionCard>
  );
}
