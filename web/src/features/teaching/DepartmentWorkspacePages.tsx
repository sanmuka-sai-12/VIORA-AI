import { useCallback, useEffect, useState } from "react";
import type { components } from "../../api/generated";
import {
  normalizeApiError,
  type DepartmentAnnouncementSummary,
  type DepartmentMaterialSummary,
  type DepartmentOverviewSummary,
  type DepartmentSubjectOverview,
  type NormalizedApiError,
} from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import type { AppRouteId } from "../../auth/routeGuard";
import { ErrorState, LoadingSpinner } from "../../components/common/FeedbackStates";
import {
  DataTable,
  PageHeader,
  SectionCard,
  StatusBadge,
} from "../../components/common/UiPrimitives";
import { useTenant } from "../../tenant/TenantContext";
import { downloadCsv, safeFilename } from "../../utils/exportUtils";
import { AcademicYearsSemestersPage } from "../academics/AcademicYearsSemestersPage";
import { DepartmentsPage } from "../academics/DepartmentsPage";
import { OfferingsPage } from "../academics/OfferingsPage";
import { ProgrammesPage } from "../academics/ProgrammesPage";
import { SectionsPage } from "../academics/SectionsPage";
import { SubjectsPage } from "../academics/SubjectsPage";
import { ClassroomPage } from "../classroom/ClassroomPage";
import { AssignmentModal } from "../common/AssignmentModal";
import { useTenantOptions } from "../common/useTenantOptions";

type InstitutionPerformanceDashboardResponse =
  components["schemas"]["InstitutionPerformanceDashboardResponse"];
type InstitutionOfferingPerformanceRow =
  components["schemas"]["InstitutionOfferingPerformanceRow"];

function formatPct(val: number | null | undefined): string {
  return val === null || val === undefined ? "—" : `${val.toFixed(2)}%`;
}

export function DepartmentOverviewPage({
  onNavigate,
  onOpenSubject,
  onOpenClassroom,
}: {
  onNavigate: (route: AppRouteId) => void;
  onOpenSubject: (subjectId: string) => void;
  onOpenClassroom: (offeringId: string) => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const { snapshot: tenant } = useTenant();
  const tenantId = tenant.selectedTenantId;

  const [data, setData] = useState<DepartmentOverviewSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<NormalizedApiError | null>(null);

  const load = useCallback(async () => {
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/department-overview", {
          params: { path: { tenant_id: tenantId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError(
          normalizeApiError(
            res.error,
            res.response.status,
            "Unable to load department overview.",
          ),
        );
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!tenantId) return null;

  const deptLabel =
    data && data.departments.length > 0
      ? data.departments.map((d) => d.name).join(", ")
      : "Assigned Department";

  const metrics: Array<{
    label: string;
    value: string | number;
    hint: string;
    route: AppRouteId;
  }> = data
    ? [
        {
          label: "Faculty",
          value: data.faculty_count,
          hint:
            data.invited_faculty_count > 0
              ? `${data.invited_faculty_count} pending invite`
              : "Manage department faculty",
          route: "hod-faculty",
        },
        {
          label: "Students",
          value: data.student_count,
          hint:
            data.invited_student_count > 0
              ? `${data.invited_student_count} pending activation`
              : "Manage student roster",
          route: "hod-students",
        },
        {
          label: "Sections",
          value: data.sections_count,
          hint: `${data.coordinator_assignments_count} coordinator assignments`,
          route: "hod-academics",
        },
        {
          label: "Subjects",
          value: data.subjects_count,
          hint: "Inspect subjects & offerings",
          route: "hod-subjects",
        },
        {
          label: "Classroom Offerings",
          value: data.offerings_count,
          hint: `${data.teacher_assignments_count} teaching assignments`,
          route: "hod-subjects",
        },
        {
          label: "Published Materials",
          value: data.published_materials_count,
          hint: "Across classroom offerings",
          route: "hod-materials",
        },
        {
          label: "Announcements",
          value: data.announcements_count,
          hint: "Recent classroom updates",
          route: "hod-announcements",
        },
        {
          label: "Academic Performance",
          value: formatPct(data.average_percentage),
          hint: `${data.offerings_with_results} / ${data.offerings_count} offerings published`,
          route: "hod-performance",
        },
      ]
    : [];

  return (
    <div className="viora-stack">
      <PageHeader
        title="Department Overview"
        subtitle={`Academic administration and live operational summary for ${deptLabel}.`}
        actions={
          <div className="viora-row">
            <button
              type="button"
              className="viora-btn viora-btn-sm"
              onClick={() => onNavigate("hod-faculty")}
            >
              Manage Faculty
            </button>
            <button
              type="button"
              className="viora-btn viora-btn-sm viora-btn-primary"
              onClick={() => onNavigate("hod-students")}
            >
              Manage Students
            </button>
          </div>
        }
      />

      {loading && <LoadingSpinner message="Loading department overview..." />}
      {!loading && error && (
        <ErrorState
          title="Could not load department overview"
          message={error.message}
          onRetry={() => void load()}
        />
      )}

      {!loading && !error && data && (
        <>
          <div className="viora-grid viora-grid-3">
            {metrics.map((m) => (
              <button
                key={m.label}
                type="button"
                className="viora-subject-card"
                style={{ textAlign: "left" }}
                onClick={() => onNavigate(m.route)}
              >
                <span className="viora-field-hint">{m.label}</span>
                <strong
                  style={{
                    fontSize: "1.5rem",
                    color: "var(--color-brand-primary)",
                  }}
                >
                  {m.value}
                </strong>
                <span className="viora-muted" style={{ fontSize: "0.82rem" }}>
                  {m.hint}
                </span>
              </button>
            ))}
          </div>

          <SectionCard
            title={`Department Subjects (${data.subjects.length})`}
            subtitle="Click any subject to inspect its classroom offerings, assigned faculty, and student roster."
            actions={
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() => onNavigate("hod-subjects")}
              >
                Explore All Subjects
              </button>
            }
          >
            <DataTable<DepartmentSubjectOverview>
              rows={data.subjects}
              rowKey={(s) => s.id}
              emptyTitle="No subjects configured"
              emptyDescription="Create departmental subjects from Academic Structure."
              columns={[
                {
                  key: "name",
                  header: "Subject",
                  render: (s) => (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      style={{ fontWeight: 600 }}
                      onClick={() => onOpenSubject(s.id)}
                    >
                      {s.name}
                    </button>
                  ),
                },
                {
                  key: "terms",
                  header: "Terms / Sections",
                  render: (s) =>
                    s.offerings_count > 0 ? (
                      <span>
                        {s.semester_names.join(", ")} · {s.section_names.join(", ")}
                      </span>
                    ) : (
                      <span className="viora-muted">No active offerings</span>
                    ),
                },
                {
                  key: "faculty",
                  header: "Assigned Faculty",
                  render: (s) =>
                    s.teacher_names.length > 0 ? (
                      s.teacher_names.join(", ")
                    ) : (
                      <span className="viora-muted">Unassigned</span>
                    ),
                },
                {
                  key: "enrolled",
                  header: "Enrolled",
                  render: (s) => s.enrolled_count,
                },
                {
                  key: "actions",
                  header: "Action",
                  render: (s) => (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm viora-btn-primary"
                      onClick={() => onOpenSubject(s.id)}
                    >
                      Open Subject
                    </button>
                  ),
                },
              ]}
            />
          </SectionCard>

          <SectionCard
            title="Recent Classroom Announcements"
            subtitle="Latest updates posted across departmental classrooms."
            actions={
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() => onNavigate("hod-announcements")}
              >
                View All Announcements
              </button>
            }
          >
            {data.recent_announcements.length === 0 ? (
              <p className="viora-muted" style={{ margin: 0 }}>
                No classroom announcements have been posted in your department yet.
              </p>
            ) : (
              <div className="viora-stack">
                {data.recent_announcements.map((a) => (
                  <div
                    key={a.id}
                    style={{
                      padding: "0.85rem",
                      borderRadius: "var(--radius-sm)",
                      border: "1px solid var(--color-border)",
                      background: "var(--color-bg-subtle)",
                    }}
                  >
                    <div
                      className="viora-row"
                      style={{
                        justifyContent: "space-between",
                        alignItems: "flex-start",
                        flexWrap: "wrap",
                      }}
                    >
                      <div>
                        <div className="viora-row" style={{ gap: "0.5rem" }}>
                          <strong>{a.title}</strong>
                          {a.pinned && <StatusBadge tone="brand">Pinned</StatusBadge>}
                        </div>
                        <div className="viora-muted" style={{ fontSize: "0.8rem" }}>
                          {a.subject_name} · {a.section_name} · {a.author_name} ·{" "}
                          {new Date(a.created_at).toLocaleString()}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm"
                        onClick={() => onOpenClassroom(a.offering_id)}
                      >
                        Open Classroom
                      </button>
                    </div>
                    <p style={{ margin: "0.45rem 0 0", whiteSpace: "pre-wrap" }}>
                      {a.body}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </SectionCard>
        </>
      )}
    </div>
  );
}

type DeptStructureTab =
  | "sections"
  | "subjects"
  | "offerings"
  | "programmes"
  | "calendar"
  | "departments";

export function DepartmentAcademicStructurePage({
  onOpenSubject,
  onOpenClassroom,
}: {
  onOpenSubject: (subjectId: string) => void;
  onOpenClassroom: (offeringId: string) => void;
}) {
  const [tab, setTab] = useState<DeptStructureTab>("sections");

  const tabs: ReadonlyArray<{ id: DeptStructureTab; label: string }> = [
    { id: "sections", label: "Class Sections" },
    { id: "subjects", label: "Subjects" },
    { id: "offerings", label: "Offerings & Enrolments" },
    { id: "programmes", label: "Programmes (Read)" },
    { id: "calendar", label: "Calendar (Read)" },
    { id: "departments", label: "My Department" },
  ];

  return (
    <div className="viora-stack">
      <PageHeader
        title="Academic Structure"
        subtitle="Manage departmental sections, coordinators, catalog subjects, classroom offerings, and enrolments."
      />

      <div className="viora-tabs" role="tablist" aria-label="Department academic sections">
        {tabs.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={`viora-tab ${tab === item.id ? "is-active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "sections" && <SectionsPage embedded />}
      {tab === "subjects" && <SubjectsPage embedded onOpenSubject={onOpenSubject} />}
      {tab === "offerings" && <OfferingsPage embedded onOpenClassroom={onOpenClassroom} />}
      {tab === "programmes" && <ProgrammesPage embedded />}
      {tab === "calendar" && <AcademicYearsSemestersPage embedded />}
      {tab === "departments" && <DepartmentsPage embedded />}
    </div>
  );
}

export function DepartmentSubjectsClassroomsPage({
  initialSubjectId,
  initialOfferingId,
  onClearInitialSelection,
}: {
  initialSubjectId?: string;
  initialOfferingId?: string;
  onClearInitialSelection?: () => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const { snapshot: tenant } = useTenant();
  const tenantId = tenant.selectedTenantId;
  const options = useTenantOptions({ members: true });

  const [overview, setOverview] = useState<DepartmentOverviewSummary | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<NormalizedApiError | null>(null);
  const [selectedSubjectId, setSelectedSubjectId] = useState<string>(
    initialSubjectId ?? "",
  );
  const [activeOfferingId, setActiveOfferingId] = useState<string | null>(
    initialOfferingId ?? null,
  );
  const [assignmentModal, setAssignmentModal] = useState<{
    kind: "teachers" | "enrolments";
    offeringId: string;
    offeringName: string;
  } | null>(null);

  const load = useCallback(async () => {
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/department-overview", {
          params: { path: { tenant_id: tenantId } },
        }),
      );
      if (res.data) {
        setOverview(res.data);
        setSelectedSubjectId((prev) =>
          initialSubjectId && res.data!.subjects.some((s) => s.id === initialSubjectId)
            ? initialSubjectId
            : prev && res.data!.subjects.some((s) => s.id === prev)
              ? prev
              : res.data!.subjects[0]?.id ?? "",
        );
      } else {
        setError(
          normalizeApiError(
            res.error,
            res.response.status,
            "Unable to load departmental subjects.",
          ),
        );
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, initialSubjectId, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (initialOfferingId) {
      setActiveOfferingId(initialOfferingId);
    }
  }, [initialOfferingId]);

  useEffect(() => {
    if (initialSubjectId) {
      setSelectedSubjectId(initialSubjectId);
      setActiveOfferingId(null);
    }
  }, [initialSubjectId]);

  if (!tenantId) return null;

  if (activeOfferingId) {
    return (
      <ClassroomPage
        mode="hod"
        initialOfferingId={activeOfferingId}
        onBack={() => {
          setActiveOfferingId(null);
          onClearInitialSelection?.();
          void load();
        }}
        backLabel="Back to Subject Offerings"
      />
    );
  }

  const selectedSubject =
    overview?.subjects.find((s) => s.id === selectedSubjectId) ?? null;
  const subjectOfferings =
    overview && selectedSubject
      ? overview.offerings.filter((o) => o.subject_id === selectedSubject.id)
      : [];

  return (
    <div className="viora-stack">
      <PageHeader
        title="Subjects & Classrooms"
        subtitle="Navigate from department subjects to classroom offerings, teaching assignments, student enrolments, and live classrooms."
      />

      {loading && <LoadingSpinner message="Loading departmental subjects..." />}
      {!loading && error && (
        <ErrorState
          title="Could not load subjects"
          message={error.message}
          onRetry={() => void load()}
        />
      )}

      {!loading && !error && overview && (
        <>
          <SectionCard
            title={`Subjects (${overview.subjects.length})`}
            subtitle="Select a subject to inspect its terms, sections, lecturers, and classroom offerings."
          >
            {overview.subjects.length === 0 ? (
              <p className="viora-muted" style={{ margin: 0 }}>
                No active subjects found in your department.
              </p>
            ) : (
              <div className="viora-subject-grid">
                {overview.subjects.map((sub) => {
                  const selected = sub.id === selectedSubjectId;
                  return (
                    <button
                      key={sub.id}
                      type="button"
                      className={`viora-subject-card ${selected ? "is-selected" : ""}`}
                      onClick={() => setSelectedSubjectId(sub.id)}
                    >
                      <strong style={{ color: "var(--color-brand-primary)" }}>
                        {sub.name}
                      </strong>
                      <span className="viora-field-hint">
                        {sub.offerings_count} offering
                        {sub.offerings_count === 1 ? "" : "s"} · {sub.enrolled_count}{" "}
                        enrolled
                      </span>
                      <span className="viora-muted" style={{ fontSize: "0.78rem" }}>
                        {sub.teacher_names.length > 0
                          ? sub.teacher_names.join(", ")
                          : "No lecturer assigned"}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </SectionCard>

          {selectedSubject && (
            <>
              <SectionCard
                title={selectedSubject.name}
                subtitle={`Department: ${selectedSubject.department_name ?? "Assigned Department"}`}
              >
                <div className="viora-grid viora-grid-3">
                  <div>
                    <div className="viora-field-hint">Academic Terms</div>
                    <strong>
                      {selectedSubject.semester_names.join(", ") || "No active terms"}
                    </strong>
                  </div>
                  <div>
                    <div className="viora-field-hint">Associated Sections</div>
                    <strong>
                      {selectedSubject.section_names.join(", ") || "None"}
                    </strong>
                  </div>
                  <div>
                    <div className="viora-field-hint">Total Enrolled Students</div>
                    <strong>{selectedSubject.enrolled_count}</strong>
                  </div>
                </div>
              </SectionCard>

              <SectionCard
                title={`Classroom Offerings — ${selectedSubject.name} (${subjectOfferings.length})`}
                subtitle="Manage offering teachers, student enrolments, or open any classroom in supervisory view."
              >
                <DataTable
                  rows={subjectOfferings}
                  rowKey={(o) => o.offering_id}
                  emptyTitle="No active classroom offerings"
                  emptyDescription="This catalog subject has no active offerings in the current semester."
                  columns={[
                    {
                      key: "offering",
                      header: "Classroom Offering",
                      render: (o) => (
                        <div>
                          <strong>{o.offering_name}</strong>
                          <div className="viora-field-hint">
                            {o.semester_name} ({o.academic_year_name})
                          </div>
                        </div>
                      ),
                    },
                    {
                      key: "section",
                      header: "Section",
                      render: (o) => <strong>{o.section_name}</strong>,
                    },
                    {
                      key: "teachers",
                      header: "Assigned Teachers",
                      render: (o) =>
                        o.teacher_names.length > 0 ? (
                          o.teacher_names.join(", ")
                        ) : (
                          <span className="viora-muted">Unassigned</span>
                        ),
                    },
                    {
                      key: "actions",
                      header: "Actions",
                      render: (o) => (
                        <div className="viora-row">
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm viora-btn-primary"
                            onClick={() => setActiveOfferingId(o.offering_id)}
                          >
                            Open Classroom
                          </button>
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm"
                            onClick={() =>
                              setAssignmentModal({
                                kind: "teachers",
                                offeringId: o.offering_id,
                                offeringName: o.offering_name,
                              })
                            }
                          >
                            Teachers
                          </button>
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm"
                            onClick={() =>
                              setAssignmentModal({
                                kind: "enrolments",
                                offeringId: o.offering_id,
                                offeringName: o.offering_name,
                              })
                            }
                          >
                            Enrolments
                          </button>
                        </div>
                      ),
                    },
                  ]}
                />
              </SectionCard>
            </>
          )}
        </>
      )}

      {tenantId && assignmentModal && (
        <AssignmentModal
          open
          title={`${
            assignmentModal.kind === "teachers" ? "Teachers" : "Student Enrolments"
          } — ${assignmentModal.offeringName}`}
          subtitle={
            assignmentModal.kind === "teachers"
              ? "Assigned teachers must hold the subject_teacher role."
              : "Enrolled students must hold active membership with the student role."
          }
          canManage
          eligibleRoleFilter={
            assignmentModal.kind === "teachers" ? "subject_teacher" : "student"
          }
          assignActionLabel={
            assignmentModal.kind === "teachers" ? "Assign teacher" : "Enrol student"
          }
          revokeActionLabel={
            assignmentModal.kind === "teachers" ? "Revoke teacher" : "Withdraw"
          }
          members={options.members}
          onClose={() => {
            setAssignmentModal(null);
            void load();
          }}
          listFn={() =>
            assignmentModal.kind === "teachers"
              ? apiClient.GET(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/teachers",
                  {
                    params: {
                      path: { tenant_id: tenantId, offering_id: assignmentModal.offeringId },
                      query: { limit: 100 },
                    },
                  },
                )
              : apiClient.GET(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/enrolments",
                  {
                    params: {
                      path: { tenant_id: tenantId, offering_id: assignmentModal.offeringId },
                      query: { limit: 100 },
                    },
                  },
                )
          }
          assignFn={(userId) =>
            assignmentModal.kind === "teachers"
              ? apiClient.POST(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/teachers",
                  {
                    params: {
                      path: { tenant_id: tenantId, offering_id: assignmentModal.offeringId },
                    },
                    body: { user_id: userId },
                  },
                )
              : apiClient.POST(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/enrolments",
                  {
                    params: {
                      path: { tenant_id: tenantId, offering_id: assignmentModal.offeringId },
                    },
                    body: { user_id: userId },
                  },
                )
          }
          revokeFn={(userId) =>
            assignmentModal.kind === "teachers"
              ? apiClient.POST(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/teachers/{user_id}/revoke",
                  {
                    params: {
                      path: {
                        tenant_id: tenantId,
                        offering_id: assignmentModal.offeringId,
                        user_id: userId,
                      },
                    },
                  },
                )
              : apiClient.POST(
                  "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/enrolments/{user_id}/withdraw",
                  {
                    params: {
                      path: {
                        tenant_id: tenantId,
                        offering_id: assignmentModal.offeringId,
                        user_id: userId,
                      },
                    },
                  },
                )
          }
        />
      )}
    </div>
  );
}

export function DepartmentPerformancePage({
  onOpenClassroom,
}: {
  onOpenClassroom: (offeringId: string) => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const { snapshot: tenant } = useTenant();
  const tenantId = tenant.selectedTenantId;

  const [data, setData] =
    useState<InstitutionPerformanceDashboardResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/department-performance", {
          params: { path: { tenant_id: tenantId } },
        }),
      );
      if (res.data) {
        setData(res.data);
      } else {
        setError("Unable to load department performance.");
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!tenantId) return null;

  return (
    <div className="viora-stack">
      <PageHeader
        title="Department Performance"
        subtitle="Published assessment results across classroom offerings in your headed department."
      />

      {loading && <LoadingSpinner message="Loading department performance..." />}
      {!loading && error && <ErrorState message={error} onRetry={() => void load()} />}
      {!loading && !error && data && (
        <SectionCard
          title="Department Academic Performance"
          subtitle="Metrics reflect officially published assessment results only."
          actions={
            <button
              type="button"
              className="viora-btn viora-btn-sm"
              disabled={data.offerings.length === 0}
              onClick={() => {
                downloadCsv(
                  safeFilename("department-academic-report", "csv"),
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
          <div className="viora-grid viora-grid-3" style={{ marginBottom: "1rem" }}>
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
              <div className="viora-field-hint">Department Average</div>
              <strong>{formatPct(data.institution_average_percentage)}</strong>
            </div>
          </div>

          <DataTable<InstitutionOfferingPerformanceRow>
            rows={data.offerings}
            rowKey={(r) => r.offering_id}
            emptyTitle="No active subject offerings"
            emptyDescription="No active departmental offerings or published results yet."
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
              {
                key: "open",
                header: "Classroom",
                render: (r) => (
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => onOpenClassroom(r.offering_id)}
                  >
                    Inspect
                  </button>
                ),
              },
            ]}
          />
        </SectionCard>
      )}
    </div>
  );
}

export function DepartmentMaterialsPage({
  onOpenClassroom,
}: {
  onOpenClassroom: (offeringId: string) => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const { snapshot: tenant } = useTenant();
  const tenantId = tenant.selectedTenantId;

  const [items, setItems] = useState<DepartmentMaterialSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<NormalizedApiError | null>(null);
  const [subjectFilter, setSubjectFilter] = useState("");
  const [downloadErr, setDownloadErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/department-materials", {
          params: { path: { tenant_id: tenantId }, query: { limit: 200 } },
        }),
      );
      if (res.data) {
        setItems(res.data.items);
      } else {
        setError(
          normalizeApiError(
            res.error,
            res.response.status,
            "Unable to load study materials.",
          ),
        );
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleView = async (material: DepartmentMaterialSummary) => {
    if (!tenantId) return;
    setDownloadErr(null);
    const res = await authController.runWithFreshToken(() =>
      apiClient.GET("/api/v1/tenants/{tenant_id}/sources/{source_id}/download", {
        params: { path: { tenant_id: tenantId, source_id: material.source_id } },
        parseAs: "blob",
      }),
    );
    if (!res.response.ok || !res.data) {
      setDownloadErr("Unable to open this study material.");
      return;
    }
    const blob = res.data as Blob;
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,noreferrer");
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  };

  if (!tenantId) return null;

  const subjects = Array.from(
    new Map(items.map((i) => [i.subject_id, i.subject_name])).entries(),
  ).sort((a, b) => a[1].localeCompare(b[1]));
  const visible = subjectFilter
    ? items.filter((i) => i.subject_id === subjectFilter)
    : items;

  return (
    <div className="viora-stack">
      <PageHeader
        title="Published Study Materials"
        subtitle="Published classroom study resources across your department (excludes private teacher drafts)."
      />

      {downloadErr && <ErrorState message={downloadErr} />}

      {loading && <LoadingSpinner message="Loading published study materials..." />}
      {!loading && error && (
        <ErrorState
          title="Could not load study materials"
          message={error.message}
          onRetry={() => void load()}
        />
      )}

      {!loading && !error && (
        <SectionCard
          title={`Materials (${visible.length})`}
          actions={
            subjects.length > 0 && (
              <select
                className="viora-select viora-select-inline"
                aria-label="Filter materials by subject"
                value={subjectFilter}
                onChange={(e) => setSubjectFilter(e.target.value)}
              >
                <option value="">All subjects</option>
                {subjects.map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            )
          }
        >
          <DataTable<DepartmentMaterialSummary>
            rows={visible}
            rowKey={(m) => m.source_id}
            emptyTitle="No published study materials yet"
            emptyDescription="Published classroom resources uploaded by faculty will appear here."
            columns={[
              {
                key: "title",
                header: "Material",
                render: (m) => (
                  <div>
                    <strong>{m.title}</strong>
                    {m.folder_label && (
                      <div className="viora-field-hint">{m.folder_label}</div>
                    )}
                  </div>
                ),
              },
              {
                key: "classroom",
                header: "Subject / Section",
                render: (m) => (
                  <div>
                    <strong>{m.subject_name}</strong>
                    <div className="viora-field-hint">{m.section_name}</div>
                  </div>
                ),
              },
              {
                key: "format",
                header: "Format",
                render: (m) => <StatusBadge tone="neutral">{m.input_format}</StatusBadge>,
              },
              {
                key: "updated",
                header: "Updated",
                render: (m) => new Date(m.updated_at).toLocaleDateString(),
              },
              {
                key: "actions",
                header: "Actions",
                render: (m) => (
                  <div className="viora-row">
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => void handleView(m)}
                    >
                      View / Download
                    </button>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => onOpenClassroom(m.offering_id)}
                    >
                      Classroom
                    </button>
                  </div>
                ),
              },
            ]}
          />
        </SectionCard>
      )}
    </div>
  );
}

export function DepartmentAnnouncementsPage({
  onOpenClassroom,
}: {
  onOpenClassroom: (offeringId: string) => void;
}) {
  const { apiClient, controller: authController } = useAuth();
  const { snapshot: tenant } = useTenant();
  const tenantId = tenant.selectedTenantId;

  const [items, setItems] = useState<DepartmentAnnouncementSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<NormalizedApiError | null>(null);
  const [subjectFilter, setSubjectFilter] = useState("");

  const load = useCallback(async () => {
    if (!tenantId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.GET("/api/v1/tenants/{tenant_id}/department-announcements", {
          params: { path: { tenant_id: tenantId }, query: { limit: 200 } },
        }),
      );
      if (res.data) {
        setItems(res.data.items);
      } else {
        setError(
          normalizeApiError(
            res.error,
            res.response.status,
            "Unable to load classroom announcements.",
          ),
        );
      }
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!tenantId) return null;

  const subjects = Array.from(
    new Map(items.map((i) => [i.subject_id, i.subject_name])).entries(),
  ).sort((a, b) => a[1].localeCompare(b[1]));
  const visible = subjectFilter
    ? items.filter((i) => i.subject_id === subjectFilter)
    : items;

  return (
    <div className="viora-stack">
      <PageHeader
        title="Classroom Announcements"
        subtitle="Aggregated announcements across classrooms in your headed department."
      />

      {loading && <LoadingSpinner message="Loading classroom announcements..." />}
      {!loading && error && (
        <ErrorState
          title="Could not load announcements"
          message={error.message}
          onRetry={() => void load()}
        />
      )}

      {!loading && !error && (
        <SectionCard
          title={`Announcements (${visible.length})`}
          actions={
            subjects.length > 0 && (
              <select
                className="viora-select viora-select-inline"
                aria-label="Filter announcements by subject"
                value={subjectFilter}
                onChange={(e) => setSubjectFilter(e.target.value)}
              >
                <option value="">All subjects</option>
                {subjects.map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            )
          }
        >
          {visible.length === 0 ? (
            <p className="viora-muted" style={{ margin: 0 }}>
              No classroom announcements have been posted across your department yet.
            </p>
          ) : (
            <div className="viora-stack">
              {visible.map((a) => (
                <div
                  key={a.id}
                  style={{
                    padding: "1rem",
                    borderRadius: "var(--radius-sm)",
                    border: "1px solid var(--color-border)",
                    background: "var(--color-bg-subtle)",
                  }}
                >
                  <div
                    className="viora-row"
                    style={{
                      justifyContent: "space-between",
                      alignItems: "flex-start",
                      flexWrap: "wrap",
                    }}
                  >
                    <div>
                      <div className="viora-row" style={{ gap: "0.5rem" }}>
                        <strong>{a.title}</strong>
                        {a.pinned && <StatusBadge tone="brand">Pinned</StatusBadge>}
                      </div>
                      <div className="viora-muted" style={{ fontSize: "0.8rem" }}>
                        {a.subject_name} · {a.section_name} · {a.author_name} ·{" "}
                        {new Date(a.created_at).toLocaleString()}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => onOpenClassroom(a.offering_id)}
                    >
                      Open Classroom
                    </button>
                  </div>
                  <p style={{ margin: "0.6rem 0 0", whiteSpace: "pre-wrap" }}>
                    {a.body}
                  </p>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      )}
    </div>
  );
}
