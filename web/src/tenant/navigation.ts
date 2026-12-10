import type { InstitutionRole } from "../api/client";
import type { AppRouteId } from "../auth/routeGuard";

export interface RoleFlags {
  isOwner: boolean;
  isAdmin: boolean;
  isDepartmentHead: boolean;
  isClassCoordinator: boolean;
  isSubjectTeacher: boolean;
  isStudent: boolean;
  isGuardian: boolean;
}

export interface NavItemDescriptor {
  id: AppRouteId;
  label: string;
  section: "learning" | "department" | "teaching" | "college" | "institution" | "account";
  route: AppRouteId;
}

export const ALL_INSTITUTION_ROLES: readonly InstitutionRole[] = [
  "institution_owner",
  "institution_admin",
  "department_head",
  "class_coordinator",
  "subject_teacher",
  "student",
  "guardian",
];

export const FACULTY_ROLES: readonly InstitutionRole[] = [
  "department_head",
  "class_coordinator",
  "subject_teacher",
];

export const ROLE_LABELS: Record<InstitutionRole, string> = {
  institution_owner: "College Head (Owner)",
  institution_admin: "College Head (Admin)",
  department_head: "Department Head",
  class_coordinator: "Class Coordinator",
  subject_teacher: "Subject Teacher",
  student: "Student",
  guardian: "Guardian",
};

export function deriveRoleFlags(roles: readonly string[]): RoleFlags {
  const roleSet = new Set(roles);
  const isOwner = roleSet.has("institution_owner");
  const isAdmin = isOwner || roleSet.has("institution_admin");
  return {
    isOwner,
    isAdmin,
    isDepartmentHead: roleSet.has("department_head"),
    isClassCoordinator: roleSet.has("class_coordinator"),
    isSubjectTeacher: roleSet.has("subject_teacher"),
    isStudent: roleSet.has("student"),
    isGuardian: roleSet.has("guardian"),
  };
}

export interface AssignedResponsibilitiesFlags {
  hasHomeroom: boolean;
  hasTeachingSubjects: boolean;
  hasHeadedDepartments?: boolean;
}

/**
 * Resolves the default landing workspace for the user's active institution roles.
 */
export function defaultRouteForRoles(
  roles: readonly string[],
  hasSelectedInstitution: boolean,
  responsibilities?: AssignedResponsibilitiesFlags,
): AppRouteId {
  if (!hasSelectedInstitution) {
    return "institution";
  }
  const flags = deriveRoleFlags(roles);
  const showTeaching =
    flags.isSubjectTeacher && (responsibilities ? responsibilities.hasTeachingSubjects : true);
  const showHomeroom =
    flags.isClassCoordinator && (responsibilities ? responsibilities.hasHomeroom : true);
  const showDepartment =
    !flags.isAdmin &&
    flags.isDepartmentHead &&
    (responsibilities?.hasHeadedDepartments ?? true);

  if (flags.isAdmin) {
    return "head-students";
  }
  if (showDepartment) {
    return "teacher-department";
  }
  if (showTeaching) {
    return "teacher-subjects";
  }
  if (showHomeroom) {
    return "teacher-class";
  }
  if (flags.isStudent) {
    return "student-learning";
  }
  if (flags.isGuardian) {
    return "guardians";
  }
  return "institution";
}

/**
 * Redirects away from responsibility-gated teaching routes when loaded responsibilities
 * show the user holds no assigned homeroom or teaching offerings.
 */
export function resolveRouteForResponsibilities(
  route: AppRouteId,
  roles: readonly string[],
  hasSelectedInstitution: boolean,
  responsibilities?: AssignedResponsibilitiesFlags,
): AppRouteId {
  if (!hasSelectedInstitution || !responsibilities) {
    return route;
  }
  const flags = deriveRoleFlags(roles);
  if (
    route === "teacher-class" &&
    !flags.isAdmin &&
    flags.isClassCoordinator &&
    !responsibilities.hasHomeroom
  ) {
    return defaultRouteForRoles(roles, hasSelectedInstitution, responsibilities);
  }
  if (
    route === "teacher-subjects" &&
    !flags.isAdmin &&
    flags.isSubjectTeacher &&
    !responsibilities.hasTeachingSubjects
  ) {
    return defaultRouteForRoles(roles, hasSelectedInstitution, responsibilities);
  }
  if (
    (route === "teacher-department" ||
      route === "hod-faculty" ||
      route === "hod-students" ||
      route === "hod-academics" ||
      route === "hod-subjects" ||
      route === "hod-performance" ||
      route === "hod-materials" ||
      route === "hod-announcements") &&
    !flags.isAdmin &&
    flags.isDepartmentHead &&
    responsibilities.hasHeadedDepartments === false
  ) {
    return defaultRouteForRoles(roles, hasSelectedInstitution, responsibilities);
  }
  return route;
}

/**
 * Checks whether the current actor roles permit navigating to the requested route.
 */
export function canAccessRoute(
  route: AppRouteId,
  roles: readonly string[],
  hasSelectedInstitution: boolean,
  responsibilities?: AssignedResponsibilitiesFlags,
): boolean {
  if (
    route === "root" ||
    route === "login" ||
    route === "activate" ||
    route === "health" ||
    route === "account-password" ||
    route === "institution"
  ) {
    return true;
  }
  if (!hasSelectedInstitution) {
    return false;
  }
  const flags = deriveRoleFlags(roles);
  switch (route) {
    case "head-students":
    case "head-faculty":
    case "head-academics":
    case "head-permissions":
      return flags.isAdmin;
    case "teacher-department":
    case "hod-faculty":
    case "hod-students":
    case "hod-academics":
    case "hod-subjects":
    case "hod-performance":
    case "hod-materials":
    case "hod-announcements":
      return (
        !flags.isAdmin &&
        flags.isDepartmentHead &&
        (responsibilities?.hasHeadedDepartments ?? true)
      );
    case "teacher-class":
      return (
        flags.isAdmin ||
        (flags.isClassCoordinator && (responsibilities?.hasHomeroom ?? true))
      );
    case "teacher-subjects":
      return (
        flags.isAdmin ||
        (flags.isSubjectTeacher && (responsibilities?.hasTeachingSubjects ?? true))
      );
    case "student-learning":
    case "student-classrooms":
      return flags.isStudent;
    case "guardians":
      return flags.isGuardian;
  }
}

/**
 * Computes role-specific navigation items from institution discovery roles.
 * Returned roles are navigation hints only; backend policy and RLS remain authoritative.
 */
export function buildNavigationItems(
  roles: readonly string[],
  hasSelectedInstitution: boolean,
  responsibilities?: AssignedResponsibilitiesFlags,
): NavItemDescriptor[] {
  const flags = deriveRoleFlags(roles);
  const items: NavItemDescriptor[] = [];

  if (!hasSelectedInstitution) {
    items.push({
      id: "institution",
      label: "Select Institution",
      section: "institution",
      route: "institution",
    });
    items.push({
      id: "account-password",
      label: "Account & Security",
      section: "account",
      route: "account-password",
    });
    return items;
  }

  if (flags.isAdmin) {
    items.push(
      {
        id: "head-students",
        label: "Students",
        section: "college",
        route: "head-students",
      },
      {
        id: "head-faculty",
        label: "Faculty",
        section: "college",
        route: "head-faculty",
      },
      {
        id: "head-academics",
        label: "Academic Structure",
        section: "college",
        route: "head-academics",
      },
      {
        id: "head-permissions",
        label: "Permissions",
        section: "college",
        route: "head-permissions",
      },
    );
  }

  const showHomeroom =
    flags.isClassCoordinator && (responsibilities ? responsibilities.hasHomeroom : true);
  const showTeaching =
    flags.isSubjectTeacher && (responsibilities ? responsibilities.hasTeachingSubjects : true);

  if (showHomeroom) {
    items.push({
      id: "teacher-class",
      label: "My Class",
      section: "teaching",
      route: "teacher-class",
    });
  }

  if (showTeaching) {
    items.push({
      id: "teacher-subjects",
      label: "My Teaching Subjects",
      section: "teaching",
      route: "teacher-subjects",
    });
  }

  const showDepartment =
    !flags.isAdmin &&
    flags.isDepartmentHead &&
    (responsibilities?.hasHeadedDepartments ?? true);

  if (showDepartment) {
    items.push(
      {
        id: "teacher-department",
        label: "Department Overview",
        section: "department",
        route: "teacher-department",
      },
      {
        id: "hod-faculty",
        label: "Faculty",
        section: "department",
        route: "hod-faculty",
      },
      {
        id: "hod-students",
        label: "Students",
        section: "department",
        route: "hod-students",
      },
      {
        id: "hod-academics",
        label: "Academic Structure",
        section: "department",
        route: "hod-academics",
      },
      {
        id: "hod-subjects",
        label: "Subjects & Classrooms",
        section: "department",
        route: "hod-subjects",
      },
      {
        id: "hod-performance",
        label: "Performance",
        section: "department",
        route: "hod-performance",
      },
      {
        id: "hod-materials",
        label: "Study Materials",
        section: "department",
        route: "hod-materials",
      },
      {
        id: "hod-announcements",
        label: "Announcements",
        section: "department",
        route: "hod-announcements",
      },
    );
  }

  if (flags.isStudent) {
    items.push({
      id: "student-learning",
      label: "Personal Learning",
      section: "learning",
      route: "student-learning",
    });
    items.push({
      id: "student-classrooms",
      label: "My Classrooms",
      section: "learning",
      route: "student-classrooms",
    });
    items.push({
      id: "institution",
      label: "My Institution",
      section: "institution",
      route: "institution",
    });
  }

  if (
    flags.isGuardian &&
    !flags.isAdmin &&
    !flags.isStudent &&
    !flags.isSubjectTeacher &&
    !flags.isClassCoordinator &&
    !flags.isDepartmentHead
  ) {
    items.push({
      id: "guardians",
      label: "Linked Students",
      section: "institution",
      route: "guardians",
    });
  }

  if (
    !flags.isAdmin &&
    !flags.isStudent &&
    !flags.isSubjectTeacher &&
    !flags.isClassCoordinator &&
    !flags.isDepartmentHead &&
    !flags.isGuardian
  ) {
    items.push({
      id: "institution",
      label: "My Institution",
      section: "institution",
      route: "institution",
    });
  }

  items.push({
    id: "account-password",
    label: "Account & Security",
    section: "account",
    route: "account-password",
  });

  return items;
}
