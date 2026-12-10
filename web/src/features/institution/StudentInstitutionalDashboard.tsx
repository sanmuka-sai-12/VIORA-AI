import { useCallback, useEffect, useState } from "react";
import {
  normalizeApiError,
  type AssignedOfferingSummary,
  type AssignedSectionSummary,
  type ClassroomAnnouncementSummary,
  type NormalizedApiError,
  type SourceSummary,
  type StudentProfileSummary,
} from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import type { AppRouteId } from "../../auth/routeGuard";
import { ErrorState, LoadingSpinner } from "../../components/common/FeedbackStates";
import { StatusBadge, ThemeToggleButton } from "../../components/common/UiPrimitives";
import {
  InstitutionIcon,
  LibraryIcon,
  StudioSparkIcon,
} from "../../components/learning/LearningIcons";
import { useTenant } from "../../tenant/TenantContext";
import { useActionFeedback } from "../common/useActionFeedback";
import { writeClassroomMaterialHandoff } from "../learning/learningSessionState";
import { StudentPerformancePanel } from "../classroom/PerformanceDashboards";

type DashboardTab =
  | "overview"
  | "subjects"
  | "materials"
  | "announcements"
  | "performance"
  | "profile";

interface ClassroomMaterialItem extends SourceSummary {
  classroomName: string;
  sectionName: string;
}

interface ClassroomAnnouncementItem extends ClassroomAnnouncementSummary {
  classroomName: string;
  sectionName: string;
}

export function StudentInstitutionalDashboard({
  onNavigate,
  onOpenClassroom,
  onLogout,
  authBusy = false,
}: {
  onNavigate: (route: AppRouteId) => void;
  onOpenClassroom?: (offeringId: string) => void;
  onLogout?: () => void;
  authBusy?: boolean;
}) {
  const { apiClient, controller: authController, snapshot: auth } = useAuth();
  const { snapshot: tenant, controller: tenantController } = useTenant();
  const feedback = useActionFeedback();

  const selected = tenant.selectedInstitution;
  const tenantId = selected?.tenant_id ?? null;
  const userId = auth.user?.user_id;

  const [tab, setTab] = useState<DashboardTab>("overview");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<NormalizedApiError | null>(null);

  const [profile, setProfile] = useState<StudentProfileSummary | null>(null);
  const [offerings, setOfferings] = useState<AssignedOfferingSummary[]>([]);
  const [homeroomSection, setHomeroomSection] =
    useState<AssignedSectionSummary | null>(null);
  const [homeroomTeachers, setHomeroomTeachers] = useState<string[]>([]);
  const [materials, setMaterials] = useState<ClassroomMaterialItem[]>([]);
  const [announcements, setAnnouncements] = useState<ClassroomAnnouncementItem[]>(
    [],
  );
  const [subjectFilter, setSubjectFilter] = useState("all");
  const [importingId, setImportingId] = useState<string | null>(null);

  const loadDashboard = useCallback(async () => {
    if (!tenantId || !userId) return;
    setLoading(true);
    setError(null);
    try {
      const [clsRes, profRes] = await Promise.all([
        authController.runWithFreshToken(() =>
          apiClient.GET("/api/v1/tenants/{tenant_id}/my-classrooms", {
            params: { path: { tenant_id: tenantId } },
          }),
        ),
        authController.runWithFreshToken(() =>
          apiClient.GET("/api/v1/tenants/{tenant_id}/students/{user_id}", {
            params: { path: { tenant_id: tenantId, user_id: userId } },
          }),
        ),
      ]);

      if (!clsRes.data) {
        setError(
          normalizeApiError(
            clsRes.error,
            clsRes.response.status,
            "Unable to load your institutional workspace.",
          ),
        );
        return;
      }

      const enrolled = clsRes.data.enrolled_offerings;
      setOfferings(enrolled);
      setHomeroomSection(clsRes.data.homeroom_section ?? null);
      setHomeroomTeachers([...(clsRes.data.homeroom_teacher_names ?? [])]);
      if (profRes.data) {
        setProfile(profRes.data);
      }

      if (enrolled.length === 0) {
        setMaterials([]);
        setAnnouncements([]);
        return;
      }

      const perOffering = await Promise.all(
        enrolled.map(async (off) => {
          const [matRes, annRes] = await Promise.all([
            authController.runWithFreshToken(() =>
              apiClient.GET(
                "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/sources",
                {
                  params: {
                    path: { tenant_id: tenantId, offering_id: off.offering_id },
                    query: { limit: 100 },
                  },
                },
              ),
            ),
            authController.runWithFreshToken(() =>
              apiClient.GET(
                "/api/v1/tenants/{tenant_id}/offerings/{offering_id}/announcements",
                {
                  params: {
                    path: { tenant_id: tenantId, offering_id: off.offering_id },
                    query: { limit: 50 },
                  },
                },
              ),
            ),
          ]);
          const mats: ClassroomMaterialItem[] = (matRes.data?.items ?? [])
            .filter(
              (m) =>
                m.origin_kind === "teacher_resource" &&
                m.visibility === "offering_published" &&
                m.lifecycle_state === "active",
            )
            .map((m) => ({
              ...m,
              classroomName: off.offering_name,
              sectionName: off.section_name,
            }));
          const anns: ClassroomAnnouncementItem[] = (
            annRes.data?.items ?? []
          ).map((a) => ({
            ...a,
            classroomName: off.offering_name,
            sectionName: off.section_name,
          }));
          return { mats, anns };
        }),
      );

      const allMats = perOffering
        .flatMap((x) => x.mats)
        .sort((a, b) =>
          (b.updated_at ?? b.created_at ?? "").localeCompare(
            a.updated_at ?? a.created_at ?? "",
          ),
        );
      const allAnns = perOffering
        .flatMap((x) => x.anns)
        .sort((a, b) => {
          if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;
          return b.created_at.localeCompare(a.created_at);
        });
      setMaterials(allMats);
      setAnnouncements(allAnns);
    } finally {
      setLoading(false);
    }
  }, [apiClient, authController, tenantId, userId]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  const handleDownload = async (material: ClassroomMaterialItem) => {
    if (!tenantId) return;
    const res = await authController.runWithFreshToken(() =>
      apiClient.GET("/api/v1/tenants/{tenant_id}/sources/{source_id}/download", {
        params: { path: { tenant_id: tenantId, source_id: material.source_id } },
        parseAs: "blob",
      }),
    );
    if (!res.response.ok || !res.data) {
      feedback.setValidationError("Unable to open this study material.");
      return;
    }
    const url = URL.createObjectURL(res.data as Blob);
    window.open(url, "_blank", "noopener,noreferrer");
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  };

  const handleLearnWithViora = async (material: ClassroomMaterialItem) => {
    if (!tenantId || !userId) return;
    setImportingId(material.source_id);
    try {
      const res = await authController.runWithFreshToken(() =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/learning/sources/{source_id}/import",
          {
            params: {
              path: { tenant_id: tenantId, source_id: material.source_id },
            },
          },
        ),
      );
      if (res.data) {
        writeClassroomMaterialHandoff(userId, tenantId, {
          attachment: res.data,
          classroomTitle: material.classroomName,
        });
        onNavigate("student-learning");
      } else {
        const err = normalizeApiError(
          res.error,
          res.response.status,
          "Unable to open material in Personal Learning.",
        );
        feedback.setValidationError(err.message);
      }
    } finally {
      setImportingId(null);
    }
  };

  const openSubjectClassroom = (offeringId: string) => {
    if (onOpenClassroom) {
      onOpenClassroom(offeringId);
    } else {
      onNavigate("student-classrooms");
    }
  };

  if (!selected || !tenantId) return null;

  const filteredMaterials =
    subjectFilter === "all"
      ? materials
      : materials.filter((m) => m.offering_id === subjectFilter);

  const sectionLabel =
    profile?.section_name ?? homeroomSection?.section_name ?? "Unassigned";
  const semesterLabel =
    [
      profile?.academic_year_name ?? homeroomSection?.academic_year_name,
      profile?.semester_name ?? homeroomSection?.semester_name,
    ]
      .filter(Boolean)
      .join(" · ") || "—";
  const homeroomTeacherLabel =
    homeroomTeachers.length > 0 ? homeroomTeachers.join(", ") : "Unassigned";

  return (
    <div className="viora-stu-shell">
      <header className="viora-stu-header">
        <div className="viora-stu-brand">
          <div className="viora-stu-brand-icon" aria-hidden="true">
            <InstitutionIcon />
          </div>
          <div>
            <div className="viora-stu-brand-title">{selected.name}</div>
            <div className="viora-stu-brand-meta">
              {profile?.display_name ?? auth.user?.display_name ?? "Student"}
              {profile?.roll_number ? ` · Roll ${profile.roll_number}` : ""}
              {sectionLabel !== "Unassigned" ? ` · Section ${sectionLabel}` : ""}
            </div>
          </div>
        </div>

        <div className="viora-row" style={{ gap: "0.55rem", flexWrap: "wrap" }}>
          <ThemeToggleButton compact />
          {tenant.institutions.length > 1 && (
            <select
              className="viora-select viora-select-inline"
              aria-label="Switch institution"
              value={tenantId}
              onChange={(e) => tenantController.selectInstitution(e.target.value)}
            >
              {tenant.institutions.map((inst) => (
                <option key={inst.tenant_id} value={inst.tenant_id}>
                  {inst.name}
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            className="viora-btn viora-btn-primary"
            onClick={() => onNavigate("student-learning")}
          >
            <StudioSparkIcon style={{ width: "16px", height: "16px" }} />
            Personal Learning
          </button>
          <button
            type="button"
            className="viora-btn"
            onClick={() => onNavigate("account-password")}
          >
            Account
          </button>
          {onLogout && (
            <button
              type="button"
              className="viora-btn"
              onClick={onLogout}
              disabled={authBusy}
            >
              Sign out
            </button>
          )}
        </div>
      </header>

      <main className="viora-stu-main viora-stack">
        <div className="viora-stu-tabs" role="tablist" aria-label="Student institutional workspace sections">
          {(
            [
              { id: "overview", label: "Overview" },
              { id: "subjects", label: `My Subjects (${offerings.length})` },
              { id: "materials", label: `Study Materials (${materials.length})` },
              { id: "announcements", label: `Announcements (${announcements.length})` },
              { id: "performance", label: "Performance" },
              { id: "profile", label: "My Profile" },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              onClick={() => setTab(item.id)}
              className={`viora-pill-tab${tab === item.id ? " is-active" : ""}`}
            >
              {item.label}
            </button>
          ))}
        </div>

        {feedback.alerts}

        {loading && <LoadingSpinner message="Loading your institutional dashboard..." />}
        {!loading && error && (
          <ErrorState
            title="Could not load student dashboard"
            message={error.message}
            onRetry={() => void loadDashboard()}
          />
        )}

        {!loading && !error && tab === "overview" && (
          <div className="viora-stack">
            <section className="viora-card">
              <div className="viora-grid-3">
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Roll Number</div>
                  <strong className="viora-stat-value">
                    {profile?.roll_number ?? "Not assigned"}
                  </strong>
                </div>
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Department &amp; Section</div>
                  <strong className="viora-stat-value">
                    {[profile?.department_name ?? homeroomSection?.department_name, sectionLabel]
                      .filter(Boolean)
                      .join(" · ")}
                  </strong>
                </div>
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Academic Term</div>
                  <strong className="viora-stat-value">{semesterLabel}</strong>
                </div>
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Assigned Homeroom Teacher</div>
                  <strong className="viora-stat-value">{homeroomTeacherLabel}</strong>
                </div>
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Enrolled Subjects</div>
                  <strong className="viora-stat-value">{offerings.length}</strong>
                </div>
                <div className="viora-stat-cell">
                  <div className="viora-stat-label">Published Study Materials</div>
                  <strong className="viora-stat-value">{materials.length}</strong>
                </div>
              </div>
            </section>

            <section className="viora-card viora-stack">
              <div className="viora-card-header" style={{ marginBottom: 0 }}>
                <h2 className="viora-section-heading">Enrolled Subjects</h2>
                <button
                  type="button"
                  className="viora-btn viora-btn-sm"
                  onClick={() => setTab("subjects")}
                >
                  View All
                </button>
              </div>
              {offerings.length === 0 ? (
                <p className="viora-field-hint" style={{ margin: 0 }}>
                  You are not enrolled in any subject offerings yet.
                </p>
              ) : (
                <div className="viora-grid-3">
                  {offerings.map((off) => (
                    <div key={off.offering_id} className="viora-stu-subject-card">
                      <div>
                        <strong className="viora-stu-subject-title">
                          {off.subject_name}
                        </strong>
                        <div className="viora-stu-subject-sub">
                          Section {off.section_name} · {off.semester_name}
                        </div>
                        <div className="viora-field-hint" style={{ marginTop: "0.25rem" }}>
                          Faculty:{" "}
                          {off.teacher_names && off.teacher_names.length > 0
                            ? off.teacher_names.join(", ")
                            : "Unassigned"}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm viora-btn-primary"
                        onClick={() => openSubjectClassroom(off.offering_id)}
                      >
                        <LibraryIcon style={{ width: "14px", height: "14px" }} />
                        Open Classroom
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <div className="viora-grid-2">
              <section className="viora-card viora-stack">
                <div className="viora-card-header" style={{ marginBottom: 0 }}>
                  <h2 className="viora-section-heading">Recent Announcements</h2>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => setTab("announcements")}
                  >
                    All Announcements
                  </button>
                </div>
                {announcements.length === 0 ? (
                  <p className="viora-field-hint" style={{ margin: 0 }}>
                    No recent announcements.
                  </p>
                ) : (
                  announcements.slice(0, 4).map((a) => (
                    <div key={a.id} className="viora-list-row">
                      <div className="viora-row" style={{ gap: "0.4rem" }}>
                        <strong>{a.title}</strong>
                        {a.pinned && <StatusBadge tone="brand">Pinned</StatusBadge>}
                      </div>
                      <div className="viora-field-hint">
                        {a.classroomName} · {a.author_name}
                      </div>
                      <div className="viora-list-body">{a.body}</div>
                    </div>
                  ))
                )}
              </section>

              <section className="viora-card viora-stack">
                <div className="viora-card-header" style={{ marginBottom: 0 }}>
                  <h2 className="viora-section-heading">Recent Published Materials</h2>
                  <button
                    type="button"
                    className="viora-btn viora-btn-sm"
                    onClick={() => setTab("materials")}
                  >
                    All Materials
                  </button>
                </div>
                {materials.length === 0 ? (
                  <p className="viora-field-hint" style={{ margin: 0 }}>
                    No published study materials yet.
                  </p>
                ) : (
                  materials.slice(0, 4).map((m) => (
                    <div key={m.source_id} className="viora-list-row is-split">
                      <div style={{ minWidth: 0 }}>
                        <strong>{m.title}</strong>
                        <div className="viora-field-hint">
                          {[m.classroomName, m.folder_label].filter(Boolean).join(" · ")}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm viora-btn-primary"
                        disabled={importingId === m.source_id}
                        onClick={() => void handleLearnWithViora(m)}
                      >
                        {importingId === m.source_id
                          ? "Opening..."
                          : "Learn with VIORA AI"}
                      </button>
                    </div>
                  ))
                )}
              </section>
            </div>
          </div>
        )}

        {!loading && !error && tab === "subjects" && (
          <section className="viora-card viora-stack">
            <h2 className="viora-section-heading">My Enrolled Subjects</h2>
            {offerings.length === 0 ? (
              <p className="viora-field-hint" style={{ margin: 0 }}>
                No active subject enrolments found.
              </p>
            ) : (
              <div className="viora-grid-3">
                {offerings.map((off) => (
                  <div key={off.offering_id} className="viora-stu-subject-card">
                    <div className="viora-stack" style={{ gap: "0.3rem" }}>
                      <strong className="viora-stu-subject-title" style={{ fontSize: "1rem" }}>
                        {off.offering_name}
                      </strong>
                      <div className="viora-stu-subject-sub">
                        {off.subject_name} · Section {off.section_name}
                      </div>
                      <div className="viora-field-hint">
                        {off.academic_year_name} · {off.semester_name}
                      </div>
                      <div className="viora-stu-subject-faculty">
                        <strong>Faculty:</strong>{" "}
                        {off.teacher_names && off.teacher_names.length > 0
                          ? off.teacher_names.join(", ")
                          : "Unassigned"}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm viora-btn-primary"
                      onClick={() => openSubjectClassroom(off.offering_id)}
                    >
                      <LibraryIcon style={{ width: "14px", height: "14px" }} />
                      Open Classroom
                    </button>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {!loading && !error && tab === "materials" && (
          <section className="viora-card viora-stack">
            <div className="viora-card-header" style={{ marginBottom: 0 }}>
              <h2 className="viora-section-heading">
                Published Study Materials ({filteredMaterials.length})
              </h2>
              <select
                className="viora-select viora-select-inline"
                aria-label="Filter materials by subject"
                value={subjectFilter}
                onChange={(e) => setSubjectFilter(e.target.value)}
              >
                <option value="all">All subjects</option>
                {offerings.map((o) => (
                  <option key={o.offering_id} value={o.offering_id}>
                    {o.offering_name}
                  </option>
                ))}
              </select>
            </div>
            {filteredMaterials.length === 0 ? (
              <p className="viora-field-hint" style={{ margin: 0 }}>
                No published study materials match this filter.
              </p>
            ) : (
              <div className="viora-stack" style={{ gap: "0.65rem" }}>
                {filteredMaterials.map((m) => (
                  <div key={m.source_id} className="viora-subpanel-row">
                    <div>
                      <strong>{m.title}</strong>
                      <div className="viora-field-hint">
                        {[m.classroomName, m.folder_label, m.latest_input_format]
                          .filter(Boolean)
                          .join(" · ")}
                      </div>
                    </div>
                    <div className="viora-row">
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm"
                        onClick={() => void handleDownload(m)}
                      >
                        View / Download
                      </button>
                      <button
                        type="button"
                        className="viora-btn viora-btn-sm viora-btn-primary"
                        disabled={importingId === m.source_id}
                        onClick={() => void handleLearnWithViora(m)}
                      >
                        {importingId === m.source_id
                          ? "Opening..."
                          : "Learn with VIORA AI"}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {!loading && !error && tab === "announcements" && (
          <section className="viora-card viora-stack">
            <h2 className="viora-section-heading">
              Classroom Announcements ({announcements.length})
            </h2>
            {announcements.length === 0 ? (
              <p className="viora-field-hint" style={{ margin: 0 }}>
                No announcements have been posted in your classrooms yet.
              </p>
            ) : (
              <div className="viora-stack" style={{ gap: "0.75rem" }}>
                {announcements.map((a) => (
                  <div key={a.id} className="viora-subpanel-card">
                    <div className="viora-row" style={{ justifyContent: "space-between" }}>
                      <div className="viora-row" style={{ gap: "0.5rem" }}>
                        <strong>{a.title}</strong>
                        {a.pinned && <StatusBadge tone="brand">Pinned</StatusBadge>}
                      </div>
                      <span className="viora-field-hint">
                        {a.classroomName} · {a.author_name} ·{" "}
                        {new Date(a.created_at).toLocaleString()}
                      </span>
                    </div>
                    <p className="viora-list-body" style={{ margin: "0.55rem 0 0", whiteSpace: "pre-wrap" }}>
                      {a.body}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {!loading && !error && tab === "performance" && tenantId && (
          <StudentPerformancePanel tenantId={tenantId} />
        )}

        {!loading && !error && tab === "profile" && (
          <section className="viora-card viora-stack">
            <h2 className="viora-section-heading">My Academic Profile</h2>
            <div className="viora-grid-2">
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Full Name</div>
                <strong>{profile?.display_name ?? auth.user?.display_name ?? "—"}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Login Email</div>
                <strong>{profile?.email ?? "—"}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Roll Number</div>
                <strong>{profile?.roll_number ?? "—"}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Department</div>
                <strong>
                  {profile?.department_name ?? homeroomSection?.department_name ?? "—"}
                </strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Academic Year &amp; Semester</div>
                <strong>{semesterLabel}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Section</div>
                <strong>{sectionLabel}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Homeroom Teacher</div>
                <strong>{homeroomTeacherLabel}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Phone</div>
                <strong>{profile?.phone ?? "—"}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Contact Email</div>
                <strong>{profile?.contact_email ?? "—"}</strong>
              </div>
              <div className="viora-stat-cell">
                <div className="viora-stat-label">Guardian Contact</div>
                <strong>{profile?.guardian_contact ?? "—"}</strong>
              </div>
            </div>
          </section>
        )}
      </main>
    </div>
  );
}
