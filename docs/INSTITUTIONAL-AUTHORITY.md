# VIORA — Institutional Authority Contract (`INST-1B`)

**Baseline:** Branch `auth/integration` | AUTH-3B.2 Checkpoint `9c227b3` | Migration `0028_local_activation_policy` | Demo DB `viora_demo` (`127.0.0.1:56432`)  
**Status:** Authoritative policy contract and directory remediation (`INST-1B`), preceding HOD API expansion (`INST-1C`) and HOD workspace implementation (`INST-1D`).

---

## 1. Enforcement Architecture & Database Boundary

VIORA enforces institutional authorization across three explicit layers:

1. **Transport & Session Layer (`identity/router.py`, `security.py`):** Authenticates VIORA-issued bearer sessions (or strict Origin/CSRF cookie flows) and resolves active tenant membership and unrevoked role grants per request transaction.
2. **Application Policy & Scoped Repository Layer (`authorization/policy.py`, `institution/repository.py`):** Evaluates `(actor, action, ResourceRef)` via `Policy.permits(...)` before and after locking (`scope.recheck(...)` on mutations), and filters all non-admin list/directory queries by active server-side scope **before** search, aggregation, cursor pagination, or slicing.
3. **PostgreSQL Row-Level Security (`FORCE ROW LEVEL SECURITY`):** Restricted application runtime roles (`viora_app` / `viora_demo_app`) execute inside transactions bound to `viora.tenant_id`. PostgreSQL RLS enforces **hard tenant isolation across institutions** on all tenant-owned tables. **Department, section, and offering isolation is enforced by the application Policy and scoped SQL repositories — PostgreSQL RLS does not independently filter by department.**

---

## 2. Role Authority Matrix

### Principal (`institution_owner`)
- Institution-wide academic, structural, and administrative authority.
- Exclusive privileges vs `institution_admin`: granting/revoking `institution_owner` and `institution_admin` roles, modifying/suspending/revoking admin/owner memberships, onboarding `institution_admin` accounts (never unrestricted `institution_owner` managed invites).
- Cannot access students' private Personal Learning (`/learning/*`) sessions or impersonate offering teachers for private drafts/grading without an explicit `TeacherAssignment`.

### Institution Administrator (`institution_admin`)
- Institution-wide operational authority (campuses, departments, programmes, calendar/semesters, sections, subjects, offerings, HOD/coordinator/teacher/student assignments, non-admin onboarding, institutional directories, and performance overviews).
- Preserves strict separation from `institution_owner` on privileged role/membership management.
- Does not receive automatic access to students' private Personal Learning sessions or teacher-only grading without an explicit `TeacherAssignment`.

### Head of Department (`department_head` / HOD)
- Authoritative scope: **only actively assigned departments** (`DepartmentHead.active = true AND Department.active = true AND RoleGrant(department_head) unrevoked`).
- **Implemented in `INST-1B`:**
  - Read & metadata rename (`department.update_metadata`) on headed departments (`campus_name` resolved directly in summary DTO).
  - Read access to headed department `programmes` and `subjects`.
  - **Strictly department-scoped student & faculty directories** (`GET /students`, `GET /students/{id}`, `GET /faculty`, `GET /faculty/{id}`), preventing cross-department enumeration or UUID IDOR.
  - Active `headed_departments` surfaced in `GET /my-responsibilities` and `GET /faculty/{user_id}/responsibilities`.
- **Target `INST-1C` / `INST-1D` Scope (requires explicit API expansion, never by copying admin roles):**
  - Department overview KPIs, department faculty & student profile updates (within headed department), department-scoped onboarding for `{student, subject_teacher, class_coordinator}` with persisted `department_id` & server-side role allowlist, subject/section/offering CRUD (matching headed dept on both subject and section programme), teacher/coordinator/enrolment assignment & revocation within headed department, read-only supervisory visibility (`offering.supervise.read`) into published teacher materials, classroom announcements, and department/section/offering performance.
- **Permanent HOD Prohibitions:**
  - Never modify institution-wide settings, campuses, academic years, semesters, or programmes.
  - Never appoint or revoke HODs (`department.head.assign`/`revoke`), or grant `institution_owner`, `institution_admin`, or `department_head`.
  - Never move, adopt, or mutate resources outside headed departments (including setting `department_id = NULL` or reassigning across departments).
  - Never bypass email ownership / managed identity verification (`VerifiedIdentityAttribute` / `0027` activation finalization) or reset user credentials.
  - Never automatically receive `offering.teach`, grading rights, teacher unpublished drafts/answer keys, private student submissions (unless separately authorized), or student Personal Learning (`/learning/*`) data.
  - Never suspend whole-institution accounts or alter memberships belonging exclusively to other departments.

### Class Coordinator (`class_coordinator`)
- Authoritative scope: **only actively coordinated sections** (`ClassCoordinator.active = true` over active Section/Semester/Academic Year/Programme chain).
- Permissions: read & rename (`section.update_metadata`) assigned sections, list section coordinators, read section roster & section performance, list section offerings & assigned teachers, read student profiles of students in assigned sections (`coordinator_has_student`), and read faculty directory/profile strictly for self, co-coordinators of assigned sections, and teachers assigned to offerings in those sections.
- No unrestricted membership, role, enrolment, or institutional administration authority.

### Subject Teacher (`subject_teacher`)
- Authoritative scope: **only actively assigned subject offerings** (`TeacherAssignment.active = true` over active offering chain).
- Permissions: full classroom instruction (teacher materials upload/extract/review/publish, source policy, approved student-submission review, announcements CRUD, assessments/grading/results, offering roster & offering performance), read student profiles of enrolled students (`teacher_has_student`), and read faculty directory/profile strictly for self, co-teachers on shared assigned offerings, and coordinators of sections containing those offerings.

### Student (`student`)
- Authoritative scope: active `StudentEnrolment` offerings and own `user_id`.
- Permissions: read own profile & summary, consent/revoke guardian links, read enrolled offering metadata, published teacher materials, announcements, published assessments & own attempts/results, `/my-performance`, allowed student submissions, and private Personal Learning (`/learning/*` strictly pinned to `actor_id`).

### Guardian (`guardian`)
- Authoritative scope: explicitly active, verified, student-consented `GuardianLink` rows (`active = true AND verified_at IS NOT NULL AND consent_at IS NOT NULL`).
- Permissions: read `GET /students/{student_id}/summary`, list/revoke own guardian links. No directory, classroom, assessment, or Personal Learning access.

---

## 3. Resolved Architectural Decisions

1. **Cross-Department Ownership:**
   - Section ownership derives from `Section.programme_id -> Programme.department_id`.
   - Subject ownership derives from `Subject.department_id`.
   - HOD-managed offerings MUST have **both** `Subject.department_id` and `Section.programme_id -> Programme.department_id` inside the actor's headed departments (matching department for ordinary HOD mutations).
   - Cross-department offerings (e.g., Subject in Dept A offered to Section in Dept B) and cross-department transfers remain **Principal/Admin-controlled**.
   - **Fail-Closed Departmentless Resources:** Sections with `programme_id = NULL`, programmes with `department_id = NULL`, subjects with `department_id = NULL`, and student/faculty profiles lacking any active departmental binding fail closed for all departmental actors.
2. **HOD Scoped Onboarding (Deferred to `INST-1C`):**
   - `INST-1B` does **not** open `membership.*`, `role.*`, or `invitations/*` endpoints to HODs.
   - `INST-1C` will persist trusted `department_id` on `account_invitations` and enforce a strict server-side role allowlist (`{student, subject_teacher, class_coordinator}`), rechecking departmental scope before finalization/profile binding, while keeping whole-institution suspension, admin/HOD role grants, and credential resets Principal/Admin-only.
3. **Read-Only Classroom Supervision vs Teaching:**
   - HOD supervisory oversight (`INST-1C+`) is strictly read-only for published teacher materials, classroom announcements, and aggregated assessment/performance summaries. Unpublished teacher drafts, assessment answer keys, private student submissions, grades mutation, and Personal Learning remain excluded unless the user explicitly holds an active `TeacherAssignment`.
4. **Programmes & Academic Calendar Ownership:**
   - Programme CRUD/lifecycle and Academic Year / Semester CRUD/lifecycle remain Principal/Admin-only. HODs receive scoped read access needed for section/offering context.
5. **Deferred Features:**
   - Institution logos, `subjects.code`, separate `semesters.academic_level`, department-wide broadcast announcement models, and synthetic analytics are explicitly deferred.

---

## 4. Authoritative Scope Resolution & Multi-Role Composition

- All scope resolvers live on `SqlInstitutionDirectory` ([repository.py](file:///C:/Users/ANVESH/Projects/VIORA-AI-auth/backend/viora/institution/repository.py)) and gate on active `User`, active `MembershipRecord`, unrevoked `RoleGrant`, and active academic hierarchy chains (`Institution`, `Department`, `AcademicYear`, `Semester`, `Section`, `Programme`, `Subject`, `SubjectOffering`):
  - `headed_department_ids(tenant_id, user_id)`
  - `coordinated_section_ids(tenant_id, user_id)`
  - `taught_offering_ids(tenant_id, user_id)`
  - `visible_student_ids(tenant_id, actor_id, roles)` & `department_has_student(...)` / `coordinator_has_student(...)` / `teacher_has_student(...)`
  - `visible_faculty_ids(tenant_id, actor_id, roles)` & `can_view_faculty(...)`
- **Deterministic Multi-Role Union:** Directory visibility for non-admin multi-role users is the exact union of student/faculty IDs authorized by each active eligible role (`headed_department_ids` ∪ `coordinated_section_ids` ∪ `taught_offering_ids`). Revoking a role or assignment immediately removes those targets from both list and direct-resource endpoints.
- **Shared Faculty Rule:** Faculty belonging primarily to `Dept B` who actively teach or coordinate an offering/section belonging to `Dept A` appear in `HOD(Dept A)`'s read directory solely via that active assignment, while remaining non-editable by `HOD(Dept A)`.
- **List/Detail Equivalence:** `GET /students` uses the exact same `visible_student_ids` set as `GET /students/{user_id}`; `GET /faculty` uses the exact same `visible_faculty_ids` set as `GET /faculty/{user_id}`. Filtering happens **before** search predicates and cursor pagination.
