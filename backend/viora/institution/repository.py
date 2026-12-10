from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import Session

from ..contracts import Page
from ..identity.public import (
    IdentityDirectory,
    InstitutionRole,
    MembershipStatus,
    get_tenant_member,
    identity_directory,
    list_tenant_members,
    update_user_display_name,
    user_display_names,
    user_emails,
)
from ..security import AccessError
from .models import (
    AcademicYear,
    Campus,
    ClassCoordinator,
    ClassroomAnnouncement,
    Department,
    DepartmentHead,
    FacultyProfile,
    GuardianLink,
    Institution,
    Programme,
    Section,
    Semester,
    StudentEnrolment,
    StudentProfile,
    Subject,
    SubjectOffering,
    TeacherAssignment,
)
from .schemas import (
    AcademicContext,
    AcademicYearSummary,
    AssignedOfferingSummary,
    AssignedSectionSummary,
    CampusSummary,
    ClassCoordinatorSummary,
    ClassroomAnnouncementCreate,
    ClassroomAnnouncementSummary,
    ClassroomAnnouncementUpdate,
    DepartmentAnnouncementSummary,
    DepartmentHeadSummary,
    DepartmentMaterialSummary,
    DepartmentOverviewSummary,
    DepartmentSubjectOverview,
    DepartmentSummary,
    FacultyProfileSummary,
    FacultyProfileUpdate,
    FacultyResponsibilitiesSummary,
    GuardianLinkSummary,
    InstitutionInfo,
    MyClassroomsSummary,
    OfferingAssignment,
    OfferingAssignmentSummary,
    ProgrammeSummary,
    SectionSummary,
    SemesterSummary,
    StudentProfileSummary,
    StudentProfileUpdate,
    SubjectOfferingSummary,
    SubjectSummary,
)

T = TypeVar("T")

_ENTITY_MODELS: dict[str, type[Any]] = {
    "campus": Campus,
    "department": Department,
    "programme": Programme,
    "academic_year": AcademicYear,
    "semester": Semester,
    "section": Section,
    "subject": Subject,
    "offering": SubjectOffering,
}


def _active_section_chain(stmt: Any) -> Any:
    return (
        stmt.join(
            Semester,
            and_(
                Semester.tenant_id == Section.tenant_id,
                Semester.id == Section.semester_id,
            ),
        )
        .join(
            AcademicYear,
            and_(
                AcademicYear.tenant_id == Semester.tenant_id,
                AcademicYear.id == Semester.academic_year_id,
            ),
        )
        .outerjoin(
            Programme,
            and_(
                Programme.tenant_id == Section.tenant_id,
                Programme.id == Section.programme_id,
            ),
        )
        .where(
            Section.active.is_(True),
            Semester.active.is_(True),
            AcademicYear.active.is_(True),
            or_(Section.programme_id.is_(None), Programme.active.is_(True)),
        )
    )


def _dept_head_scope(stmt: Any, model: type[Any], actor_id: UUID) -> Any:
    return (
        stmt.join(
            Department,
            and_(
                Department.tenant_id == model.tenant_id,
                Department.id == model.department_id,
            ),
        )
        .join(
            DepartmentHead,
            and_(
                DepartmentHead.tenant_id == model.tenant_id,
                DepartmentHead.department_id == model.department_id,
                DepartmentHead.user_id == actor_id,
                DepartmentHead.active.is_(True),
            ),
        )
        .where(model.active.is_(True), Department.active.is_(True))
    )


class SqlInstitutionStatus:
    def __init__(self, session: Session) -> None:
        self.session = session

    def is_active(self, tenant_id: UUID) -> bool:
        return (
            self.session.scalar(
                select(Institution.active).where(Institution.tenant_id == tenant_id)
            )
            is True
        )


class SqlInstitutionDirectory:
    def __init__(self, session: Session, identities: IdentityDirectory) -> None:
        self.session = session
        self.identities = identities

    def resolve_institution(self, tenant_id: UUID) -> InstitutionInfo | None:
        row = self.session.scalar(
            select(Institution)
            .where(Institution.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
        return (
            None
            if row is None
            else InstitutionInfo(
                tenant_id=row.tenant_id, name=row.name, active=row.active
            )
        )

    def academic_context(
        self, tenant_id: UUID, offering_id: UUID
    ) -> AcademicContext | None:
        query = _active_section_chain(
            select(
                SubjectOffering.subject_id,
                Section.id,
                Section.programme_id,
                Section.semester_id,
                Semester.academic_year_id,
            )
            .select_from(SubjectOffering)
            .join(
                Section,
                and_(
                    Section.tenant_id == SubjectOffering.tenant_id,
                    Section.id == SubjectOffering.section_id,
                ),
            )
            .join(
                Subject,
                and_(
                    Subject.tenant_id == SubjectOffering.tenant_id,
                    Subject.id == SubjectOffering.subject_id,
                ),
            )
            .join(Institution, Institution.tenant_id == SubjectOffering.tenant_id)
        ).where(
            SubjectOffering.tenant_id == tenant_id,
            SubjectOffering.id == offering_id,
            Institution.active.is_(True),
            SubjectOffering.active.is_(True),
            Subject.active.is_(True),
        )
        row = self.session.execute(query).one_or_none()
        if row is None:
            return None
        subject_id, section_id, programme_id, semester_id, academic_year_id = row
        return AcademicContext(
            tenant_id=tenant_id,
            offering_id=offering_id,
            subject_id=subject_id,
            section_id=section_id,
            programme_id=programme_id,
            semester_id=semester_id,
            academic_year_id=academic_year_id,
        )

    def offering_access_state(
        self,
        tenant_id: UUID,
        user_id: UUID,
        offering_id: UUID,
        *,
        need_teacher: bool = False,
        need_student: bool = False,
    ) -> tuple[bool, bool, bool]:
        """Verify active offering hierarchy and optional active teacher/student links in one query."""
        cols: list[Any] = [SubjectOffering.id]
        if need_teacher:
            cols.append(TeacherAssignment.active)
        if need_student:
            cols.append(StudentEnrolment.active)
        query = (
            _active_section_chain(
                select(*cols)
                .select_from(SubjectOffering)
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(Institution, Institution.tenant_id == SubjectOffering.tenant_id)
            )
            .where(
                SubjectOffering.tenant_id == tenant_id,
                SubjectOffering.id == offering_id,
                Institution.active.is_(True),
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
            )
        )
        if need_teacher:
            query = query.outerjoin(
                TeacherAssignment,
                and_(
                    TeacherAssignment.tenant_id == SubjectOffering.tenant_id,
                    TeacherAssignment.offering_id == SubjectOffering.id,
                    TeacherAssignment.user_id == user_id,
                ),
            )
        if need_student:
            query = query.outerjoin(
                StudentEnrolment,
                and_(
                    StudentEnrolment.tenant_id == SubjectOffering.tenant_id,
                    StudentEnrolment.offering_id == SubjectOffering.id,
                    StudentEnrolment.user_id == user_id,
                ),
            )
        row = self.session.execute(query).one_or_none()
        if row is None:
            return False, False, False
        idx = 1
        t_active = bool(row[idx] is True) if need_teacher else False
        if need_teacher:
            idx += 1
        s_active = bool(row[idx] is True) if need_student else False
        return True, t_active, s_active

    def _eligible(self, tenant_id: UUID, user_id: UUID, role: InstitutionRole) -> bool:
        return role in self.identities.applicable_roles(user_id, tenant_id)

    def teacher_assignment(
        self, tenant_id: UUID, user_id: UUID, offering_id: UUID
    ) -> OfferingAssignment | None:
        if not self._eligible(tenant_id, user_id, InstitutionRole.subject_teacher):
            return None
        query = select(TeacherAssignment.active).where(
            TeacherAssignment.tenant_id == tenant_id,
            TeacherAssignment.user_id == user_id,
            TeacherAssignment.offering_id == offering_id,
        )
        if self.session.scalar(query) is not True:
            return None
        return OfferingAssignment(
            tenant_id=tenant_id, user_id=user_id, offering_id=offering_id
        )

    def student_enrolment(
        self, tenant_id: UUID, user_id: UUID, offering_id: UUID
    ) -> OfferingAssignment | None:
        if not self._eligible(tenant_id, user_id, InstitutionRole.student):
            return None
        query = select(StudentEnrolment.active).where(
            StudentEnrolment.tenant_id == tenant_id,
            StudentEnrolment.user_id == user_id,
            StudentEnrolment.offering_id == offering_id,
        )
        if self.session.scalar(query) is not True:
            return None
        return OfferingAssignment(
            tenant_id=tenant_id, user_id=user_id, offering_id=offering_id
        )

    def heads_department(
        self, tenant_id: UUID, user_id: UUID, department_id: UUID
    ) -> bool:
        return (
            self._eligible(tenant_id, user_id, InstitutionRole.department_head)
            and self.session.scalar(
                select(DepartmentHead.active)
                .join(
                    Department,
                    and_(
                        Department.tenant_id == DepartmentHead.tenant_id,
                        Department.id == DepartmentHead.department_id,
                    ),
                )
                .where(
                    DepartmentHead.tenant_id == tenant_id,
                    DepartmentHead.user_id == user_id,
                    DepartmentHead.department_id == department_id,
                    Department.active.is_(True),
                )
            )
            is True
        )

    def coordinates_section(
        self, tenant_id: UUID, user_id: UUID, section_id: UUID
    ) -> bool:
        return (
            self._eligible(tenant_id, user_id, InstitutionRole.class_coordinator)
            and self.session.scalar(
                _active_section_chain(
                    select(ClassCoordinator.active).join(
                        Section,
                        and_(
                            Section.tenant_id == ClassCoordinator.tenant_id,
                            Section.id == ClassCoordinator.section_id,
                        ),
                    )
                ).where(
                    ClassCoordinator.tenant_id == tenant_id,
                    ClassCoordinator.user_id == user_id,
                    ClassCoordinator.section_id == section_id,
                )
            )
            is True
        )

    def guardian_link(self, tenant_id: UUID, user_id: UUID, student_id: UUID) -> bool:
        if not self._eligible(tenant_id, user_id, InstitutionRole.guardian):
            return False
        if InstitutionRole.student not in self.identities.applicable_roles(
            student_id, tenant_id
        ):
            return False
        query = select(GuardianLink.active).where(
            GuardianLink.tenant_id == tenant_id,
            GuardianLink.user_id == user_id,
            GuardianLink.student_id == student_id,
        )
        return self.session.scalar(query) is True

    def coordinator_has_student(
        self, tenant_id: UUID, coordinator_user_id: UUID, student_user_id: UUID
    ) -> bool:
        if not self._eligible(
            tenant_id, coordinator_user_id, InstitutionRole.class_coordinator
        ):
            return False
        if InstitutionRole.student not in self.identities.applicable_roles(
            student_user_id, tenant_id
        ):
            return False
        section_id = self.session.scalar(
            select(StudentProfile.section_id).where(
                StudentProfile.tenant_id == tenant_id,
                StudentProfile.user_id == student_user_id,
            )
        )
        if section_id is None:
            return False
        return self.coordinates_section(tenant_id, coordinator_user_id, section_id)

    def teacher_has_student(
        self, tenant_id: UUID, teacher_user_id: UUID, student_user_id: UUID
    ) -> bool:
        if not self._eligible(
            tenant_id, teacher_user_id, InstitutionRole.subject_teacher
        ):
            return False
        if InstitutionRole.student not in self.identities.applicable_roles(
            student_user_id, tenant_id
        ):
            return False
        found = self.session.scalar(
            _active_section_chain(
                select(TeacherAssignment.offering_id)
                .join(
                    StudentEnrolment,
                    and_(
                        StudentEnrolment.tenant_id == TeacherAssignment.tenant_id,
                        StudentEnrolment.offering_id == TeacherAssignment.offering_id,
                    ),
                )
                .join(
                    SubjectOffering,
                    and_(
                        SubjectOffering.tenant_id == TeacherAssignment.tenant_id,
                        SubjectOffering.id == TeacherAssignment.offering_id,
                    ),
                )
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
            )
            .where(
                TeacherAssignment.tenant_id == tenant_id,
                TeacherAssignment.user_id == teacher_user_id,
                TeacherAssignment.active.is_(True),
                StudentEnrolment.user_id == student_user_id,
                StudentEnrolment.active.is_(True),
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
            )
            .limit(1)
        )
        return found is not None

    def entity_active(
        self, tenant_id: UUID, kind: str, entity_id: UUID
    ) -> bool | None:
        model = _ENTITY_MODELS.get(kind)
        if model is None:
            return None
        return self.session.scalar(
            select(model.active).where(
                model.tenant_id == tenant_id, model.id == entity_id
            )
        )

    def entity_department(
        self, tenant_id: UUID, kind: str, entity_id: UUID
    ) -> UUID | None:
        model = Programme if kind == "programme" else Subject if kind == "subject" else None
        if model is None:
            return None
        return self.session.scalar(
            select(model.department_id).where(
                model.tenant_id == tenant_id, model.id == entity_id
            )
        )

    def offering_section(self, tenant_id: UUID, offering_id: UUID) -> UUID | None:
        return self.session.scalar(
            select(SubjectOffering.section_id).where(
                SubjectOffering.tenant_id == tenant_id,
                SubjectOffering.id == offering_id,
            )
        )

    def section_active(self, tenant_id: UUID, section_id: UUID) -> bool:
        return (
            self.session.scalar(
                _active_section_chain(
                    select(Section.id).join(
                        Institution, Institution.tenant_id == Section.tenant_id
                    )
                )
                .where(
                    Section.tenant_id == tenant_id,
                    Section.id == section_id,
                    Institution.active.is_(True),
                )
                .limit(1)
            )
            is not None
        )

    def has_guardian_link_record(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> bool:
        return (
            self.session.scalar(
                select(GuardianLink.user_id).where(
                    GuardianLink.tenant_id == tenant_id,
                    GuardianLink.user_id == guardian_user_id,
                    GuardianLink.student_id == student_user_id,
                )
            )
            is not None
        )

    def headed_department_ids(self, tenant_id: UUID, user_id: UUID) -> tuple[UUID, ...]:
        if not self._eligible(tenant_id, user_id, InstitutionRole.department_head):
            return ()
        rows = self.session.scalars(
            select(DepartmentHead.department_id)
            .join(
                Department,
                and_(
                    Department.tenant_id == DepartmentHead.tenant_id,
                    Department.id == DepartmentHead.department_id,
                ),
            )
            .join(Institution, Institution.tenant_id == DepartmentHead.tenant_id)
            .where(
                DepartmentHead.tenant_id == tenant_id,
                DepartmentHead.user_id == user_id,
                DepartmentHead.active.is_(True),
                Department.active.is_(True),
                Institution.active.is_(True),
            )
            .order_by(DepartmentHead.department_id)
        ).all()
        return tuple(rows)

    def coordinated_section_ids(
        self, tenant_id: UUID, user_id: UUID
    ) -> tuple[UUID, ...]:
        if not self._eligible(tenant_id, user_id, InstitutionRole.class_coordinator):
            return ()
        rows = self.session.scalars(
            _active_section_chain(
                select(ClassCoordinator.section_id)
                .join(
                    Section,
                    and_(
                        Section.tenant_id == ClassCoordinator.tenant_id,
                        Section.id == ClassCoordinator.section_id,
                    ),
                )
                .join(Institution, Institution.tenant_id == ClassCoordinator.tenant_id)
            )
            .where(
                ClassCoordinator.tenant_id == tenant_id,
                ClassCoordinator.user_id == user_id,
                ClassCoordinator.active.is_(True),
                Institution.active.is_(True),
            )
            .order_by(ClassCoordinator.section_id)
        ).all()
        return tuple(rows)

    def taught_offering_ids(self, tenant_id: UUID, user_id: UUID) -> tuple[UUID, ...]:
        if not self._eligible(tenant_id, user_id, InstitutionRole.subject_teacher):
            return ()
        rows = self.session.scalars(
            _active_section_chain(
                select(TeacherAssignment.offering_id)
                .join(
                    SubjectOffering,
                    and_(
                        SubjectOffering.tenant_id == TeacherAssignment.tenant_id,
                        SubjectOffering.id == TeacherAssignment.offering_id,
                    ),
                )
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
                .join(Institution, Institution.tenant_id == TeacherAssignment.tenant_id)
            )
            .where(
                TeacherAssignment.tenant_id == tenant_id,
                TeacherAssignment.user_id == user_id,
                TeacherAssignment.active.is_(True),
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
                Institution.active.is_(True),
            )
            .order_by(TeacherAssignment.offering_id)
        ).all()
        return tuple(rows)

    def section_department(self, tenant_id: UUID, section_id: UUID) -> UUID | None:
        return self.session.scalar(
            select(Programme.department_id)
            .select_from(Section)
            .join(
                Semester,
                and_(
                    Semester.tenant_id == Section.tenant_id,
                    Semester.id == Section.semester_id,
                ),
            )
            .join(
                AcademicYear,
                and_(
                    AcademicYear.tenant_id == Semester.tenant_id,
                    AcademicYear.id == Semester.academic_year_id,
                ),
            )
            .join(
                Programme,
                and_(
                    Programme.tenant_id == Section.tenant_id,
                    Programme.id == Section.programme_id,
                ),
            )
            .join(Institution, Institution.tenant_id == Section.tenant_id)
            .join(
                Department,
                and_(
                    Department.tenant_id == Programme.tenant_id,
                    Department.id == Programme.department_id,
                ),
            )
            .where(
                Section.tenant_id == tenant_id,
                Section.id == section_id,
                Semester.active.is_(True),
                AcademicYear.active.is_(True),
                Programme.active.is_(True),
                Institution.active.is_(True),
                Department.active.is_(True),
            )
            .limit(1)
        )

    def offering_departments(
        self, tenant_id: UUID, offering_id: UUID
    ) -> tuple[UUID | None, UUID | None]:
        row = self.session.execute(
            _active_section_chain(
                select(Subject.department_id, Programme.department_id)
                .select_from(SubjectOffering)
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
                .join(Institution, Institution.tenant_id == SubjectOffering.tenant_id)
            )
            .where(
                SubjectOffering.tenant_id == tenant_id,
                SubjectOffering.id == offering_id,
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
                Institution.active.is_(True),
            )
            .limit(1)
        ).one_or_none()
        if row is None:
            return None, None
        return row[0], row[1]

    def _hod_visible_student_ids(
        self,
        tenant_id: UUID,
        headed_depts: tuple[UUID, ...],
        *,
        candidate_user_id: UUID | None = None,
        primary_only: bool = False,
    ) -> set[UUID]:
        if not headed_depts:
            return set()
        visible: set[UUID] = set()

        stmt_profile = (
            select(StudentProfile.user_id)
            .join(
                Department,
                and_(
                    Department.tenant_id == StudentProfile.tenant_id,
                    Department.id == StudentProfile.department_id,
                ),
            )
            .where(
                StudentProfile.tenant_id == tenant_id,
                StudentProfile.department_id.in_(headed_depts),
                Department.active.is_(True),
            )
        )
        if candidate_user_id is not None:
            stmt_profile = stmt_profile.where(StudentProfile.user_id == candidate_user_id)
        visible.update(self.session.scalars(stmt_profile).all())
        if primary_only:
            return visible

        stmt_section = (
            _active_section_chain(
                select(StudentProfile.user_id).join(
                    Section,
                    and_(
                        Section.tenant_id == StudentProfile.tenant_id,
                        Section.id == StudentProfile.section_id,
                    ),
                )
            )
            .join(
                Department,
                and_(
                    Department.tenant_id == Programme.tenant_id,
                    Department.id == Programme.department_id,
                ),
            )
            .where(
                StudentProfile.tenant_id == tenant_id,
                Programme.department_id.in_(headed_depts),
                Department.active.is_(True),
            )
        )
        if candidate_user_id is not None:
            stmt_section = stmt_section.where(StudentProfile.user_id == candidate_user_id)
        visible.update(self.session.scalars(stmt_section).all())

        stmt_enrol = (
            _active_section_chain(
                select(StudentEnrolment.user_id)
                .join(
                    SubjectOffering,
                    and_(
                        SubjectOffering.tenant_id == StudentEnrolment.tenant_id,
                        SubjectOffering.id == StudentEnrolment.offering_id,
                    ),
                )
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
            )
            .where(
                StudentEnrolment.tenant_id == tenant_id,
                StudentEnrolment.active.is_(True),
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
                Subject.department_id.in_(headed_depts),
                Programme.department_id.in_(headed_depts),
            )
        )
        if candidate_user_id is not None:
            stmt_enrol = stmt_enrol.where(StudentEnrolment.user_id == candidate_user_id)
        visible.update(self.session.scalars(stmt_enrol).all())
        return visible

    def department_has_student(
        self, tenant_id: UUID, hod_user_id: UUID, student_user_id: UUID
    ) -> bool:
        headed = self.headed_department_ids(tenant_id, hod_user_id)
        if not headed:
            return False
        member = get_tenant_member(self.session, tenant_id, student_user_id)
        if member is None or InstitutionRole.student not in member.roles:
            return False
        if member.status == MembershipStatus.active:
            return bool(
                self._hod_visible_student_ids(
                    tenant_id, headed, candidate_user_id=student_user_id
                )
            )
        if member.status == MembershipStatus.invited and member.account_status.value != "disabled":
            return bool(
                self._hod_visible_student_ids(
                    tenant_id,
                    headed,
                    candidate_user_id=student_user_id,
                    primary_only=True,
                )
            )
        return False

    def department_has_primary_student(
        self, tenant_id: UUID, hod_user_id: UUID, student_user_id: UUID
    ) -> bool:
        headed = self.headed_department_ids(tenant_id, hod_user_id)
        if not headed:
            return False
        member = get_tenant_member(self.session, tenant_id, student_user_id)
        if member is None or InstitutionRole.student not in member.roles:
            return False
        if member.status not in {MembershipStatus.active, MembershipStatus.invited}:
            return False
        if member.account_status.value == "disabled":
            return False
        return bool(
            self._hod_visible_student_ids(
                tenant_id,
                headed,
                candidate_user_id=student_user_id,
                primary_only=True,
            )
        )

    def department_has_primary_faculty(
        self, tenant_id: UUID, hod_user_id: UUID, faculty_user_id: UUID
    ) -> bool:
        headed = self.headed_department_ids(tenant_id, hod_user_id)
        if not headed:
            return False
        member = get_tenant_member(self.session, tenant_id, faculty_user_id)
        if member is None or member.account_status.value == "disabled":
            return False
        if member.status not in {MembershipStatus.active, MembershipStatus.invited}:
            return False
        if any(
            r in {InstitutionRole.institution_owner, InstitutionRole.institution_admin}
            for r in member.roles
        ):
            return False
        faculty_roles = {
            InstitutionRole.department_head,
            InstitutionRole.class_coordinator,
            InstitutionRole.subject_teacher,
        }
        if not any(r in faculty_roles for r in member.roles):
            return False
        return (
            self.session.scalar(
                select(FacultyProfile.user_id)
                .join(
                    Department,
                    and_(
                        Department.tenant_id == FacultyProfile.tenant_id,
                        Department.id == FacultyProfile.department_id,
                    ),
                )
                .where(
                    FacultyProfile.tenant_id == tenant_id,
                    FacultyProfile.user_id == faculty_user_id,
                    FacultyProfile.department_id.in_(headed),
                    Department.active.is_(True),
                )
                .limit(1)
            )
            is not None
        )

    def department_has_offering(
        self,
        tenant_id: UUID,
        hod_user_id: UUID,
        offering_id: UUID,
        *,
        require_active: bool = True,
        same_department: bool = False,
    ) -> bool:
        headed = self.headed_department_ids(tenant_id, hod_user_id)
        if not headed:
            return False
        stmt = (
            _active_section_chain(
                select(Subject.department_id, Programme.department_id)
                .select_from(SubjectOffering)
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
                .join(Institution, Institution.tenant_id == SubjectOffering.tenant_id)
            )
            .where(
                SubjectOffering.tenant_id == tenant_id,
                SubjectOffering.id == offering_id,
                Subject.active.is_(True),
                Institution.active.is_(True),
            )
        )
        if require_active:
            stmt = stmt.where(SubjectOffering.active.is_(True))
        row = self.session.execute(stmt.limit(1)).one_or_none()
        if row is None:
            return False
        sub_dept, sec_dept = row[0], row[1]
        if sub_dept is None or sec_dept is None:
            return False
        if sub_dept not in headed or sec_dept not in headed:
            return False
        return (sub_dept == sec_dept) if same_department else True

    def visible_student_ids(
        self, tenant_id: UUID, actor_id: UUID, roles: frozenset[str]
    ) -> set[UUID]:
        visible: set[UUID] = set()
        if "department_head" in roles:
            visible.update(
                self._hod_visible_student_ids(
                    tenant_id, self.headed_department_ids(tenant_id, actor_id)
                )
            )
        if "class_coordinator" in roles:
            coord_secs = self.coordinated_section_ids(tenant_id, actor_id)
            if coord_secs:
                visible.update(
                    self.session.scalars(
                        select(StudentProfile.user_id).where(
                            StudentProfile.tenant_id == tenant_id,
                            StudentProfile.section_id.in_(coord_secs),
                        )
                    ).all()
                )
        if "subject_teacher" in roles:
            taught_offs = self.taught_offering_ids(tenant_id, actor_id)
            if taught_offs:
                visible.update(
                    self.session.scalars(
                        select(StudentEnrolment.user_id).where(
                            StudentEnrolment.tenant_id == tenant_id,
                            StudentEnrolment.offering_id.in_(taught_offs),
                            StudentEnrolment.active.is_(True),
                        )
                    ).all()
                )
        return visible

    def visible_faculty_ids(
        self, tenant_id: UUID, actor_id: UUID, roles: frozenset[str]
    ) -> set[UUID]:
        visible: set[UUID] = set()
        if any(
            r in roles and self._eligible(tenant_id, actor_id, InstitutionRole(r))
            for r in ("department_head", "class_coordinator", "subject_teacher")
        ):
            visible.add(actor_id)

        if "department_head" in roles:
            headed = self.headed_department_ids(tenant_id, actor_id)
            if headed:
                visible.update(
                    self.session.scalars(
                        select(FacultyProfile.user_id)
                        .join(
                            Department,
                            and_(
                                Department.tenant_id == FacultyProfile.tenant_id,
                                Department.id == FacultyProfile.department_id,
                            ),
                        )
                        .where(
                            FacultyProfile.tenant_id == tenant_id,
                            FacultyProfile.department_id.in_(headed),
                            Department.active.is_(True),
                        )
                    ).all()
                )
                visible.update(
                    self.session.scalars(
                        select(DepartmentHead.user_id).where(
                            DepartmentHead.tenant_id == tenant_id,
                            DepartmentHead.department_id.in_(headed),
                            DepartmentHead.active.is_(True),
                        )
                    ).all()
                )
                visible.update(
                    self.session.scalars(
                        _active_section_chain(
                            select(ClassCoordinator.user_id).join(
                                Section,
                                and_(
                                    Section.tenant_id == ClassCoordinator.tenant_id,
                                    Section.id == ClassCoordinator.section_id,
                                ),
                            )
                        )
                        .join(
                            Department,
                            and_(
                                Department.tenant_id == Programme.tenant_id,
                                Department.id == Programme.department_id,
                            ),
                        )
                        .where(
                            ClassCoordinator.tenant_id == tenant_id,
                            ClassCoordinator.active.is_(True),
                            Programme.department_id.in_(headed),
                            Department.active.is_(True),
                        )
                    ).all()
                )
                visible.update(
                    self.session.scalars(
                        _active_section_chain(
                            select(TeacherAssignment.user_id)
                            .join(
                                SubjectOffering,
                                and_(
                                    SubjectOffering.tenant_id
                                    == TeacherAssignment.tenant_id,
                                    SubjectOffering.id == TeacherAssignment.offering_id,
                                ),
                            )
                            .join(
                                Subject,
                                and_(
                                    Subject.tenant_id == SubjectOffering.tenant_id,
                                    Subject.id == SubjectOffering.subject_id,
                                ),
                            )
                            .join(
                                Section,
                                and_(
                                    Section.tenant_id == SubjectOffering.tenant_id,
                                    Section.id == SubjectOffering.section_id,
                                ),
                            )
                        ).where(
                            TeacherAssignment.tenant_id == tenant_id,
                            TeacherAssignment.active.is_(True),
                            SubjectOffering.active.is_(True),
                            Subject.active.is_(True),
                            Subject.department_id.in_(headed),
                            Programme.department_id.in_(headed),
                        )
                    ).all()
                )

        if "class_coordinator" in roles:
            coord_secs = self.coordinated_section_ids(tenant_id, actor_id)
            if coord_secs:
                visible.update(
                    self.session.scalars(
                        select(ClassCoordinator.user_id).where(
                            ClassCoordinator.tenant_id == tenant_id,
                            ClassCoordinator.section_id.in_(coord_secs),
                            ClassCoordinator.active.is_(True),
                        )
                    ).all()
                )
                visible.update(
                    self.session.scalars(
                        select(TeacherAssignment.user_id)
                        .join(
                            SubjectOffering,
                            and_(
                                SubjectOffering.tenant_id == TeacherAssignment.tenant_id,
                                SubjectOffering.id == TeacherAssignment.offering_id,
                            ),
                        )
                        .join(
                            Subject,
                            and_(
                                Subject.tenant_id == SubjectOffering.tenant_id,
                                Subject.id == SubjectOffering.subject_id,
                            ),
                        )
                        .where(
                            TeacherAssignment.tenant_id == tenant_id,
                            TeacherAssignment.active.is_(True),
                            SubjectOffering.active.is_(True),
                            Subject.active.is_(True),
                            SubjectOffering.section_id.in_(coord_secs),
                        )
                    ).all()
                )

        if "subject_teacher" in roles:
            taught_offs = self.taught_offering_ids(tenant_id, actor_id)
            if taught_offs:
                visible.update(
                    self.session.scalars(
                        select(TeacherAssignment.user_id).where(
                            TeacherAssignment.tenant_id == tenant_id,
                            TeacherAssignment.offering_id.in_(taught_offs),
                            TeacherAssignment.active.is_(True),
                        )
                    ).all()
                )
                visible.update(
                    self.session.scalars(
                        select(ClassCoordinator.user_id)
                        .join(
                            SubjectOffering,
                            and_(
                                SubjectOffering.tenant_id == ClassCoordinator.tenant_id,
                                SubjectOffering.section_id == ClassCoordinator.section_id,
                            ),
                        )
                        .where(
                            ClassCoordinator.tenant_id == tenant_id,
                            ClassCoordinator.active.is_(True),
                            SubjectOffering.id.in_(taught_offs),
                            SubjectOffering.active.is_(True),
                        )
                    ).all()
                )
        return visible

    def can_view_faculty(
        self,
        tenant_id: UUID,
        actor_user_id: UUID,
        faculty_user_id: UUID,
        roles: frozenset[str],
    ) -> bool:
        faculty_roles = frozenset(
            {
                InstitutionRole.department_head,
                InstitutionRole.class_coordinator,
                InstitutionRole.subject_teacher,
            }
        )
        member = get_tenant_member(self.session, tenant_id, faculty_user_id)
        if member is None or not any(r in faculty_roles for r in member.roles):
            return False
        if member.status == MembershipStatus.active and member.account_status.value == "active":
            return faculty_user_id in self.visible_faculty_ids(
                tenant_id, actor_user_id, roles
            )
        if (
            "department_head" in roles
            and member.status == MembershipStatus.invited
            and member.account_status.value != "disabled"
        ):
            return self.department_has_primary_faculty(
                tenant_id, actor_user_id, faculty_user_id
            )
        return False


def _dto(cls: type[T], row: Any) -> T:
    return cls.model_validate(row, from_attributes=True)


class SqlAcademicRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def lock_resource(self, tenant_id: UUID, kind: str, resource_id: UUID) -> None:
        if kind == "institution":
            self.session.scalar(
                select(Institution.tenant_id)
                .where(Institution.tenant_id == tenant_id)
                .with_for_update()
            )
            return
        model = _ENTITY_MODELS.get(kind)
        if model is not None:
            self.session.scalar(
                select(model.id)
                .where(model.tenant_id == tenant_id, model.id == resource_id)
                .with_for_update()
            )
            return
        if kind == "guardian_link":
            self.session.scalars(
                select(GuardianLink.user_id)
                .where(
                    GuardianLink.tenant_id == tenant_id,
                    GuardianLink.student_id == resource_id,
                )
                .order_by(GuardianLink.user_id)
                .with_for_update()
            ).all()

    def _get(
        self, model: type[Any], tenant_id: UUID, entity_id: UUID
    ) -> Any | None:
        return self.session.scalar(
            select(model)
            .where(model.tenant_id == tenant_id, model.id == entity_id)
            .execution_options(populate_existing=True)
        )

    def _paginate(
        self,
        stmt: Any,
        model: type[Any],
        dto_cls: type[T],
        cursor: UUID | None,
        limit: int,
        *,
        cursor_col: Any | None = None,
    ) -> Page[T]:
        return self._paginate_mapped(
            stmt,
            model,
            lambda page_rows: tuple(_dto(dto_cls, row) for row in page_rows),
            cursor,
            limit,
            cursor_col=cursor_col,
        )

    def _paginate_mapped(
        self,
        stmt: Any,
        model: type[Any],
        mapper: Any,
        cursor: UUID | None,
        limit: int,
        *,
        cursor_col: Any | None = None,
    ) -> Page[Any]:
        key_col = cursor_col or model.id
        if cursor is not None:
            stmt = stmt.where(key_col > cursor)
        rows = list(self.session.scalars(stmt.order_by(key_col).limit(limit + 1)))
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = (
            str(getattr(page_rows[-1], key_col.key))
            if has_more and page_rows
            else None
        )
        return Page(
            items=tuple(mapper(page_rows)),
            next_cursor=next_cursor,
        )

    def _hydrate_departments(
        self, tenant_id: UUID, rows: list[Department]
    ) -> tuple[DepartmentSummary, ...]:
        campus_names = self._name_map(
            Campus,
            tenant_id,
            {r.campus_id for r in rows if r.campus_id is not None},
        )
        return tuple(
            DepartmentSummary(
                tenant_id=r.tenant_id,
                id=r.id,
                name=r.name,
                campus_id=r.campus_id,
                campus_name=campus_names.get(r.campus_id) if r.campus_id else None,
                active=r.active,
            )
            for r in rows
        )

    def _hydrate_sections(
        self, tenant_id: UUID, rows: list[Section]
    ) -> tuple[SectionSummary, ...]:
        sem_names = self._name_map(
            Semester, tenant_id, {r.semester_id for r in rows}
        )
        prog_names = self._name_map(
            Programme,
            tenant_id,
            {r.programme_id for r in rows if r.programme_id is not None},
        )
        return tuple(
            SectionSummary(
                tenant_id=r.tenant_id,
                id=r.id,
                name=r.name,
                semester_id=r.semester_id,
                semester_name=sem_names.get(r.semester_id),
                programme_id=r.programme_id,
                programme_name=prog_names.get(r.programme_id) if r.programme_id else None,
                active=r.active,
            )
            for r in rows
        )

    def _hydrate_offerings(
        self, tenant_id: UUID, rows: list[SubjectOffering]
    ) -> tuple[SubjectOfferingSummary, ...]:
        sec_names = self._name_map(
            Section, tenant_id, {r.section_id for r in rows}
        )
        sub_names = self._name_map(
            Subject, tenant_id, {r.subject_id for r in rows}
        )
        return tuple(
            SubjectOfferingSummary(
                tenant_id=r.tenant_id,
                id=r.id,
                name=r.name,
                section_id=r.section_id,
                section_name=sec_names.get(r.section_id),
                subject_id=r.subject_id,
                subject_name=sub_names.get(r.subject_id),
                active=r.active,
            )
            for r in rows
        )

    def _get_dto(
        self, model: type[Any], tenant_id: UUID, entity_id: UUID, dto_cls: type[T]
    ) -> T | None:
        row = self._get(model, tenant_id, entity_id)
        return _dto(dto_cls, row) if row is not None else None

    def _create_dto(self, row: Any, dto_cls: type[T]) -> T:
        self.session.add(row)
        self.session.flush()
        return _dto(dto_cls, row)

    def _update_dto(
        self,
        model: type[Any],
        tenant_id: UUID,
        entity_id: UUID,
        dto_cls: type[T],
        fields: dict[str, Any],
    ) -> T | None:
        row = self._get(model, tenant_id, entity_id)
        if row is None:
            return None
        for attr, value in fields.items():
            setattr(row, attr, value)
        self.session.flush()
        return _dto(dto_cls, row)

    def _set_active(
        self,
        model: type[Any],
        tenant_id: UUID,
        entity_id: UUID,
        active: bool,
        dto_cls: type[T],
    ) -> T | None:
        return self._update_dto(model, tenant_id, entity_id, dto_cls, {"active": active})

    def _has_active_child(
        self, model: type[Any], tenant_id: UUID, column: Any, parent_id: UUID
    ) -> bool:
        return (
            self.session.scalar(
                select(model.id)
                .where(
                    model.tenant_id == tenant_id,
                    column == parent_id,
                    model.active.is_(True),
                )
                .limit(1)
            )
            is not None
        )

    def get_institution(self, tenant_id: UUID) -> InstitutionInfo | None:
        row = self.session.scalar(
            select(Institution)
            .where(Institution.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
        return _dto(InstitutionInfo, row) if row is not None else None

    def update_institution(
        self, tenant_id: UUID, *, name: str
    ) -> InstitutionInfo | None:
        row = self.session.scalar(
            select(Institution)
            .where(Institution.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
        if row is None:
            return None
        row.name = name
        self.session.flush()
        return _dto(InstitutionInfo, row)

    def list_campuses(
        self,
        tenant_id: UUID,
        *,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[CampusSummary]:
        stmt = select(Campus).where(Campus.tenant_id == tenant_id)
        if active is not None:
            stmt = stmt.where(Campus.active.is_(active))
        return self._paginate(stmt, Campus, CampusSummary, cursor, limit)

    def get_campus(self, tenant_id: UUID, campus_id: UUID) -> CampusSummary | None:
        return self._get_dto(Campus, tenant_id, campus_id, CampusSummary)

    def create_campus(
        self, tenant_id: UUID, campus_id: UUID, name: str
    ) -> CampusSummary:
        return self._create_dto(
            Campus(tenant_id=tenant_id, id=campus_id, name=name, active=True),
            CampusSummary,
        )

    def update_campus(
        self, tenant_id: UUID, campus_id: UUID, *, name: str | None = None
    ) -> CampusSummary | None:
        return self._update_dto(
            Campus,
            tenant_id,
            campus_id,
            CampusSummary,
            {"name": name} if name is not None else {},
        )

    def set_campus_active(
        self, tenant_id: UUID, campus_id: UUID, active: bool
    ) -> CampusSummary | None:
        return self._set_active(Campus, tenant_id, campus_id, active, CampusSummary)

    def has_active_campus_children(self, tenant_id: UUID, campus_id: UUID) -> bool:
        return self._has_active_child(
            Department, tenant_id, Department.campus_id, campus_id
        )

    def list_departments(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        campus_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[DepartmentSummary]:
        stmt = select(Department).where(Department.tenant_id == tenant_id)
        if actor_id is not None:
            stmt = stmt.join(
                DepartmentHead,
                and_(
                    DepartmentHead.tenant_id == Department.tenant_id,
                    DepartmentHead.department_id == Department.id,
                    DepartmentHead.user_id == actor_id,
                    DepartmentHead.active.is_(True),
                ),
            ).where(Department.active.is_(True))
        if campus_id is not None:
            stmt = stmt.where(Department.campus_id == campus_id)
        if active is not None:
            stmt = stmt.where(Department.active.is_(active))
        return self._paginate_mapped(
            stmt,
            Department,
            lambda rows: self._hydrate_departments(tenant_id, rows),
            cursor,
            limit,
        )

    def get_department(
        self, tenant_id: UUID, department_id: UUID
    ) -> DepartmentSummary | None:
        row = self._get(Department, tenant_id, department_id)
        return self._hydrate_departments(tenant_id, [row])[0] if row is not None else None

    def create_department(
        self,
        tenant_id: UUID,
        department_id: UUID,
        *,
        name: str,
        campus_id: UUID | None,
    ) -> DepartmentSummary:
        row = Department(
            tenant_id=tenant_id,
            id=department_id,
            name=name,
            campus_id=campus_id,
            active=True,
        )
        self.session.add(row)
        self.session.flush()
        return self._hydrate_departments(tenant_id, [row])[0]

    def update_department(
        self,
        tenant_id: UUID,
        department_id: UUID,
        *,
        name: str | None = None,
        campus_id: UUID | None = None,
        update_campus: bool = False,
    ) -> DepartmentSummary | None:
        row = self._get(Department, tenant_id, department_id)
        if row is None:
            return None
        if name is not None:
            row.name = name
        if update_campus:
            row.campus_id = campus_id
        self.session.flush()
        return self._hydrate_departments(tenant_id, [row])[0]

    def set_department_active(
        self, tenant_id: UUID, department_id: UUID, active: bool
    ) -> DepartmentSummary | None:
        row = self._get(Department, tenant_id, department_id)
        if row is None:
            return None
        row.active = active
        self.session.flush()
        return self._hydrate_departments(tenant_id, [row])[0]

    def has_active_department_children(
        self, tenant_id: UUID, department_id: UUID
    ) -> bool:
        return (
            self.session.scalar(
                select(literal(True)).where(
                    or_(
                        select(Programme.id)
                        .where(
                            Programme.tenant_id == tenant_id,
                            Programme.department_id == department_id,
                            Programme.active.is_(True),
                        )
                        .exists(),
                        select(Subject.id)
                        .where(
                            Subject.tenant_id == tenant_id,
                            Subject.department_id == department_id,
                            Subject.active.is_(True),
                        )
                        .exists(),
                    )
                )
            )
            is True
        )

    def list_programmes(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        department_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[ProgrammeSummary]:
        stmt = select(Programme).where(Programme.tenant_id == tenant_id)
        if actor_id is not None:
            stmt = _dept_head_scope(stmt, Programme, actor_id)
        if department_id is not None:
            stmt = stmt.where(Programme.department_id == department_id)
        if active is not None:
            stmt = stmt.where(Programme.active.is_(active))
        return self._paginate(stmt, Programme, ProgrammeSummary, cursor, limit)

    def get_programme(
        self, tenant_id: UUID, programme_id: UUID
    ) -> ProgrammeSummary | None:
        return self._get_dto(Programme, tenant_id, programme_id, ProgrammeSummary)

    def create_programme(
        self,
        tenant_id: UUID,
        programme_id: UUID,
        *,
        name: str,
        department_id: UUID | None,
    ) -> ProgrammeSummary:
        return self._create_dto(
            Programme(
                tenant_id=tenant_id,
                id=programme_id,
                name=name,
                department_id=department_id,
                active=True,
            ),
            ProgrammeSummary,
        )

    def update_programme(
        self,
        tenant_id: UUID,
        programme_id: UUID,
        *,
        name: str | None = None,
        department_id: UUID | None = None,
        update_department: bool = False,
    ) -> ProgrammeSummary | None:
        fields: dict[str, Any] = {}
        if name is not None:
            fields["name"] = name
        if update_department:
            fields["department_id"] = department_id
        return self._update_dto(
            Programme, tenant_id, programme_id, ProgrammeSummary, fields
        )

    def set_programme_active(
        self, tenant_id: UUID, programme_id: UUID, active: bool
    ) -> ProgrammeSummary | None:
        return self._set_active(
            Programme, tenant_id, programme_id, active, ProgrammeSummary
        )

    def has_active_programme_children(
        self, tenant_id: UUID, programme_id: UUID
    ) -> bool:
        return self._has_active_child(
            Section, tenant_id, Section.programme_id, programme_id
        )

    def list_academic_years(
        self,
        tenant_id: UUID,
        *,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[AcademicYearSummary]:
        stmt = select(AcademicYear).where(AcademicYear.tenant_id == tenant_id)
        if active is not None:
            stmt = stmt.where(AcademicYear.active.is_(active))
        return self._paginate(stmt, AcademicYear, AcademicYearSummary, cursor, limit)

    def get_academic_year(
        self, tenant_id: UUID, academic_year_id: UUID
    ) -> AcademicYearSummary | None:
        return self._get_dto(
            AcademicYear, tenant_id, academic_year_id, AcademicYearSummary
        )

    def create_academic_year(
        self, tenant_id: UUID, academic_year_id: UUID, name: str
    ) -> AcademicYearSummary:
        return self._create_dto(
            AcademicYear(
                tenant_id=tenant_id, id=academic_year_id, name=name, active=True
            ),
            AcademicYearSummary,
        )

    def update_academic_year(
        self, tenant_id: UUID, academic_year_id: UUID, *, name: str | None = None
    ) -> AcademicYearSummary | None:
        return self._update_dto(
            AcademicYear,
            tenant_id,
            academic_year_id,
            AcademicYearSummary,
            {"name": name} if name is not None else {},
        )

    def set_academic_year_active(
        self, tenant_id: UUID, academic_year_id: UUID, active: bool
    ) -> AcademicYearSummary | None:
        return self._set_active(
            AcademicYear, tenant_id, academic_year_id, active, AcademicYearSummary
        )

    def has_active_academic_year_children(
        self, tenant_id: UUID, academic_year_id: UUID
    ) -> bool:
        return self._has_active_child(
            Semester, tenant_id, Semester.academic_year_id, academic_year_id
        )

    def list_semesters(
        self,
        tenant_id: UUID,
        *,
        academic_year_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[SemesterSummary]:
        stmt = select(Semester).where(Semester.tenant_id == tenant_id)
        if academic_year_id is not None:
            stmt = stmt.where(Semester.academic_year_id == academic_year_id)
        if active is not None:
            stmt = stmt.where(Semester.active.is_(active))
        return self._paginate(stmt, Semester, SemesterSummary, cursor, limit)

    def get_semester(
        self, tenant_id: UUID, semester_id: UUID
    ) -> SemesterSummary | None:
        return self._get_dto(Semester, tenant_id, semester_id, SemesterSummary)

    def create_semester(
        self,
        tenant_id: UUID,
        semester_id: UUID,
        *,
        name: str,
        academic_year_id: UUID,
    ) -> SemesterSummary:
        return self._create_dto(
            Semester(
                tenant_id=tenant_id,
                id=semester_id,
                name=name,
                academic_year_id=academic_year_id,
                active=True,
            ),
            SemesterSummary,
        )

    def update_semester(
        self,
        tenant_id: UUID,
        semester_id: UUID,
        *,
        name: str | None = None,
        academic_year_id: UUID | None = None,
    ) -> SemesterSummary | None:
        fields: dict[str, Any] = {}
        if name is not None:
            fields["name"] = name
        if academic_year_id is not None:
            fields["academic_year_id"] = academic_year_id
        return self._update_dto(
            Semester, tenant_id, semester_id, SemesterSummary, fields
        )

    def set_semester_active(
        self, tenant_id: UUID, semester_id: UUID, active: bool
    ) -> SemesterSummary | None:
        return self._set_active(
            Semester, tenant_id, semester_id, active, SemesterSummary
        )

    def has_active_semester_children(
        self, tenant_id: UUID, semester_id: UUID
    ) -> bool:
        return self._has_active_child(
            Section, tenant_id, Section.semester_id, semester_id
        )

    def list_sections(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        roles: frozenset[str] = frozenset(),
        semester_id: UUID | None,
        programme_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[SectionSummary]:
        stmt = select(Section).where(Section.tenant_id == tenant_id)
        if actor_id is not None:
            filters = []
            if "department_head" in roles:
                directory = SqlInstitutionDirectory(
                    self.session,
                    identity_directory(self.session, SqlInstitutionStatus(self.session)),
                )
                headed = directory.headed_department_ids(tenant_id, actor_id)
                if headed:
                    filters.append(
                        Section.programme_id.in_(
                            select(Programme.id)
                            .join(
                                Department,
                                and_(
                                    Department.tenant_id == Programme.tenant_id,
                                    Department.id == Programme.department_id,
                                ),
                            )
                            .where(
                                Programme.tenant_id == tenant_id,
                                Programme.active.is_(True),
                                Programme.department_id.in_(headed),
                                Department.active.is_(True),
                            )
                        )
                    )
            if "class_coordinator" in roles:
                filters.append(
                    and_(
                        Section.active.is_(True),
                        Section.id.in_(
                            select(ClassCoordinator.section_id).where(
                                ClassCoordinator.tenant_id == tenant_id,
                                ClassCoordinator.user_id == actor_id,
                                ClassCoordinator.active.is_(True),
                            )
                        ),
                    )
                )
            if not filters:
                return Page[SectionSummary](items=(), next_cursor=None)
            stmt = (
                stmt.join(
                    Semester,
                    and_(
                        Semester.tenant_id == Section.tenant_id,
                        Semester.id == Section.semester_id,
                    ),
                )
                .join(
                    AcademicYear,
                    and_(
                        AcademicYear.tenant_id == Semester.tenant_id,
                        AcademicYear.id == Semester.academic_year_id,
                    ),
                )
                .where(
                    Semester.active.is_(True),
                    AcademicYear.active.is_(True),
                    or_(*filters),
                )
            )
        if semester_id is not None:
            stmt = stmt.where(Section.semester_id == semester_id)
        if programme_id is not None:
            stmt = stmt.where(Section.programme_id == programme_id)
        if active is not None:
            stmt = stmt.where(Section.active.is_(active))
        return self._paginate_mapped(
            stmt,
            Section,
            lambda rows: self._hydrate_sections(tenant_id, rows),
            cursor,
            limit,
        )

    def get_section(self, tenant_id: UUID, section_id: UUID) -> SectionSummary | None:
        row = self._get(Section, tenant_id, section_id)
        return self._hydrate_sections(tenant_id, [row])[0] if row is not None else None

    def create_section(
        self,
        tenant_id: UUID,
        section_id: UUID,
        *,
        name: str,
        semester_id: UUID,
        programme_id: UUID | None,
    ) -> SectionSummary:
        row = Section(
            tenant_id=tenant_id,
            id=section_id,
            name=name,
            semester_id=semester_id,
            programme_id=programme_id,
            active=True,
        )
        self.session.add(row)
        self.session.flush()
        return self._hydrate_sections(tenant_id, [row])[0]

    def update_section(
        self,
        tenant_id: UUID,
        section_id: UUID,
        *,
        name: str | None = None,
        semester_id: UUID | None = None,
        programme_id: UUID | None = None,
        update_programme: bool = False,
    ) -> SectionSummary | None:
        row = self._get(Section, tenant_id, section_id)
        if row is None:
            return None
        if name is not None:
            row.name = name
        if semester_id is not None:
            row.semester_id = semester_id
        if update_programme:
            row.programme_id = programme_id
        self.session.flush()
        return self._hydrate_sections(tenant_id, [row])[0]

    def set_section_active(
        self, tenant_id: UUID, section_id: UUID, active: bool
    ) -> SectionSummary | None:
        row = self._get(Section, tenant_id, section_id)
        if row is None:
            return None
        row.active = active
        self.session.flush()
        return self._hydrate_sections(tenant_id, [row])[0]

    def has_active_section_children(self, tenant_id: UUID, section_id: UUID) -> bool:
        return self._has_active_child(
            SubjectOffering, tenant_id, SubjectOffering.section_id, section_id
        )

    def list_subjects(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        department_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[SubjectSummary]:
        stmt = select(Subject).where(Subject.tenant_id == tenant_id)
        if actor_id is not None:
            stmt = _dept_head_scope(stmt, Subject, actor_id)
        if department_id is not None:
            stmt = stmt.where(Subject.department_id == department_id)
        if active is not None:
            stmt = stmt.where(Subject.active.is_(active))
        return self._paginate(stmt, Subject, SubjectSummary, cursor, limit)

    def get_subject(self, tenant_id: UUID, subject_id: UUID) -> SubjectSummary | None:
        return self._get_dto(Subject, tenant_id, subject_id, SubjectSummary)

    def create_subject(
        self,
        tenant_id: UUID,
        subject_id: UUID,
        *,
        name: str,
        department_id: UUID | None,
    ) -> SubjectSummary:
        return self._create_dto(
            Subject(
                tenant_id=tenant_id,
                id=subject_id,
                name=name,
                department_id=department_id,
                active=True,
            ),
            SubjectSummary,
        )

    def update_subject(
        self,
        tenant_id: UUID,
        subject_id: UUID,
        *,
        name: str | None = None,
        department_id: UUID | None = None,
        update_department: bool = False,
    ) -> SubjectSummary | None:
        fields: dict[str, Any] = {}
        if name is not None:
            fields["name"] = name
        if update_department:
            fields["department_id"] = department_id
        return self._update_dto(
            Subject, tenant_id, subject_id, SubjectSummary, fields
        )

    def set_subject_active(
        self, tenant_id: UUID, subject_id: UUID, active: bool
    ) -> SubjectSummary | None:
        return self._set_active(
            Subject, tenant_id, subject_id, active, SubjectSummary
        )

    def has_active_subject_children(self, tenant_id: UUID, subject_id: UUID) -> bool:
        return self._has_active_child(
            SubjectOffering, tenant_id, SubjectOffering.subject_id, subject_id
        )

    def list_offerings(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        roles: frozenset[str],
        section_id: UUID | None,
        subject_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[SubjectOfferingSummary]:
        stmt = select(SubjectOffering).where(SubjectOffering.tenant_id == tenant_id)
        if actor_id is not None:
            filters = []
            if "department_head" in roles:
                directory = SqlInstitutionDirectory(
                    self.session,
                    identity_directory(self.session, SqlInstitutionStatus(self.session)),
                )
                headed = directory.headed_department_ids(tenant_id, actor_id)
                if headed:
                    filters.append(
                        and_(
                            Subject.department_id.in_(headed),
                            Programme.department_id.in_(headed),
                        )
                    )
            if "class_coordinator" in roles:
                filters.append(
                    and_(
                        SubjectOffering.active.is_(True),
                        SubjectOffering.section_id.in_(
                            select(ClassCoordinator.section_id).where(
                                ClassCoordinator.tenant_id == tenant_id,
                                ClassCoordinator.user_id == actor_id,
                                ClassCoordinator.active.is_(True),
                            )
                        ),
                    )
                )
            if "subject_teacher" in roles:
                filters.append(
                    and_(
                        SubjectOffering.active.is_(True),
                        SubjectOffering.id.in_(
                            select(TeacherAssignment.offering_id).where(
                                TeacherAssignment.tenant_id == tenant_id,
                                TeacherAssignment.user_id == actor_id,
                                TeacherAssignment.active.is_(True),
                            )
                        ),
                    )
                )
            if "student" in roles:
                filters.append(
                    and_(
                        SubjectOffering.active.is_(True),
                        SubjectOffering.id.in_(
                            select(StudentEnrolment.offering_id).where(
                                StudentEnrolment.tenant_id == tenant_id,
                                StudentEnrolment.user_id == actor_id,
                                StudentEnrolment.active.is_(True),
                            )
                        ),
                    )
                )
            if not filters:
                return Page(items=(), next_cursor=None)
            stmt = _active_section_chain(
                stmt.join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
            ).join(
                Subject,
                and_(
                    Subject.tenant_id == SubjectOffering.tenant_id,
                    Subject.id == SubjectOffering.subject_id,
                ),
            ).where(
                Subject.active.is_(True),
                or_(*filters),
            )
        if section_id is not None:
            stmt = stmt.where(SubjectOffering.section_id == section_id)
        if subject_id is not None:
            stmt = stmt.where(SubjectOffering.subject_id == subject_id)
        if active is not None:
            stmt = stmt.where(SubjectOffering.active.is_(active))
        return self._paginate_mapped(
            stmt,
            SubjectOffering,
            lambda rows: self._hydrate_offerings(tenant_id, rows),
            cursor,
            limit,
        )

    def get_offering(
        self, tenant_id: UUID, offering_id: UUID
    ) -> SubjectOfferingSummary | None:
        row = self._get(SubjectOffering, tenant_id, offering_id)
        return self._hydrate_offerings(tenant_id, [row])[0] if row is not None else None

    def create_offering(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        *,
        name: str,
        section_id: UUID,
        subject_id: UUID,
    ) -> SubjectOfferingSummary:
        row = SubjectOffering(
            tenant_id=tenant_id,
            id=offering_id,
            name=name,
            section_id=section_id,
            subject_id=subject_id,
            active=True,
        )
        self.session.add(row)
        self.session.flush()
        return self._hydrate_offerings(tenant_id, [row])[0]

    def update_offering(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        *,
        name: str | None = None,
        section_id: UUID | None = None,
        subject_id: UUID | None = None,
    ) -> SubjectOfferingSummary | None:
        row = self._get(SubjectOffering, tenant_id, offering_id)
        if row is None:
            return None
        if name is not None:
            row.name = name
        if section_id is not None:
            row.section_id = section_id
        if subject_id is not None:
            row.subject_id = subject_id
        self.session.flush()
        return self._hydrate_offerings(tenant_id, [row])[0]

    def set_offering_active(
        self, tenant_id: UUID, offering_id: UUID, active: bool
    ) -> SubjectOfferingSummary | None:
        row = self._get(SubjectOffering, tenant_id, offering_id)
        if row is None:
            return None
        row.active = active
        self.session.flush()
        return self._hydrate_offerings(tenant_id, [row])[0]

    def has_duplicate_offering(
        self,
        tenant_id: UUID,
        *,
        section_id: UUID,
        subject_id: UUID,
        name: str,
        exclude_id: UUID | None = None,
    ) -> bool:
        self.session.scalar(
            select(Section.id)
            .where(Section.tenant_id == tenant_id, Section.id == section_id)
            .with_for_update()
        )
        stmt = select(SubjectOffering.id).where(
            SubjectOffering.tenant_id == tenant_id,
            SubjectOffering.section_id == section_id,
            SubjectOffering.subject_id == subject_id,
            func.lower(func.btrim(SubjectOffering.name)) == name.strip().lower(),
        )
        if exclude_id is not None:
            stmt = stmt.where(SubjectOffering.id != exclude_id)
        return self.session.scalar(stmt.limit(1)) is not None

    def _list_assignments(
        self,
        model: type[Any],
        tenant_id: UUID,
        target_col: Any,
        target_id: UUID,
        dto_cls: type[T],
        *,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[T]:
        stmt = select(model).where(
            model.tenant_id == tenant_id, target_col == target_id
        )
        if active is not None:
            stmt = stmt.where(model.active.is_(active))
        return self._paginate(stmt, model, dto_cls, cursor, limit, cursor_col=model.user_id)

    def _assign_member_target(
        self,
        model: type[Any],
        tenant_id: UUID,
        target_col: Any,
        target_field: str,
        target_id: UUID,
        user_id: UUID,
        dto_cls: type[T],
    ) -> T:
        existing = self.session.scalar(
            select(model)
            .where(
                model.tenant_id == tenant_id,
                model.user_id == user_id,
                target_col == target_id,
            )
            .with_for_update()
        )
        if existing is not None:
            if existing.active:
                raise AccessError(
                    409, "duplicate_record", "Assignment is already active"
                )
            existing.active = True
            row = existing
        else:
            row = model(
                tenant_id=tenant_id,
                user_id=user_id,
                **{target_field: target_id, "active": True},
            )
            self.session.add(row)
        self.session.flush()
        return _dto(dto_cls, row)

    def _revoke_member_target(
        self,
        model: type[Any],
        tenant_id: UUID,
        target_col: Any,
        target_id: UUID,
        user_id: UUID,
        dto_cls: type[T],
    ) -> T | None:
        existing = self.session.scalar(
            select(model)
            .where(
                model.tenant_id == tenant_id,
                model.user_id == user_id,
                target_col == target_id,
            )
            .with_for_update()
        )
        if existing is None or not existing.active:
            return None
        existing.active = False
        self.session.flush()
        return _dto(dto_cls, existing)

    def list_department_heads(
        self, tenant_id: UUID, department_id: UUID, *, active: bool | None, cursor: UUID | None, limit: int
    ) -> Page[DepartmentHeadSummary]:
        return self._list_assignments(DepartmentHead, tenant_id, DepartmentHead.department_id, department_id, DepartmentHeadSummary, active=active, cursor=cursor, limit=limit)

    def assign_department_head(
        self, tenant_id: UUID, department_id: UUID, user_id: UUID
    ) -> DepartmentHeadSummary:
        return self._assign_member_target(DepartmentHead, tenant_id, DepartmentHead.department_id, "department_id", department_id, user_id, DepartmentHeadSummary)

    def revoke_department_head(
        self, tenant_id: UUID, department_id: UUID, user_id: UUID
    ) -> DepartmentHeadSummary | None:
        return self._revoke_member_target(DepartmentHead, tenant_id, DepartmentHead.department_id, department_id, user_id, DepartmentHeadSummary)

    def list_section_coordinators(
        self, tenant_id: UUID, section_id: UUID, *, active: bool | None, cursor: UUID | None, limit: int
    ) -> Page[ClassCoordinatorSummary]:
        return self._list_assignments(ClassCoordinator, tenant_id, ClassCoordinator.section_id, section_id, ClassCoordinatorSummary, active=active, cursor=cursor, limit=limit)

    def assign_section_coordinator(
        self, tenant_id: UUID, section_id: UUID, user_id: UUID
    ) -> ClassCoordinatorSummary:
        return self._assign_member_target(ClassCoordinator, tenant_id, ClassCoordinator.section_id, "section_id", section_id, user_id, ClassCoordinatorSummary)

    def revoke_section_coordinator(
        self, tenant_id: UUID, section_id: UUID, user_id: UUID
    ) -> ClassCoordinatorSummary | None:
        return self._revoke_member_target(ClassCoordinator, tenant_id, ClassCoordinator.section_id, section_id, user_id, ClassCoordinatorSummary)

    def list_offering_teachers(
        self, tenant_id: UUID, offering_id: UUID, *, active: bool | None, cursor: UUID | None, limit: int
    ) -> Page[OfferingAssignmentSummary]:
        return self._list_assignments(TeacherAssignment, tenant_id, TeacherAssignment.offering_id, offering_id, OfferingAssignmentSummary, active=active, cursor=cursor, limit=limit)

    def assign_offering_teacher(
        self, tenant_id: UUID, offering_id: UUID, user_id: UUID
    ) -> OfferingAssignmentSummary:
        return self._assign_member_target(TeacherAssignment, tenant_id, TeacherAssignment.offering_id, "offering_id", offering_id, user_id, OfferingAssignmentSummary)

    def revoke_offering_teacher(
        self, tenant_id: UUID, offering_id: UUID, user_id: UUID
    ) -> OfferingAssignmentSummary | None:
        return self._revoke_member_target(TeacherAssignment, tenant_id, TeacherAssignment.offering_id, offering_id, user_id, OfferingAssignmentSummary)

    def list_offering_enrolments(
        self, tenant_id: UUID, offering_id: UUID, *, active: bool | None, cursor: UUID | None, limit: int
    ) -> Page[OfferingAssignmentSummary]:
        return self._list_assignments(StudentEnrolment, tenant_id, StudentEnrolment.offering_id, offering_id, OfferingAssignmentSummary, active=active, cursor=cursor, limit=limit)

    def enrol_student(
        self, tenant_id: UUID, offering_id: UUID, user_id: UUID
    ) -> OfferingAssignmentSummary:
        return self._assign_member_target(StudentEnrolment, tenant_id, StudentEnrolment.offering_id, "offering_id", offering_id, user_id, OfferingAssignmentSummary)

    def withdraw_student(
        self, tenant_id: UUID, offering_id: UUID, user_id: UUID
    ) -> OfferingAssignmentSummary | None:
        return self._revoke_member_target(StudentEnrolment, tenant_id, StudentEnrolment.offering_id, offering_id, user_id, OfferingAssignmentSummary)

    @staticmethod
    def _guardian_dto(row: GuardianLink) -> GuardianLinkSummary:
        return GuardianLinkSummary(
            tenant_id=row.tenant_id,
            guardian_user_id=row.user_id,
            student_user_id=row.student_id,
            active=row.active,
            verified_at=row.verified_at,
            consent_at=row.consent_at,
        )

    def list_guardian_links(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        active: bool | None,
        cursor: UUID | None,
        limit: int,
    ) -> Page[GuardianLinkSummary]:
        stmt = select(GuardianLink).where(GuardianLink.tenant_id == tenant_id)
        if actor_id is not None:
            stmt = stmt.where(
                or_(
                    GuardianLink.user_id == actor_id,
                    GuardianLink.student_id == actor_id,
                )
            )
        if active is not None:
            stmt = stmt.where(GuardianLink.active.is_(active))
        if cursor is not None:
            stmt = stmt.where(GuardianLink.student_id > cursor)
        rows = list(
            self.session.scalars(
                stmt.order_by(GuardianLink.student_id, GuardianLink.user_id).limit(
                    limit + 1
                )
            )
        )
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = str(page_rows[-1].student_id) if has_more and page_rows else None
        return Page[GuardianLinkSummary](
            items=tuple(self._guardian_dto(r) for r in page_rows),
            next_cursor=next_cursor,
        )

    def create_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLinkSummary:
        existing = self.session.scalar(
            select(GuardianLink)
            .where(
                GuardianLink.tenant_id == tenant_id,
                GuardianLink.user_id == guardian_user_id,
                GuardianLink.student_id == student_user_id,
            )
            .with_for_update()
        )
        if existing is not None:
            raise AccessError(
                409, "duplicate_record", "Guardian link already exists"
            )
        row = GuardianLink(
            tenant_id=tenant_id,
            user_id=guardian_user_id,
            student_id=student_user_id,
            active=False,
            verified_at=None,
            consent_at=None,
        )
        self.session.add(row)
        self.session.flush()
        return self._guardian_dto(row)

    def _get_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLink | None:
        return self.session.scalar(
            select(GuardianLink)
            .where(
                GuardianLink.tenant_id == tenant_id,
                GuardianLink.user_id == guardian_user_id,
                GuardianLink.student_id == student_user_id,
            )
            .with_for_update()
        )

    def verify_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLinkSummary | None:
        row = self._get_guardian_link(tenant_id, guardian_user_id, student_user_id)
        if row is None:
            return None
        row.verified_at = row.verified_at or datetime.now(UTC)
        self.session.flush()
        return self._guardian_dto(row)

    def consent_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLinkSummary | None:
        row = self._get_guardian_link(tenant_id, guardian_user_id, student_user_id)
        if row is None:
            return None
        row.consent_at = datetime.now(UTC)
        self.session.flush()
        return self._guardian_dto(row)

    def activate_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLinkSummary | None:
        row = self._get_guardian_link(tenant_id, guardian_user_id, student_user_id)
        if row is None:
            return None
        if row.verified_at is None or row.consent_at is None:
            raise AccessError(
                409,
                "verification_and_consent_required",
                "Guardian link requires both verification and student consent before activation",
            )
        row.active = True
        self.session.flush()
        return self._guardian_dto(row)

    def revoke_guardian_link(
        self, tenant_id: UUID, guardian_user_id: UUID, student_user_id: UUID
    ) -> GuardianLinkSummary | None:
        row = self._get_guardian_link(tenant_id, guardian_user_id, student_user_id)
        if row is None:
            return None
        row.active = False
        row.consent_at = None
        self.session.flush()
        return self._guardian_dto(row)

    # --- Student & Faculty Academic Profiles ---

    def _name_map(self, model: type[Any], tenant_id: UUID, ids: set[UUID]) -> dict[UUID, str]:
        if not ids:
            return {}
        rows = self.session.execute(
            select(model.id, model.name).where(
                model.tenant_id == tenant_id,
                model.id.in_(ids),
            )
        ).all()
        return {row.id: row.name for row in rows}

    def _build_student_summaries(
        self, tenant_id: UUID, members: list[Any]
    ) -> list[StudentProfileSummary]:
        if not members:
            return []
        user_ids = [m.user_id for m in members]
        profiles = {
            p.user_id: p
            for p in self.session.scalars(
                select(StudentProfile).where(
                    StudentProfile.tenant_id == tenant_id,
                    StudentProfile.user_id.in_(user_ids),
                )
            ).all()
        }
        emails = user_emails(self.session, user_ids)
        dept_names = self._name_map(
            Department,
            tenant_id,
            {p.department_id for p in profiles.values() if p.department_id is not None},
        )
        section_names = self._name_map(
            Section,
            tenant_id,
            {p.section_id for p in profiles.values() if p.section_id is not None},
        )
        year_names = self._name_map(
            AcademicYear,
            tenant_id,
            {p.academic_year_id for p in profiles.values() if p.academic_year_id is not None},
        )
        sem_names = self._name_map(
            Semester,
            tenant_id,
            {p.semester_id for p in profiles.values() if p.semester_id is not None},
        )
        result: list[StudentProfileSummary] = []
        for m in members:
            p = profiles.get(m.user_id)
            result.append(
                StudentProfileSummary(
                    tenant_id=tenant_id,
                    user_id=m.user_id,
                    display_name=m.display_name,
                    email=emails.get(m.user_id),
                    account_status=m.account_status.value,
                    membership_status=m.status.value,
                    roles=tuple(r.value for r in m.roles),
                    roll_number=p.roll_number if p else None,
                    department_id=p.department_id if p else None,
                    department_name=dept_names.get(p.department_id) if p and p.department_id else None,
                    section_id=p.section_id if p else None,
                    section_name=section_names.get(p.section_id) if p and p.section_id else None,
                    academic_year_id=p.academic_year_id if p else None,
                    academic_year_name=year_names.get(p.academic_year_id) if p and p.academic_year_id else None,
                    semester_id=p.semester_id if p else None,
                    semester_name=sem_names.get(p.semester_id) if p and p.semester_id else None,
                    phone=p.phone if p else None,
                    contact_email=p.contact_email if p else None,
                    guardian_contact=p.guardian_contact if p else None,
                    updated_at=p.updated_at if p else None,
                )
            )
        return result

    def list_student_profiles(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None = None,
        roles: frozenset[str] = frozenset(),
        q: str | None = None,
        department_id: UUID | None = None,
        section_id: UUID | None = None,
        academic_year_id: UUID | None = None,
        semester_id: UUID | None = None,
        status: MembershipStatus | None = None,
        cursor: UUID | None = None,
        limit: int = 50,
    ) -> Page[StudentProfileSummary]:
        if actor_id is not None:
            is_hod = "department_head" in roles
            allowed_statuses = (
                {MembershipStatus.active, MembershipStatus.invited}
                if is_hod
                else {MembershipStatus.active}
            )
            if status is not None and status not in allowed_statuses:
                return Page[StudentProfileSummary](items=(), next_cursor=None)
            directory = SqlInstitutionDirectory(
                self.session,
                identity_directory(self.session, SqlInstitutionStatus(self.session)),
            )
            active_visible = directory.visible_student_ids(tenant_id, actor_id, roles)
            invited_visible: set[UUID] = set()
            if is_hod and status in (None, MembershipStatus.invited):
                headed = directory.headed_department_ids(tenant_id, actor_id)
                invited_visible = directory._hod_visible_student_ids(
                    tenant_id, headed, primary_only=True
                )
            if not active_visible and not invited_visible:
                return Page[StudentProfileSummary](items=(), next_cursor=None)
            members = [
                m
                for m in list_tenant_members(self.session, tenant_id, status=status)
                if InstitutionRole.student in m.roles
                and (
                    (
                        m.status == MembershipStatus.active
                        and m.account_status.value == "active"
                        and m.user_id in active_visible
                    )
                    or (
                        is_hod
                        and m.status == MembershipStatus.invited
                        and m.account_status.value != "disabled"
                        and m.user_id in invited_visible
                    )
                )
            ]
        else:
            members = [
                m
                for m in list_tenant_members(self.session, tenant_id, status=status)
                if InstitutionRole.student in m.roles
            ]
        summaries = self._build_student_summaries(tenant_id, members)
        needle = q.strip().lower() if q and q.strip() else None
        filtered: list[StudentProfileSummary] = []
        for item in summaries:
            if department_id is not None and item.department_id != department_id:
                continue
            if section_id is not None and item.section_id != section_id:
                continue
            if academic_year_id is not None and item.academic_year_id != academic_year_id:
                continue
            if semester_id is not None and item.semester_id != semester_id:
                continue
            if needle is not None:
                haystack = " ".join(
                    v
                    for v in (
                        item.display_name,
                        item.email,
                        item.roll_number,
                        item.phone,
                        item.contact_email,
                    )
                    if v
                ).lower()
                if needle not in haystack:
                    continue
            if cursor is not None and item.user_id <= cursor:
                continue
            filtered.append(item)
        page_items = filtered[:limit]
        next_cursor = str(page_items[-1].user_id) if len(filtered) > limit and page_items else None
        return Page[StudentProfileSummary](items=tuple(page_items), next_cursor=next_cursor)

    def get_student_profile(
        self, tenant_id: UUID, user_id: UUID
    ) -> StudentProfileSummary | None:
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None or InstitutionRole.student not in member.roles:
            return None
        return self._build_student_summaries(tenant_id, [member])[0]

    def update_student_profile(
        self, tenant_id: UUID, user_id: UUID, body: StudentProfileUpdate
    ) -> StudentProfileSummary | None:
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None or InstitutionRole.student not in member.roles:
            return None
        if "display_name" in body.model_fields_set and body.display_name is not None:
            update_user_display_name(self.session, user_id, body.display_name)
        profile = self.session.scalar(
            select(StudentProfile)
            .where(
                StudentProfile.tenant_id == tenant_id,
                StudentProfile.user_id == user_id,
            )
            .with_for_update()
        )
        now = datetime.now(UTC)
        if profile is None:
            profile = StudentProfile(tenant_id=tenant_id, user_id=user_id, updated_at=now)
            self.session.add(profile)
        for field in (
            "roll_number",
            "department_id",
            "section_id",
            "academic_year_id",
            "semester_id",
            "phone",
            "contact_email",
            "guardian_contact",
        ):
            if field in body.model_fields_set:
                setattr(profile, field, getattr(body, field))
        profile.updated_at = now
        self.session.flush()
        refreshed = get_tenant_member(self.session, tenant_id, user_id)
        assert refreshed is not None
        return self._build_student_summaries(tenant_id, [refreshed])[0]

    def _build_faculty_summaries(
        self, tenant_id: UUID, members: list[Any]
    ) -> list[FacultyProfileSummary]:
        if not members:
            return []
        user_ids = [m.user_id for m in members]
        profiles = {
            p.user_id: p
            for p in self.session.scalars(
                select(FacultyProfile).where(
                    FacultyProfile.tenant_id == tenant_id,
                    FacultyProfile.user_id.in_(user_ids),
                )
            ).all()
        }
        emails = user_emails(self.session, user_ids)
        dept_names = self._name_map(
            Department,
            tenant_id,
            {p.department_id for p in profiles.values() if p.department_id is not None},
        )
        result: list[FacultyProfileSummary] = []
        for m in members:
            p = profiles.get(m.user_id)
            result.append(
                FacultyProfileSummary(
                    tenant_id=tenant_id,
                    user_id=m.user_id,
                    display_name=m.display_name,
                    email=emails.get(m.user_id),
                    account_status=m.account_status.value,
                    membership_status=m.status.value,
                    roles=tuple(r.value for r in m.roles),
                    employee_code=p.employee_code if p else None,
                    department_id=p.department_id if p else None,
                    department_name=dept_names.get(p.department_id) if p and p.department_id else None,
                    designation=p.designation if p else None,
                    phone=p.phone if p else None,
                    contact_email=p.contact_email if p else None,
                    office_location=p.office_location if p else None,
                    updated_at=p.updated_at if p else None,
                )
            )
        return result

    def list_faculty_profiles(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None = None,
        roles: frozenset[str] = frozenset(),
        q: str | None = None,
        department_id: UUID | None = None,
        role: InstitutionRole | None = None,
        status: MembershipStatus | None = None,
        cursor: UUID | None = None,
        limit: int = 50,
    ) -> Page[FacultyProfileSummary]:
        faculty_roles = frozenset(
            {
                InstitutionRole.department_head,
                InstitutionRole.class_coordinator,
                InstitutionRole.subject_teacher,
            }
        )
        if actor_id is not None:
            is_hod = "department_head" in roles
            allowed_statuses = (
                {MembershipStatus.active, MembershipStatus.invited}
                if is_hod
                else {MembershipStatus.active}
            )
            if status is not None and status not in allowed_statuses:
                return Page[FacultyProfileSummary](items=(), next_cursor=None)
            directory = SqlInstitutionDirectory(
                self.session,
                identity_directory(self.session, SqlInstitutionStatus(self.session)),
            )
            active_visible = directory.visible_faculty_ids(tenant_id, actor_id, roles)
            invited_visible: set[UUID] = set()
            if is_hod and status in (None, MembershipStatus.invited):
                headed = directory.headed_department_ids(tenant_id, actor_id)
                if headed:
                    invited_visible = set(
                        self.session.scalars(
                            select(FacultyProfile.user_id)
                            .join(
                                Department,
                                and_(
                                    Department.tenant_id == FacultyProfile.tenant_id,
                                    Department.id == FacultyProfile.department_id,
                                ),
                            )
                            .where(
                                FacultyProfile.tenant_id == tenant_id,
                                FacultyProfile.department_id.in_(headed),
                                Department.active.is_(True),
                            )
                        ).all()
                    )
            if not active_visible and not invited_visible:
                return Page[FacultyProfileSummary](items=(), next_cursor=None)
            members = [
                m
                for m in list_tenant_members(self.session, tenant_id, status=status)
                if any(r in faculty_roles for r in m.roles)
                and (role is None or role in m.roles)
                and (
                    (
                        m.status == MembershipStatus.active
                        and m.account_status.value == "active"
                        and m.user_id in active_visible
                    )
                    or (
                        is_hod
                        and m.status == MembershipStatus.invited
                        and m.account_status.value != "disabled"
                        and not any(
                            r
                            in {
                                InstitutionRole.institution_owner,
                                InstitutionRole.institution_admin,
                            }
                            for r in m.roles
                        )
                        and m.user_id in invited_visible
                    )
                )
            ]
        else:
            members = [
                m
                for m in list_tenant_members(self.session, tenant_id, status=status)
                if any(r in faculty_roles for r in m.roles)
                and (role is None or role in m.roles)
            ]
        summaries = self._build_faculty_summaries(tenant_id, members)
        needle = q.strip().lower() if q and q.strip() else None
        filtered: list[FacultyProfileSummary] = []
        for item in summaries:
            if department_id is not None and item.department_id != department_id:
                continue
            if needle is not None:
                haystack = " ".join(
                    v
                    for v in (
                        item.display_name,
                        item.email,
                        item.employee_code,
                        item.designation,
                        item.phone,
                        item.contact_email,
                    )
                    if v
                ).lower()
                if needle not in haystack:
                    continue
            if cursor is not None and item.user_id <= cursor:
                continue
            filtered.append(item)
        page_items = filtered[:limit]
        next_cursor = str(page_items[-1].user_id) if len(filtered) > limit and page_items else None
        return Page[FacultyProfileSummary](items=tuple(page_items), next_cursor=next_cursor)

    def get_faculty_profile(
        self, tenant_id: UUID, user_id: UUID
    ) -> FacultyProfileSummary | None:
        faculty_roles = frozenset(
            {
                InstitutionRole.department_head,
                InstitutionRole.class_coordinator,
                InstitutionRole.subject_teacher,
            }
        )
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None or not any(r in faculty_roles for r in member.roles):
            return None
        return self._build_faculty_summaries(tenant_id, [member])[0]

    def update_faculty_profile(
        self, tenant_id: UUID, user_id: UUID, body: FacultyProfileUpdate
    ) -> FacultyProfileSummary | None:
        faculty_roles = frozenset(
            {
                InstitutionRole.department_head,
                InstitutionRole.class_coordinator,
                InstitutionRole.subject_teacher,
            }
        )
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None or not any(r in faculty_roles for r in member.roles):
            return None
        if "display_name" in body.model_fields_set and body.display_name is not None:
            update_user_display_name(self.session, user_id, body.display_name)
        profile = self.session.scalar(
            select(FacultyProfile)
            .where(
                FacultyProfile.tenant_id == tenant_id,
                FacultyProfile.user_id == user_id,
            )
            .with_for_update()
        )
        now = datetime.now(UTC)
        if profile is None:
            profile = FacultyProfile(tenant_id=tenant_id, user_id=user_id, updated_at=now)
            self.session.add(profile)
        for field in (
            "employee_code",
            "department_id",
            "designation",
            "phone",
            "contact_email",
            "office_location",
        ):
            if field in body.model_fields_set:
                setattr(profile, field, getattr(body, field))
        profile.updated_at = now
        self.session.flush()
        refreshed = get_tenant_member(self.session, tenant_id, user_id)
        assert refreshed is not None
        return self._build_faculty_summaries(tenant_id, [refreshed])[0]

    # --- R4.2 Rosters & Faculty Responsibilities ---

    @staticmethod
    def _roster_sort_key(item: StudentProfileSummary) -> tuple[bool, str, str]:
        return (
            item.roll_number is None,
            (item.roll_number or "").lower(),
            item.display_name.lower(),
        )

    def _filter_and_paginate_roster(
        self,
        items: list[StudentProfileSummary],
        *,
        q: str | None,
        limit: int,
    ) -> Page[StudentProfileSummary]:
        needle = q.strip().lower() if q and q.strip() else None
        filtered: list[StudentProfileSummary] = []
        for item in items:
            if needle is not None:
                haystack = " ".join(
                    v
                    for v in (
                        item.display_name,
                        item.email,
                        item.roll_number,
                        item.phone,
                        item.contact_email,
                    )
                    if v
                ).lower()
                if needle not in haystack:
                    continue
            filtered.append(item)
        filtered.sort(key=self._roster_sort_key)
        page_items = filtered[:limit]
        next_cursor = (
            str(page_items[-1].user_id)
            if len(filtered) > limit and page_items
            else None
        )
        return Page[StudentProfileSummary](
            items=tuple(page_items), next_cursor=next_cursor
        )

    def list_section_roster(
        self,
        tenant_id: UUID,
        section_id: UUID,
        *,
        q: str | None = None,
        limit: int = 100,
    ) -> Page[StudentProfileSummary]:
        student_ids_in_section = set(
            self.session.scalars(
                select(StudentProfile.user_id).where(
                    StudentProfile.tenant_id == tenant_id,
                    StudentProfile.section_id == section_id,
                )
            ).all()
        )
        if not student_ids_in_section:
            return Page[StudentProfileSummary](items=(), next_cursor=None)
        members = [
            m
            for m in list_tenant_members(
                self.session, tenant_id, status=MembershipStatus.active
            )
            if InstitutionRole.student in m.roles and m.user_id in student_ids_in_section
        ]
        summaries = self._build_student_summaries(tenant_id, members)
        return self._filter_and_paginate_roster(summaries, q=q, limit=limit)

    def list_offering_roster(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        *,
        q: str | None = None,
        limit: int = 100,
    ) -> Page[StudentProfileSummary]:
        enrolled_ids = set(
            self.session.scalars(
                select(StudentEnrolment.user_id).where(
                    StudentEnrolment.tenant_id == tenant_id,
                    StudentEnrolment.offering_id == offering_id,
                    StudentEnrolment.active.is_(True),
                )
            ).all()
        )
        if not enrolled_ids:
            return Page[StudentProfileSummary](items=(), next_cursor=None)
        members = [
            m
            for m in list_tenant_members(
                self.session, tenant_id, status=MembershipStatus.active
            )
            if InstitutionRole.student in m.roles and m.user_id in enrolled_ids
        ]
        summaries = self._build_student_summaries(tenant_id, members)
        return self._filter_and_paginate_roster(summaries, q=q, limit=limit)

    def get_faculty_responsibilities(
        self, tenant_id: UUID, user_id: UUID
    ) -> FacultyResponsibilitiesSummary | None:
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None:
            return None

        headed_departments: tuple[DepartmentSummary, ...] = ()
        if InstitutionRole.department_head in member.roles:
            dept_rows = list(
                self.session.scalars(
                    select(Department)
                    .join(
                        DepartmentHead,
                        and_(
                            DepartmentHead.tenant_id == Department.tenant_id,
                            DepartmentHead.department_id == Department.id,
                        ),
                    )
                    .join(Institution, Institution.tenant_id == Department.tenant_id)
                    .where(
                        DepartmentHead.tenant_id == tenant_id,
                        DepartmentHead.user_id == user_id,
                        DepartmentHead.active.is_(True),
                        Department.active.is_(True),
                        Institution.active.is_(True),
                    )
                    .order_by(Department.name, Department.id)
                ).all()
            )
            headed_departments = self._hydrate_departments(tenant_id, dept_rows)

        homeroom_sections: list[AssignedSectionSummary] = []
        if InstitutionRole.class_coordinator in member.roles:
            sec_rows = self.session.execute(
                _active_section_chain(
                    select(
                        Section.id.label("section_id"),
                        Section.name.label("section_name"),
                        Semester.id.label("semester_id"),
                        Semester.name.label("semester_name"),
                        AcademicYear.id.label("academic_year_id"),
                        AcademicYear.name.label("academic_year_name"),
                        Programme.id.label("programme_id"),
                        Programme.name.label("programme_name"),
                        Department.id.label("department_id"),
                        Department.name.label("department_name"),
                    )
                    .select_from(ClassCoordinator)
                    .join(
                        Section,
                        and_(
                            Section.tenant_id == ClassCoordinator.tenant_id,
                            Section.id == ClassCoordinator.section_id,
                        ),
                    )
                )
                .outerjoin(
                    Department,
                    and_(
                        Department.tenant_id == Programme.tenant_id,
                        Department.id == Programme.department_id,
                    ),
                )
                .where(
                    ClassCoordinator.tenant_id == tenant_id,
                    ClassCoordinator.user_id == user_id,
                    ClassCoordinator.active.is_(True),
                )
                .order_by(AcademicYear.name, Semester.name, Section.name)
            ).all()
            homeroom_sections = [
                AssignedSectionSummary(
                    section_id=r.section_id,
                    section_name=r.section_name,
                    semester_id=r.semester_id,
                    semester_name=r.semester_name,
                    academic_year_id=r.academic_year_id,
                    academic_year_name=r.academic_year_name,
                    programme_id=r.programme_id,
                    programme_name=r.programme_name,
                    department_id=r.department_id,
                    department_name=r.department_name,
                )
                for r in sec_rows
            ]

        teaching_offerings: list[AssignedOfferingSummary] = []
        if InstitutionRole.subject_teacher in member.roles:
            off_rows = self.session.execute(
                _active_section_chain(
                    select(
                        SubjectOffering.id.label("offering_id"),
                        SubjectOffering.name.label("offering_name"),
                        Subject.id.label("subject_id"),
                        Subject.name.label("subject_name"),
                        Section.id.label("section_id"),
                        Section.name.label("section_name"),
                        Semester.id.label("semester_id"),
                        Semester.name.label("semester_name"),
                        AcademicYear.id.label("academic_year_id"),
                        AcademicYear.name.label("academic_year_name"),
                        Department.id.label("department_id"),
                        Department.name.label("department_name"),
                    )
                    .select_from(TeacherAssignment)
                    .join(
                        SubjectOffering,
                        and_(
                            SubjectOffering.tenant_id == TeacherAssignment.tenant_id,
                            SubjectOffering.id == TeacherAssignment.offering_id,
                        ),
                    )
                    .join(
                        Subject,
                        and_(
                            Subject.tenant_id == SubjectOffering.tenant_id,
                            Subject.id == SubjectOffering.subject_id,
                        ),
                    )
                    .join(
                        Section,
                        and_(
                            Section.tenant_id == SubjectOffering.tenant_id,
                            Section.id == SubjectOffering.section_id,
                        ),
                    )
                )
                .outerjoin(
                    Department,
                    and_(
                        Department.tenant_id == Subject.tenant_id,
                        Department.id == Subject.department_id,
                    ),
                )
                .where(
                    TeacherAssignment.tenant_id == tenant_id,
                    TeacherAssignment.user_id == user_id,
                    TeacherAssignment.active.is_(True),
                    SubjectOffering.active.is_(True),
                    Subject.active.is_(True),
                )
                .order_by(SubjectOffering.name, Section.name)
            ).all()
            teaching_offerings = [
                AssignedOfferingSummary(
                    offering_id=r.offering_id,
                    offering_name=r.offering_name,
                    subject_id=r.subject_id,
                    subject_name=r.subject_name,
                    section_id=r.section_id,
                    section_name=r.section_name,
                    semester_id=r.semester_id,
                    semester_name=r.semester_name,
                    academic_year_id=r.academic_year_id,
                    academic_year_name=r.academic_year_name,
                    department_id=r.department_id,
                    department_name=r.department_name,
                )
                for r in off_rows
            ]

        return FacultyResponsibilitiesSummary(
            tenant_id=tenant_id,
            user_id=user_id,
            headed_departments=headed_departments,
            homeroom_sections=tuple(homeroom_sections),
            teaching_offerings=tuple(teaching_offerings),
        )

    # --- R4.3 Classrooms & Announcements ---

    def _hydrate_assigned_offering_summaries(
        self, tenant_id: UUID, rows: Sequence[Any]
    ) -> list[AssignedOfferingSummary]:
        offering_ids = [r.offering_id for r in rows]
        teachers_by_offering: dict[UUID, list[str]] = {oid: [] for oid in offering_ids}
        if offering_ids:
            t_rows = self.session.execute(
                select(TeacherAssignment.offering_id, TeacherAssignment.user_id).where(
                    TeacherAssignment.tenant_id == tenant_id,
                    TeacherAssignment.offering_id.in_(offering_ids),
                    TeacherAssignment.active.is_(True),
                )
            ).all()
            t_names = user_display_names(
                self.session, list({tr.user_id for tr in t_rows})
            )
            for oid, uid in t_rows:
                name = t_names.get(uid)
                if name and name not in teachers_by_offering[oid]:
                    teachers_by_offering[oid].append(name)

        return [
            AssignedOfferingSummary(
                offering_id=r.offering_id,
                offering_name=r.offering_name,
                subject_id=r.subject_id,
                subject_name=r.subject_name,
                section_id=r.section_id,
                section_name=r.section_name,
                semester_id=r.semester_id,
                semester_name=r.semester_name,
                academic_year_id=r.academic_year_id,
                academic_year_name=r.academic_year_name,
                department_id=r.department_id,
                department_name=r.department_name,
                teacher_names=tuple(sorted(teachers_by_offering[r.offering_id])),
            )
            for r in rows
        ]

    def _query_offering_summaries(
        self, tenant_id: UUID, user_id: UUID, assignment_model: type[Any]
    ) -> list[AssignedOfferingSummary]:
        rows = self.session.execute(
            _active_section_chain(
                select(
                    SubjectOffering.id.label("offering_id"),
                    SubjectOffering.name.label("offering_name"),
                    Subject.id.label("subject_id"),
                    Subject.name.label("subject_name"),
                    Section.id.label("section_id"),
                    Section.name.label("section_name"),
                    Semester.id.label("semester_id"),
                    Semester.name.label("semester_name"),
                    AcademicYear.id.label("academic_year_id"),
                    AcademicYear.name.label("academic_year_name"),
                    Department.id.label("department_id"),
                    Department.name.label("department_name"),
                )
                .select_from(assignment_model)
                .join(
                    SubjectOffering,
                    and_(
                        SubjectOffering.tenant_id == assignment_model.tenant_id,
                        SubjectOffering.id == assignment_model.offering_id,
                    ),
                )
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
            )
            .outerjoin(
                Department,
                and_(
                    Department.tenant_id == Subject.tenant_id,
                    Department.id == Subject.department_id,
                ),
            )
            .where(
                assignment_model.tenant_id == tenant_id,
                assignment_model.user_id == user_id,
                assignment_model.active.is_(True),
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
            )
            .order_by(SubjectOffering.name, Section.name)
        ).all()
        return self._hydrate_assigned_offering_summaries(tenant_id, rows)

    def get_my_classrooms(
        self, tenant_id: UUID, user_id: UUID
    ) -> MyClassroomsSummary | None:
        member = get_tenant_member(self.session, tenant_id, user_id)
        if member is None:
            return None
        teaching = (
            self._query_offering_summaries(tenant_id, user_id, TeacherAssignment)
            if InstitutionRole.subject_teacher in member.roles
            else []
        )
        enrolled = (
            self._query_offering_summaries(tenant_id, user_id, StudentEnrolment)
            if InstitutionRole.student in member.roles
            else []
        )
        homeroom_section: AssignedSectionSummary | None = None
        homeroom_teacher_names: tuple[str, ...] = ()
        if InstitutionRole.student in member.roles:
            sec_id = self.session.scalar(
                select(StudentProfile.section_id).where(
                    StudentProfile.tenant_id == tenant_id,
                    StudentProfile.user_id == user_id,
                )
            )
            if sec_id is not None:
                sec_row = self.session.execute(
                    _active_section_chain(
                        select(
                            Section.id.label("section_id"),
                            Section.name.label("section_name"),
                            Semester.id.label("semester_id"),
                            Semester.name.label("semester_name"),
                            AcademicYear.id.label("academic_year_id"),
                            AcademicYear.name.label("academic_year_name"),
                            Programme.id.label("programme_id"),
                            Programme.name.label("programme_name"),
                            Department.id.label("department_id"),
                            Department.name.label("department_name"),
                        )
                    )
                    .outerjoin(
                        Department,
                        and_(
                            Department.tenant_id == Programme.tenant_id,
                            Department.id == Programme.department_id,
                        ),
                    )
                    .where(Section.tenant_id == tenant_id, Section.id == sec_id)
                ).one_or_none()
                if sec_row is not None:
                    homeroom_section = AssignedSectionSummary(
                        section_id=sec_row.section_id,
                        section_name=sec_row.section_name,
                        semester_id=sec_row.semester_id,
                        semester_name=sec_row.semester_name,
                        academic_year_id=sec_row.academic_year_id,
                        academic_year_name=sec_row.academic_year_name,
                        programme_id=sec_row.programme_id,
                        programme_name=sec_row.programme_name,
                        department_id=sec_row.department_id,
                        department_name=sec_row.department_name,
                    )
                coord_ids = list(
                    self.session.scalars(
                        select(ClassCoordinator.user_id).where(
                            ClassCoordinator.tenant_id == tenant_id,
                            ClassCoordinator.section_id == sec_id,
                            ClassCoordinator.active.is_(True),
                        )
                    ).all()
                )
                c_names = user_display_names(self.session, coord_ids)
                homeroom_teacher_names = tuple(
                    sorted(c_names[uid] for uid in coord_ids if uid in c_names)
                )

        return MyClassroomsSummary(
            tenant_id=tenant_id,
            user_id=user_id,
            teaching_offerings=tuple(teaching),
            enrolled_offerings=tuple(enrolled),
            homeroom_section=homeroom_section,
            homeroom_teacher_names=homeroom_teacher_names,
        )

    def _announcement_dto(
        self, row: ClassroomAnnouncement, names: dict[UUID, str]
    ) -> ClassroomAnnouncementSummary:
        return ClassroomAnnouncementSummary(
            tenant_id=row.tenant_id,
            id=row.id,
            offering_id=row.offering_id,
            author_user_id=row.author_user_id,
            author_name=names.get(row.author_user_id, "Faculty"),
            title=row.title,
            body=row.body,
            pinned=row.pinned,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def list_announcements(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        *,
        limit: int = 50,
    ) -> Page[ClassroomAnnouncementSummary]:
        rows = list(
            self.session.scalars(
                select(ClassroomAnnouncement)
                .where(
                    ClassroomAnnouncement.tenant_id == tenant_id,
                    ClassroomAnnouncement.offering_id == offering_id,
                )
                .order_by(
                    ClassroomAnnouncement.pinned.desc(),
                    ClassroomAnnouncement.created_at.desc(),
                )
                .limit(limit)
            ).all()
        )
        names = user_display_names(
            self.session, list({r.author_user_id for r in rows})
        )
        return Page[ClassroomAnnouncementSummary](
            items=tuple(self._announcement_dto(r, names) for r in rows),
            next_cursor=None,
        )

    def create_announcement(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        author_user_id: UUID,
        body: ClassroomAnnouncementCreate,
    ) -> ClassroomAnnouncementSummary:
        now = datetime.now(UTC)
        row = ClassroomAnnouncement(
            tenant_id=tenant_id,
            id=uuid4(),
            offering_id=offering_id,
            author_user_id=author_user_id,
            title=body.title,
            body=body.body,
            pinned=body.pinned,
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        self.session.flush()
        names = user_display_names(self.session, [author_user_id])
        return self._announcement_dto(row, names)

    def update_announcement(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        announcement_id: UUID,
        body: ClassroomAnnouncementUpdate,
    ) -> ClassroomAnnouncementSummary | None:
        row = self.session.scalar(
            select(ClassroomAnnouncement)
            .where(
                ClassroomAnnouncement.tenant_id == tenant_id,
                ClassroomAnnouncement.offering_id == offering_id,
                ClassroomAnnouncement.id == announcement_id,
            )
            .with_for_update()
        )
        if row is None:
            return None
        if "title" in body.model_fields_set and body.title is not None:
            row.title = body.title
        if "body" in body.model_fields_set and body.body is not None:
            row.body = body.body
        if "pinned" in body.model_fields_set and body.pinned is not None:
            row.pinned = body.pinned
        row.updated_at = datetime.now(UTC)
        self.session.flush()
        names = user_display_names(self.session, [row.author_user_id])
        return self._announcement_dto(row, names)

    def delete_announcement(
        self,
        tenant_id: UUID,
        offering_id: UUID,
        announcement_id: UUID,
    ) -> bool:
        row = self.session.scalar(
            select(ClassroomAnnouncement)
            .where(
                ClassroomAnnouncement.tenant_id == tenant_id,
                ClassroomAnnouncement.offering_id == offering_id,
                ClassroomAnnouncement.id == announcement_id,
            )
            .with_for_update()
        )
        if row is None:
            return False
        self.session.delete(row)
        self.session.flush()
        return True

    def _scoped_department_ids(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        department_id: UUID | None,
    ) -> list[UUID]:
        if actor_id is not None:
            directory = SqlInstitutionDirectory(
                self.session,
                identity_directory(self.session, SqlInstitutionStatus(self.session)),
            )
            headed = list(directory.headed_department_ids(tenant_id, actor_id))
            if department_id is not None:
                if department_id not in headed:
                    raise AccessError(403, "forbidden", "Department is outside your scope")
                return [department_id]
            return headed
        if department_id is not None:
            dept = self._get(Department, tenant_id, department_id)
            if dept is None:
                return []
            return [department_id]
        return list(
            self.session.scalars(
                select(Department.id)
                .where(Department.tenant_id == tenant_id, Department.active.is_(True))
                .order_by(Department.name, Department.id)
            ).all()
        )

    def _department_offering_rows(
        self,
        tenant_id: UUID,
        dept_ids: Sequence[UUID],
        *,
        subject_id: UUID | None = None,
        offering_id: UUID | None = None,
    ) -> list[Any]:
        if not dept_ids:
            return []
        stmt = (
            _active_section_chain(
                select(
                    SubjectOffering.id.label("offering_id"),
                    SubjectOffering.name.label("offering_name"),
                    Subject.id.label("subject_id"),
                    Subject.name.label("subject_name"),
                    Section.id.label("section_id"),
                    Section.name.label("section_name"),
                    Semester.id.label("semester_id"),
                    Semester.name.label("semester_name"),
                    AcademicYear.id.label("academic_year_id"),
                    AcademicYear.name.label("academic_year_name"),
                    Department.id.label("department_id"),
                    Department.name.label("department_name"),
                )
                .select_from(SubjectOffering)
                .join(
                    Subject,
                    and_(
                        Subject.tenant_id == SubjectOffering.tenant_id,
                        Subject.id == SubjectOffering.subject_id,
                    ),
                )
                .join(
                    Section,
                    and_(
                        Section.tenant_id == SubjectOffering.tenant_id,
                        Section.id == SubjectOffering.section_id,
                    ),
                )
            )
            .join(
                Department,
                and_(
                    Department.tenant_id == Subject.tenant_id,
                    Department.id == Subject.department_id,
                ),
            )
            .where(
                SubjectOffering.tenant_id == tenant_id,
                SubjectOffering.active.is_(True),
                Subject.active.is_(True),
                Department.active.is_(True),
                Subject.department_id.in_(dept_ids),
                Programme.department_id.in_(dept_ids),
            )
            .order_by(Subject.name, Section.name, SubjectOffering.name)
        )
        if subject_id is not None:
            stmt = stmt.where(Subject.id == subject_id)
        if offering_id is not None:
            stmt = stmt.where(SubjectOffering.id == offering_id)
        return list(self.session.execute(stmt).all())

    def list_department_announcements(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        department_id: UUID | None = None,
        offering_id: UUID | None = None,
        subject_id: UUID | None = None,
        limit: int = 100,
    ) -> Page[DepartmentAnnouncementSummary]:
        dept_ids = self._scoped_department_ids(
            tenant_id, actor_id=actor_id, department_id=department_id
        )
        off_rows = self._department_offering_rows(
            tenant_id, dept_ids, subject_id=subject_id, offering_id=offering_id
        )
        if not off_rows:
            return Page[DepartmentAnnouncementSummary](items=(), next_cursor=None)
        off_meta = {r.offering_id: r for r in off_rows}
        ann_rows = list(
            self.session.scalars(
                select(ClassroomAnnouncement)
                .where(
                    ClassroomAnnouncement.tenant_id == tenant_id,
                    ClassroomAnnouncement.offering_id.in_(list(off_meta.keys())),
                )
                .order_by(
                    ClassroomAnnouncement.pinned.desc(),
                    ClassroomAnnouncement.created_at.desc(),
                )
                .limit(limit)
            ).all()
        )
        names = user_display_names(
            self.session, list({r.author_user_id for r in ann_rows})
        )
        items = tuple(
            DepartmentAnnouncementSummary(
                tenant_id=r.tenant_id,
                id=r.id,
                offering_id=r.offering_id,
                offering_name=off_meta[r.offering_id].offering_name,
                subject_id=off_meta[r.offering_id].subject_id,
                subject_name=off_meta[r.offering_id].subject_name,
                section_id=off_meta[r.offering_id].section_id,
                section_name=off_meta[r.offering_id].section_name,
                department_id=off_meta[r.offering_id].department_id,
                department_name=off_meta[r.offering_id].department_name,
                author_user_id=r.author_user_id,
                author_name=names.get(r.author_user_id, "Faculty"),
                title=r.title,
                body=r.body,
                pinned=r.pinned,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in ann_rows
        )
        return Page[DepartmentAnnouncementSummary](items=items, next_cursor=None)

    def list_department_materials(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        department_id: UUID | None = None,
        offering_id: UUID | None = None,
        subject_id: UUID | None = None,
        limit: int = 100,
    ) -> Page[DepartmentMaterialSummary]:
        from ..sources.models import Source, SourceVersion

        dept_ids = self._scoped_department_ids(
            tenant_id, actor_id=actor_id, department_id=department_id
        )
        off_rows = self._department_offering_rows(
            tenant_id, dept_ids, subject_id=subject_id, offering_id=offering_id
        )
        if not off_rows:
            return Page[DepartmentMaterialSummary](items=(), next_cursor=None)
        off_meta = {r.offering_id: r for r in off_rows}
        src_rows = list(
            self.session.execute(
                select(Source, SourceVersion)
                .outerjoin(
                    SourceVersion,
                    and_(
                        SourceVersion.tenant_id == Source.tenant_id,
                        SourceVersion.version_id == Source.latest_version_id,
                    ),
                )
                .where(
                    Source.tenant_id == tenant_id,
                    Source.offering_id.in_(list(off_meta.keys())),
                    Source.origin_kind == "teacher_resource",
                    Source.visibility == "offering_published",
                    Source.lifecycle_state == "active",
                )
                .order_by(Source.updated_at.desc())
                .limit(limit)
            ).all()
        )
        items = tuple(
            DepartmentMaterialSummary(
                tenant_id=src.tenant_id,
                source_id=src.source_id,
                title=src.title,
                folder_label=src.folder_label,
                input_format=ver.input_format if ver is not None else "unknown",
                original_filename=ver.original_filename if ver is not None else None,
                offering_id=src.offering_id,
                offering_name=off_meta[src.offering_id].offering_name,
                subject_id=off_meta[src.offering_id].subject_id,
                subject_name=off_meta[src.offering_id].subject_name,
                section_id=off_meta[src.offering_id].section_id,
                section_name=off_meta[src.offering_id].section_name,
                updated_at=src.updated_at,
            )
            for src, ver in src_rows
            if src.offering_id is not None and src.offering_id in off_meta
        )
        return Page[DepartmentMaterialSummary](items=items, next_cursor=None)

    def get_department_overview(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        roles: frozenset[str],
        department_id: UUID | None = None,
    ) -> DepartmentOverviewSummary:
        from ..assessments.repository import SqlAssessmentRepository
        from ..contracts import TenantContext
        from ..sources.models import Source

        dept_ids = self._scoped_department_ids(
            tenant_id, actor_id=actor_id, department_id=department_id
        )
        if not dept_ids:
            return DepartmentOverviewSummary(
                tenant_id=tenant_id,
                departments=(),
                faculty_count=0,
                invited_faculty_count=0,
                student_count=0,
                invited_student_count=0,
                sections_count=0,
                subjects_count=0,
                offerings_count=0,
                coordinator_assignments_count=0,
                teacher_assignments_count=0,
                published_materials_count=0,
                announcements_count=0,
                offerings_with_results=0,
                total_published_assessments=0,
                average_percentage=None,
                subjects=(),
                offerings=(),
                recent_announcements=(),
            )
        dept_rows = list(
            self.session.scalars(
                select(Department)
                .where(Department.tenant_id == tenant_id, Department.id.in_(dept_ids))
                .order_by(Department.name, Department.id)
            ).all()
        )
        departments = self._hydrate_departments(tenant_id, dept_rows)
        dept_names = {d.id: d.name for d in departments}

        faculty_page = self.list_faculty_profiles(
            tenant_id,
            actor_id=actor_id,
            roles=roles if actor_id is not None else frozenset({"institution_admin"}),
            department_id=department_id,
            limit=500,
        )
        faculty_count = sum(1 for f in faculty_page.items if f.membership_status == "active")
        invited_faculty_count = sum(
            1 for f in faculty_page.items if f.membership_status == "invited"
        )

        student_page = self.list_student_profiles(
            tenant_id,
            actor_id=actor_id,
            roles=roles if actor_id is not None else frozenset({"institution_admin"}),
            department_id=department_id,
            limit=500,
        )
        student_count = sum(1 for s in student_page.items if s.membership_status == "active")
        invited_student_count = sum(
            1 for s in student_page.items if s.membership_status == "invited"
        )

        sec_ids = list(
            self.session.scalars(
                _active_section_chain(select(Section.id))
                .where(
                    Section.tenant_id == tenant_id,
                    Programme.department_id.in_(dept_ids),
                    Programme.active.is_(True),
                )
            ).all()
        )
        coord_count = (
            int(
                self.session.scalar(
                    select(func.count())
                    .select_from(ClassCoordinator)
                    .where(
                        ClassCoordinator.tenant_id == tenant_id,
                        ClassCoordinator.section_id.in_(sec_ids),
                        ClassCoordinator.active.is_(True),
                    )
                )
                or 0
            )
            if sec_ids
            else 0
        )

        subj_rows = list(
            self.session.scalars(
                select(Subject)
                .where(
                    Subject.tenant_id == tenant_id,
                    Subject.active.is_(True),
                    Subject.department_id.in_(dept_ids),
                )
                .order_by(Subject.name, Subject.id)
            ).all()
        )
        off_rows = self._department_offering_rows(tenant_id, dept_ids)
        offerings = tuple(self._hydrate_assigned_offering_summaries(tenant_id, off_rows))
        offering_ids = [o.offering_id for o in offerings]

        enrol_counts: dict[UUID, int] = {}
        teacher_assignments_count = 0
        published_materials_count = 0
        announcements_count = 0
        if offering_ids:
            teacher_assignments_count = int(
                self.session.scalar(
                    select(func.count())
                    .select_from(TeacherAssignment)
                    .where(
                        TeacherAssignment.tenant_id == tenant_id,
                        TeacherAssignment.offering_id.in_(offering_ids),
                        TeacherAssignment.active.is_(True),
                    )
                )
                or 0
            )
            for oid, cnt in self.session.execute(
                select(StudentEnrolment.offering_id, func.count())
                .where(
                    StudentEnrolment.tenant_id == tenant_id,
                    StudentEnrolment.offering_id.in_(offering_ids),
                    StudentEnrolment.active.is_(True),
                )
                .group_by(StudentEnrolment.offering_id)
            ).all():
                enrol_counts[oid] = int(cnt)
            published_materials_count = int(
                self.session.scalar(
                    select(func.count())
                    .select_from(Source)
                    .where(
                        Source.tenant_id == tenant_id,
                        Source.offering_id.in_(offering_ids),
                        Source.origin_kind == "teacher_resource",
                        Source.visibility == "offering_published",
                        Source.lifecycle_state == "active",
                    )
                )
                or 0
            )
            announcements_count = int(
                self.session.scalar(
                    select(func.count())
                    .select_from(ClassroomAnnouncement)
                    .where(
                        ClassroomAnnouncement.tenant_id == tenant_id,
                        ClassroomAnnouncement.offering_id.in_(offering_ids),
                    )
                )
                or 0
            )

        subjects_overview: list[DepartmentSubjectOverview] = []
        for s in subj_rows:
            s_offs = [o for o in offerings if o.subject_id == s.id]
            s_teachers = sorted({t for o in s_offs for t in o.teacher_names})
            s_sections = sorted({o.section_name for o in s_offs})
            s_sems = sorted({o.semester_name for o in s_offs})
            subjects_overview.append(
                DepartmentSubjectOverview(
                    id=s.id,
                    name=s.name,
                    department_id=s.department_id,
                    department_name=dept_names.get(s.department_id) if s.department_id else None,
                    active=s.active,
                    offerings_count=len(s_offs),
                    enrolled_count=sum(enrol_counts.get(o.offering_id, 0) for o in s_offs),
                    section_names=tuple(s_sections),
                    semester_names=tuple(s_sems),
                    teacher_names=tuple(s_teachers),
                )
            )

        perf_context = TenantContext(
            tenant_id=tenant_id,
            actor_id=actor_id or UUID(int=0),
            roles=roles,
        )
        perf = SqlAssessmentRepository(self.session).get_institution_performance(
            perf_context,
            offering_ids=set(offering_ids),
        )
        recent = self.list_department_announcements(
            tenant_id,
            actor_id=actor_id,
            department_id=department_id,
            limit=5,
        )
        return DepartmentOverviewSummary(
            tenant_id=tenant_id,
            departments=departments,
            faculty_count=faculty_count,
            invited_faculty_count=invited_faculty_count,
            student_count=student_count,
            invited_student_count=invited_student_count,
            sections_count=len(sec_ids),
            subjects_count=len(subj_rows),
            offerings_count=len(offerings),
            coordinator_assignments_count=coord_count,
            teacher_assignments_count=teacher_assignments_count,
            published_materials_count=published_materials_count,
            announcements_count=announcements_count,
            offerings_with_results=perf.offerings_with_results,
            total_published_assessments=perf.total_published_assessments,
            average_percentage=perf.institution_average_percentage,
            subjects=tuple(subjects_overview),
            offerings=offerings,
            recent_announcements=recent.items,
        )
