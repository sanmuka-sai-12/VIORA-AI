from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints

from ..contracts import Contract

NonEmptyName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]


class InstitutionInfo(Contract):
    tenant_id: UUID
    name: str
    active: bool


class InstitutionDiscovery(Contract):
    tenant_id: UUID
    name: str
    roles: tuple[str, ...]


class InstitutionUpdate(Contract):
    name: NonEmptyName


class AcademicContext(Contract):
    tenant_id: UUID
    offering_id: UUID
    subject_id: UUID
    section_id: UUID
    programme_id: UUID | None
    semester_id: UUID
    academic_year_id: UUID


class OfferingAssignment(Contract):
    tenant_id: UUID
    user_id: UUID
    offering_id: UUID


class LifecycleUpdate(Contract):
    active: bool


class CampusCreate(Contract):
    name: NonEmptyName


class CampusUpdate(Contract):
    name: NonEmptyName | None = None


class CampusSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    active: bool


class DepartmentCreate(Contract):
    name: NonEmptyName
    campus_id: UUID | None = None


class DepartmentUpdate(Contract):
    name: NonEmptyName | None = None
    campus_id: UUID | None = None


class DepartmentSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    campus_id: UUID | None
    campus_name: str | None = None
    active: bool


class ProgrammeCreate(Contract):
    name: NonEmptyName
    department_id: UUID | None = None


class ProgrammeUpdate(Contract):
    name: NonEmptyName | None = None
    department_id: UUID | None = None


class ProgrammeSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    department_id: UUID | None
    active: bool


class AcademicYearCreate(Contract):
    name: NonEmptyName


class AcademicYearUpdate(Contract):
    name: NonEmptyName | None = None


class AcademicYearSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    active: bool


class SemesterCreate(Contract):
    name: NonEmptyName
    academic_year_id: UUID


class SemesterUpdate(Contract):
    name: NonEmptyName | None = None
    academic_year_id: UUID | None = None


class SemesterSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    academic_year_id: UUID
    active: bool


class SectionCreate(Contract):
    name: NonEmptyName
    semester_id: UUID
    programme_id: UUID | None = None


class SectionUpdate(Contract):
    name: NonEmptyName | None = None
    semester_id: UUID | None = None
    programme_id: UUID | None = None


class SectionSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    semester_id: UUID
    semester_name: str | None = None
    programme_id: UUID | None
    programme_name: str | None = None
    active: bool


class SubjectCreate(Contract):
    name: NonEmptyName
    department_id: UUID | None = None


class SubjectUpdate(Contract):
    name: NonEmptyName | None = None
    department_id: UUID | None = None


class SubjectSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    department_id: UUID | None
    active: bool


class SubjectOfferingCreate(Contract):
    name: NonEmptyName
    section_id: UUID
    subject_id: UUID


class SubjectOfferingUpdate(Contract):
    name: NonEmptyName | None = None
    section_id: UUID | None = None
    subject_id: UUID | None = None


class SubjectOfferingSummary(Contract):
    tenant_id: UUID
    id: UUID
    name: str
    section_id: UUID
    section_name: str | None = None
    subject_id: UUID
    subject_name: str | None = None
    active: bool


class PageQuery(Contract):
    limit: int = Field(default=50, ge=1, le=100)
    cursor: UUID | None = None


class AssignmentCreate(Contract):
    user_id: UUID


class DepartmentHeadSummary(Contract):
    tenant_id: UUID
    department_id: UUID
    user_id: UUID
    active: bool


class ClassCoordinatorSummary(Contract):
    tenant_id: UUID
    section_id: UUID
    user_id: UUID
    active: bool


class OfferingAssignmentSummary(Contract):
    tenant_id: UUID
    offering_id: UUID
    user_id: UUID
    active: bool


class GuardianLinkCreate(Contract):
    guardian_user_id: UUID
    student_user_id: UUID


class GuardianLinkSummary(Contract):
    tenant_id: UUID
    guardian_user_id: UUID
    student_user_id: UUID
    active: bool
    verified_at: datetime | None
    consent_at: datetime | None


class StudentSummary(Contract):
    tenant_id: UUID
    user_id: UUID
    display_name: str


class OfferingActorAccess(Contract):
    tenant_id: UUID
    offering_id: UUID
    user_id: UUID
    academic_active: bool
    is_assigned_teacher: bool
    is_enrolled_student: bool


OptionalShortText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]


class StudentProfileUpdate(Contract):
    display_name: NonEmptyName | None = None
    roll_number: OptionalShortText | None = None
    department_id: UUID | None = None
    section_id: UUID | None = None
    academic_year_id: UUID | None = None
    semester_id: UUID | None = None
    phone: OptionalShortText | None = None
    contact_email: OptionalShortText | None = None
    guardian_contact: OptionalShortText | None = None


class StudentProfileSummary(Contract):
    tenant_id: UUID
    user_id: UUID
    display_name: str
    email: str | None
    account_status: str
    membership_status: str
    roles: tuple[str, ...]
    roll_number: str | None
    department_id: UUID | None
    department_name: str | None
    section_id: UUID | None
    section_name: str | None
    academic_year_id: UUID | None
    academic_year_name: str | None
    semester_id: UUID | None
    semester_name: str | None
    phone: str | None
    contact_email: str | None
    guardian_contact: str | None
    updated_at: datetime | None


class FacultyProfileUpdate(Contract):
    display_name: NonEmptyName | None = None
    employee_code: OptionalShortText | None = None
    department_id: UUID | None = None
    designation: OptionalShortText | None = None
    phone: OptionalShortText | None = None
    contact_email: OptionalShortText | None = None
    office_location: OptionalShortText | None = None


class FacultyProfileSummary(Contract):
    tenant_id: UUID
    user_id: UUID
    display_name: str
    email: str | None
    account_status: str
    membership_status: str
    roles: tuple[str, ...]
    employee_code: str | None
    department_id: UUID | None
    department_name: str | None
    designation: str | None
    phone: str | None
    contact_email: str | None
    office_location: str | None
    updated_at: datetime | None


class AssignedSectionSummary(Contract):
    section_id: UUID
    section_name: str
    semester_id: UUID
    semester_name: str
    academic_year_id: UUID
    academic_year_name: str
    programme_id: UUID | None
    programme_name: str | None
    department_id: UUID | None
    department_name: str | None


class AssignedOfferingSummary(Contract):
    offering_id: UUID
    offering_name: str
    subject_id: UUID
    subject_name: str
    section_id: UUID
    section_name: str
    semester_id: UUID
    semester_name: str
    academic_year_id: UUID
    academic_year_name: str
    department_id: UUID | None
    department_name: str | None
    teacher_names: tuple[str, ...] = ()


class FacultyResponsibilitiesSummary(Contract):
    tenant_id: UUID
    user_id: UUID
    headed_departments: tuple[DepartmentSummary, ...] = ()
    homeroom_sections: tuple[AssignedSectionSummary, ...]
    teaching_offerings: tuple[AssignedOfferingSummary, ...]


class MyClassroomsSummary(Contract):
    tenant_id: UUID
    user_id: UUID
    teaching_offerings: tuple[AssignedOfferingSummary, ...]
    enrolled_offerings: tuple[AssignedOfferingSummary, ...]
    homeroom_section: AssignedSectionSummary | None = None
    homeroom_teacher_names: tuple[str, ...] = ()


AnnouncementBodyText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=10000),
]


class ClassroomAnnouncementCreate(Contract):
    title: NonEmptyName
    body: AnnouncementBodyText
    pinned: bool = False


class ClassroomAnnouncementUpdate(Contract):
    title: NonEmptyName | None = None
    body: AnnouncementBodyText | None = None
    pinned: bool | None = None


class ClassroomAnnouncementSummary(Contract):
    tenant_id: UUID
    id: UUID
    offering_id: UUID
    author_user_id: UUID
    author_name: str
    title: str
    body: str
    pinned: bool
    created_at: datetime
    updated_at: datetime


class DepartmentAnnouncementSummary(Contract):
    tenant_id: UUID
    id: UUID
    offering_id: UUID
    offering_name: str
    subject_id: UUID
    subject_name: str
    section_id: UUID
    section_name: str
    department_id: UUID | None
    department_name: str | None
    author_user_id: UUID
    author_name: str
    title: str
    body: str
    pinned: bool
    created_at: datetime
    updated_at: datetime


class DepartmentSubjectOverview(Contract):
    id: UUID
    name: str
    department_id: UUID | None
    department_name: str | None
    active: bool
    offerings_count: int
    enrolled_count: int
    section_names: tuple[str, ...]
    semester_names: tuple[str, ...]
    teacher_names: tuple[str, ...]


class DepartmentMaterialSummary(Contract):
    tenant_id: UUID
    source_id: UUID
    title: str
    folder_label: str | None
    input_format: str
    original_filename: str | None
    offering_id: UUID
    offering_name: str
    subject_id: UUID
    subject_name: str
    section_id: UUID
    section_name: str
    updated_at: datetime


class DepartmentOverviewSummary(Contract):
    tenant_id: UUID
    departments: tuple[DepartmentSummary, ...]
    faculty_count: int
    invited_faculty_count: int
    student_count: int
    invited_student_count: int
    sections_count: int
    subjects_count: int
    offerings_count: int
    coordinator_assignments_count: int
    teacher_assignments_count: int
    published_materials_count: int
    announcements_count: int
    offerings_with_results: int
    total_published_assessments: int
    average_percentage: float | None
    subjects: tuple[DepartmentSubjectOverview, ...]
    offerings: tuple[AssignedOfferingSummary, ...]
    recent_announcements: tuple[DepartmentAnnouncementSummary, ...]
