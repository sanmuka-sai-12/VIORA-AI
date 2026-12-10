import { useCallback, useEffect, useState } from "react";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import {
  evaluateRouteAccess,
  pathnameForRoute,
  routeFromPathname,
  type AppRouteId,
} from "./auth/routeGuard";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { LoadingSpinner } from "./components/common/FeedbackStates";
import { AlertBanner } from "./components/common/UiPrimitives";
import { AppShell } from "./components/layout/AppShell";
import {
  AcademicStructurePage,
  academicTabFromPathname,
  type AcademicTabId,
} from "./features/college/AcademicStructurePage";
import { CollegeFacultyPage } from "./features/college/CollegeFacultyPage";
import { CollegePermissionsPage } from "./features/college/CollegePermissionsPage";
import { CollegeStudentsPage } from "./features/college/CollegeStudentsPage";
import { ActivationPage } from "./features/auth/ActivationPage";
import {
  clearUrlFragmentAndQuery,
  extractInvitationTokenHashFromHref,
} from "./features/auth/activationHelpers";
import { LoginPage } from "./features/auth/LoginPage";
import { PasswordChangePage } from "./features/auth/PasswordChangePage";
import { GuardiansPage } from "./features/guardians/GuardiansPage";
import { SystemHealthDashboard } from "./features/health/SystemHealthDashboard";
import { InstitutionOverviewPage } from "./features/institution/InstitutionOverviewPage";
import { StudentInstitutionalDashboard } from "./features/institution/StudentInstitutionalDashboard";
import { ClassroomPage } from "./features/classroom/ClassroomPage";
import { StudentLearningPage } from "./features/learning/StudentLearningPage";
import { clearAllLearningSessionHints } from "./features/learning/learningSessionState";
import { TeacherClassPage } from "./features/teaching/TeacherClassPage";
import {
  DepartmentAcademicStructurePage,
  DepartmentAnnouncementsPage,
  DepartmentMaterialsPage,
  DepartmentOverviewPage,
  DepartmentPerformancePage,
  DepartmentSubjectsClassroomsPage,
} from "./features/teaching/DepartmentWorkspacePages";
import { TeacherSubjectsPage } from "./features/teaching/TeacherSubjectsPage";
import {
  canAccessRoute,
  defaultRouteForRoles,
  deriveRoleFlags,
  resolveRouteForResponsibilities,
  type AssignedResponsibilitiesFlags,
} from "./tenant/navigation";
import { TenantProvider, useTenant } from "./tenant/TenantContext";
import { ThemeProvider } from "./theme/ThemeContext";

function initialMembershipInviteToken(): string | null {
  const url = new URL(window.location.href);
  const queryToken = url.searchParams.get("invite");
  const token =
    queryToken ?? new URLSearchParams(url.hash.slice(1)).get("invite");
  if (queryToken) {
    url.searchParams.delete("invite");
    url.hash = `invite=${encodeURIComponent(queryToken)}`;
    window.history.replaceState({}, "", url.toString());
  }
  return token;
}

function PortalRouter() {
  const { apiClient, snapshot: auth, controller: authController } = useAuth();
  const { snapshot: tenant, controller: tenantController } = useTenant();

  const [requestedRoute, setRequestedRoute] = useState<AppRouteId>(() =>
    routeFromPathname(window.location.pathname),
  );
  const [academicTab, setAcademicTab] = useState<AcademicTabId>(() =>
    academicTabFromPathname(window.location.pathname),
  );
  const [authBusy, setAuthBusy] = useState(false);
  const [membershipInviteToken, setMembershipInviteToken] = useState<string | null>(
    initialMembershipInviteToken,
  );
  const [activationTokenHash, setActivationTokenHash] = useState<string>(() => {
    if (typeof window === "undefined") return "";
    if (routeFromPathname(window.location.pathname) !== "activate") return "";
    return extractInvitationTokenHashFromHref(window.location.href);
  });
  const [inviteAccepting, setInviteAccepting] = useState(false);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [selectedClassroomId, setSelectedClassroomId] = useState<string | undefined>(
    undefined,
  );
  const [selectedHodSubjectId, setSelectedHodSubjectId] = useState<string | undefined>(
    undefined,
  );
  const [selectedHodOfferingId, setSelectedHodOfferingId] = useState<string | undefined>(
    undefined,
  );
  const [responsibilities, setResponsibilities] = useState<
    AssignedResponsibilitiesFlags | undefined
  >(undefined);

  const selectedTenantId = tenant.selectedTenantId;
  const selectedRoles = tenant.selectedInstitution?.roles ?? [];
  const roleFlags = deriveRoleFlags(selectedRoles);
  const isPureStudent =
    roleFlags.isStudent &&
    !roleFlags.isAdmin &&
    !roleFlags.isSubjectTeacher &&
    !roleFlags.isClassCoordinator &&
    !roleFlags.isDepartmentHead;
  const mayHaveTeachingResponsibilities =
    selectedRoles.includes("class_coordinator") ||
    selectedRoles.includes("subject_teacher") ||
    selectedRoles.includes("department_head");

  useEffect(() => {
    setResponsibilities(undefined);
    if (
      auth.status !== "authenticated" ||
      !selectedTenantId ||
      !mayHaveTeachingResponsibilities
    ) {
      return;
    }
    let cancelled = false;
    void authController
      .runWithFreshToken(() =>
        apiClient.GET(
          "/api/v1/tenants/{tenant_id}/my-responsibilities",
          { params: { path: { tenant_id: selectedTenantId } } },
        ),
      )
      .then((res) => {
        if (!cancelled && res.data) {
          setResponsibilities({
            hasHomeroom: res.data.homeroom_sections.length > 0,
            hasTeachingSubjects: res.data.teaching_offerings.length > 0,
            hasHeadedDepartments: (res.data.headed_departments?.length ?? 0) > 0,
          });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setResponsibilities(undefined);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [auth.status, authController, mayHaveTeachingResponsibilities, selectedTenantId]);

  const navigate = useCallback((nextRoute: AppRouteId) => {
    setRequestedRoute(nextRoute);
    const nextPath = pathnameForRoute(nextRoute);
    if (window.location.pathname !== nextPath) {
      window.history.pushState({ route: nextRoute }, "", nextPath);
    }
  }, []);

  useEffect(() => {
    const syncActivationHash = () => {
      const nextRoute = routeFromPathname(window.location.pathname);
      setRequestedRoute(nextRoute);
      setAcademicTab(academicTabFromPathname(window.location.pathname));
      if (nextRoute === "activate") {
        const nextHash = extractInvitationTokenHashFromHref(window.location.href);
        if (nextHash) {
          setActivationTokenHash(nextHash);
        }
        clearUrlFragmentAndQuery(window);
      }
    };
    window.addEventListener("popstate", syncActivationHash);
    window.addEventListener("hashchange", syncActivationHash);
    return () => {
      window.removeEventListener("popstate", syncActivationHash);
      window.removeEventListener("hashchange", syncActivationHash);
    };
  }, []);

  useEffect(() => {
    if (requestedRoute === "activate" && typeof window !== "undefined") {
      clearUrlFragmentAndQuery(window);
    }
  }, [requestedRoute]);

  const defaultRoute = defaultRouteForRoles(
    tenant.selectedInstitution?.roles ?? [],
    tenant.selectedInstitution !== null,
    responsibilities,
  );

  const effectiveRequestedRoute = resolveRouteForResponsibilities(
    requestedRoute,
    selectedRoles,
    tenant.selectedInstitution !== null,
    responsibilities,
  );

  const routeAllowed = canAccessRoute(
    effectiveRequestedRoute,
    selectedRoles,
    tenant.selectedInstitution !== null,
    responsibilities,
  );

  const decision = evaluateRouteAccess({
    authStatus: auth.status,
    requestedRoute: effectiveRequestedRoute,
    hasSelectedInstitution: tenant.selectedInstitution !== null,
    tenantStatus: tenant.status,
    defaultRoute,
    routeAllowed,
  });

  useEffect(() => {
    if (decision.reason === "initializing") {
      return;
    }
    if (decision.reason === "require_auth" && requestedRoute !== "login") {
      setRequestedRoute("login");
    }
    const targetPath = pathnameForRoute(decision.effectiveRoute);
    if (window.location.pathname !== targetPath) {
      window.history.replaceState(
        { route: decision.effectiveRoute },
        "",
        targetPath,
      );
    }
  }, [decision.effectiveRoute, decision.reason, requestedRoute]);

  const handleLogout = async () => {
    setAuthBusy(true);
    setResponsibilities(undefined);
    setSelectedClassroomId(undefined);
    setSelectedHodSubjectId(undefined);
    setSelectedHodOfferingId(undefined);
    clearAllLearningSessionHints();
    tenantController.clear();
    await authController.logout();
    setAuthBusy(false);
    navigate("login");
  };

  const handleAcceptMembershipInvite = async () => {
    if (!membershipInviteToken || auth.status !== "authenticated") return;
    setInviteAccepting(true);
    setInviteError(null);
    try {
      const result = await authController.acceptMembershipInvite(
        membershipInviteToken,
      );
      if (!result.ok) {
        setInviteError("Unable to accept this invitation. Sign in with the invited account and retry.");
        return;
      }
      setMembershipInviteToken(null);
      const url = new URL(window.location.href);
      url.searchParams.delete("invite");
      url.hash = "";
      window.history.replaceState({}, "", url.toString());
      await tenantController.discover();
    } catch {
      setInviteError("Unable to accept this invitation. Sign in with the invited account and retry.");
    } finally {
      setInviteAccepting(false);
    }
  };

  const membershipInviteBanner =
    auth.status === "authenticated" && membershipInviteToken ? (
      <div style={{ marginBottom: "1rem" }}>
        <AlertBanner
          tone={inviteError ? "error" : "info"}
          title="Institution invitation"
          message={inviteError ?? "Accept this institution membership as your signed-in account."}
          action={
            <button
              type="button"
              className="viora-btn viora-btn-sm"
              disabled={inviteAccepting}
              onClick={() => void handleAcceptMembershipInvite()}
            >
              {inviteAccepting ? "Accepting..." : "Accept Membership"}
            </button>
          }
        />
      </div>
    ) : null;

  const handleSelectInstitution = (tenantId: string) => {
    const inst = tenant.institutions.find((item) => item.tenant_id === tenantId);
    setResponsibilities(undefined);
    setSelectedClassroomId(undefined);
    setSelectedHodSubjectId(undefined);
    setSelectedHodOfferingId(undefined);
    if (tenantController.selectInstitution(tenantId)) {
      navigate(defaultRouteForRoles(inst?.roles ?? [], true));
    }
  };

  const workspaceKey =
    auth.status === "authenticated"
      ? `${auth.user?.user_id ?? "anon"}:${tenant.selectedTenantId ?? "none"}:${tenant.epoch}`
      : "public";

  const renderMainContent = () => {
    if (decision.reason === "initializing") {
      return <LoadingSpinner message="Restoring your workspace..." />;
    }

    const activeRoute = decision.effectiveRoute;

    if (activeRoute === "health") {
      return <SystemHealthDashboard />;
    }
    if (activeRoute === "login") {
      return <LoginPage />;
    }
    if (activeRoute === "activate") {
      return (
        <ActivationPage
          initialTokenHash={activationTokenHash}
          onClearTokenHash={() => setActivationTokenHash("")}
          onNavigateLogin={() => navigate("login")}
        />
      );
    }
    if (activeRoute === "account-password") {
      return <PasswordChangePage />;
    }
    if (activeRoute === "institution") {
      if (isPureStudent) {
        return (
          <StudentInstitutionalDashboard
            onNavigate={navigate}
            onOpenClassroom={(offeringId) => {
              setSelectedClassroomId(offeringId);
              navigate("student-classrooms");
            }}
            onLogout={() => void handleLogout()}
            authBusy={authBusy}
          />
        );
      }
      return <InstitutionOverviewPage onNavigate={navigate} />;
    }
    if (activeRoute === "student-learning") {
      return (
        <StudentLearningPage
          user={auth.user}
          institutions={tenant.institutions}
          selectedInstitution={tenant.selectedInstitution}
          onNavigate={navigate}
          onSelectInstitution={handleSelectInstitution}
          onLogout={() => void handleLogout()}
          authBusy={authBusy}
        />
      );
    }
    if (activeRoute === "student-classrooms") {
      return (
        <ClassroomPage
          mode="student"
          initialOfferingId={selectedClassroomId}
          onNavigate={navigate}
        />
      );
    }
    const openHodSubject = (subjectId: string) => {
      setSelectedHodSubjectId(subjectId);
      setSelectedHodOfferingId(undefined);
      navigate("hod-subjects");
    };
    const openHodClassroom = (offeringId: string) => {
      setSelectedHodOfferingId(offeringId);
      navigate("hod-subjects");
    };

    if (activeRoute === "teacher-class") {
      return <TeacherClassPage />;
    }
    if (activeRoute === "teacher-subjects") {
      return <TeacherSubjectsPage />;
    }
    if (activeRoute === "teacher-department") {
      return (
        <DepartmentOverviewPage
          onNavigate={navigate}
          onOpenSubject={openHodSubject}
          onOpenClassroom={openHodClassroom}
        />
      );
    }
    if (activeRoute === "hod-faculty") {
      return <CollegeFacultyPage />;
    }
    if (activeRoute === "hod-students") {
      return <CollegeStudentsPage />;
    }
    if (activeRoute === "hod-academics") {
      return (
        <DepartmentAcademicStructurePage
          onOpenSubject={openHodSubject}
          onOpenClassroom={openHodClassroom}
        />
      );
    }
    if (activeRoute === "hod-subjects") {
      return (
        <DepartmentSubjectsClassroomsPage
          initialSubjectId={selectedHodSubjectId}
          initialOfferingId={selectedHodOfferingId}
          onClearInitialSelection={() => setSelectedHodOfferingId(undefined)}
        />
      );
    }
    if (activeRoute === "hod-performance") {
      return <DepartmentPerformancePage onOpenClassroom={openHodClassroom} />;
    }
    if (activeRoute === "hod-materials") {
      return <DepartmentMaterialsPage onOpenClassroom={openHodClassroom} />;
    }
    if (activeRoute === "hod-announcements") {
      return <DepartmentAnnouncementsPage onOpenClassroom={openHodClassroom} />;
    }
    if (activeRoute === "head-students") {
      return <CollegeStudentsPage />;
    }
    if (activeRoute === "head-faculty") {
      return <CollegeFacultyPage />;
    }
    if (activeRoute === "head-academics") {
      return <AcademicStructurePage initialTab={academicTab} />;
    }
    if (activeRoute === "head-permissions") {
      return <CollegePermissionsPage />;
    }
    if (activeRoute === "guardians") {
      return <GuardiansPage />;
    }

    return <InstitutionOverviewPage onNavigate={navigate} />;
  };

  if (
    auth.status === "authenticated" &&
    decision.reason !== "initializing" &&
    (decision.effectiveRoute === "student-learning" ||
      (decision.effectiveRoute === "institution" && isPureStudent))
  ) {
    return (
      <div key={workspaceKey} className="viora-student-root">
        {auth.expiredReason && (
          <div style={{ padding: "0.75rem 1rem 0" }}>
            <AlertBanner tone="warning" message={auth.expiredReason} />
          </div>
        )}
        {membershipInviteBanner}
        {renderMainContent()}
      </div>
    );
  }

  return (
    <AppShell
      authenticated={auth.status === "authenticated"}
      user={auth.user}
      institutions={tenant.institutions}
      selectedInstitution={tenant.selectedInstitution}
      responsibilities={responsibilities}
      currentRoute={decision.effectiveRoute}
      onNavigate={navigate}
      onSelectInstitution={handleSelectInstitution}
      onLogout={() => void handleLogout()}
      authBusy={authBusy}
    >
      {auth.status === "authenticated" && auth.expiredReason && (
        <div style={{ marginBottom: "1rem" }}>
          <AlertBanner tone="warning" message={auth.expiredReason} />
        </div>
      )}
      {membershipInviteBanner}
      <div key={workspaceKey}>{renderMainContent()}</div>
    </AppShell>
  );
}

export function App() {
  return (
    <ErrorBoundary>
      <ThemeProvider>
        <AuthProvider>
          <TenantProvider>
            <PortalRouter />
          </TenantProvider>
        </AuthProvider>
      </ThemeProvider>
    </ErrorBoundary>
  );
}
