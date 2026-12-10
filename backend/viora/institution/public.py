from collections.abc import Sequence
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..identity.public import (
    IdentityDirectory,
    InstitutionStatusReader,
    user_display_names,
)
from ..security import AccessError, TransactionalAccess
from .discovery import discover_institutions
from .ports import InstitutionDirectory
from .router import build_router
from .schemas import (
    AcademicContext,
    InstitutionDiscovery,
    InstitutionInfo,
    OfferingActorAccess,
    OfferingAssignment,
)

__all__ = [
    "AcademicContext",
    "InstitutionDirectory",
    "InstitutionDiscovery",
    "InstitutionInfo",
    "OfferingActorAccess",
    "OfferingAssignment",
    "discover_institutions",
    "institution_directory",
    "institution_status",
    "offering_actor_access",
    "register_models",
    "router",
]


def institution_directory(
    session: Session, identities: IdentityDirectory
) -> InstitutionDirectory:
    from .repository import SqlInstitutionDirectory

    return SqlInstitutionDirectory(session, identities)


def institution_status(session: Session) -> InstitutionStatusReader:
    from .repository import SqlInstitutionStatus

    return SqlInstitutionStatus(session)


def offering_actor_access(
    session: Session, tenant_id: UUID, user_id: UUID, offering_id: UUID
) -> OfferingActorAccess:
    """Inspect active offering chain, teacher assignment, and student enrolment for one actor."""
    from ..identity.public import InstitutionRole, identity_directory
    from .repository import SqlInstitutionDirectory

    identities = identity_directory(session, institution_status(session))
    directory = SqlInstitutionDirectory(session, identities)
    active, has_teacher, has_student = directory.offering_access_state(
        tenant_id, user_id, offering_id, need_teacher=True, need_student=True
    )
    if not active:
        return OfferingActorAccess(
            tenant_id=tenant_id,
            offering_id=offering_id,
            user_id=user_id,
            academic_active=False,
            is_assigned_teacher=False,
            is_enrolled_student=False,
        )
    roles = (
        identities.applicable_roles(user_id, tenant_id)
        if (has_teacher or has_student)
        else frozenset()
    )
    is_teacher = has_teacher and InstitutionRole.subject_teacher in roles
    is_student = has_student and InstitutionRole.student in roles
    return OfferingActorAccess(
        tenant_id=tenant_id,
        offering_id=offering_id,
        user_id=user_id,
        academic_active=True,
        is_assigned_teacher=is_teacher,
        is_enrolled_student=is_student,
    )


def student_labels_for_users(
    session: Session, tenant_id: UUID, user_ids: Sequence[UUID]
) -> dict[UUID, tuple[str, str | None]]:
    """Return {user_id: (display_name, roll_number)} for students in a tenant."""
    from .models import StudentProfile

    unique_ids = list(dict.fromkeys(user_ids))
    if not unique_ids:
        return {}
    names = user_display_names(session, unique_ids)
    profiles = session.scalars(
        select(StudentProfile).where(
            StudentProfile.tenant_id == tenant_id,
            StudentProfile.user_id.in_(unique_ids),
        )
    ).all()
    rolls = {p.user_id: p.roll_number for p in profiles}
    return {
        uid: (names.get(uid, "Student"), rolls.get(uid))
        for uid in unique_ids
    }


def offering_enrolled_students(
    session: Session, tenant_id: UUID, offering_id: UUID
) -> list[tuple[UUID, str, str | None]]:
    """Return active enrolled students [(user_id, display_name, roll_number)] for an offering."""
    from .models import StudentEnrolment

    user_ids = list(
        session.scalars(
            select(StudentEnrolment.user_id).where(
                StudentEnrolment.tenant_id == tenant_id,
                StudentEnrolment.offering_id == offering_id,
                StudentEnrolment.active.is_(True),
            )
        ).all()
    )
    if not user_ids:
        return []
    labels = student_labels_for_users(session, tenant_id, user_ids)
    rows = [(uid, *labels.get(uid, ("Student", None))) for uid in user_ids]
    rows.sort(key=lambda r: ((r[2] or "~"), r[1].lower(), str(r[0])))
    return rows


def offering_metadata(
    session: Session, tenant_id: UUID, offering_id: UUID
) -> tuple[str, str, str] | None:
    """Return (offering_name, subject_name, section_name) for an offering."""
    from .models import Section, Subject, SubjectOffering

    row = session.execute(
        select(SubjectOffering.name, Subject.name, Section.name)
        .join(
            Subject,
            (Subject.tenant_id == SubjectOffering.tenant_id)
            & (Subject.id == SubjectOffering.subject_id),
        )
        .join(
            Section,
            (Section.tenant_id == SubjectOffering.tenant_id)
            & (Section.id == SubjectOffering.section_id),
        )
        .where(
            SubjectOffering.tenant_id == tenant_id,
            SubjectOffering.id == offering_id,
        )
    ).first()
    if row is None:
        return None
    return (str(row[0]), str(row[1]), str(row[2]))


def section_offerings_metadata(
    session: Session, tenant_id: UUID, section_id: UUID
) -> tuple[str, list[tuple[UUID, str, str]]] | None:
    """Return (section_name, [(offering_id, offering_name, subject_name)]) for a section."""
    from .models import Section, Subject, SubjectOffering

    sec_name = session.scalar(
        select(Section.name).where(
            Section.tenant_id == tenant_id, Section.id == section_id
        )
    )
    if sec_name is None:
        return None
    rows = session.execute(
        select(SubjectOffering.id, SubjectOffering.name, Subject.name)
        .join(
            Subject,
            (Subject.tenant_id == SubjectOffering.tenant_id)
            & (Subject.id == SubjectOffering.subject_id),
        )
        .where(
            SubjectOffering.tenant_id == tenant_id,
            SubjectOffering.section_id == section_id,
            SubjectOffering.active.is_(True),
        )
        .order_by(Subject.name.asc(), SubjectOffering.name.asc())
    ).all()
    return (str(sec_name), [(r[0], str(r[1]), str(r[2])) for r in rows])


def student_enrolled_offerings_metadata(
    session: Session, tenant_id: UUID, student_user_id: UUID
) -> list[tuple[UUID, str, str, str]]:
    """Return [(offering_id, offering_name, subject_name, section_name)] for active student enrolments."""
    from .models import Section, StudentEnrolment, Subject, SubjectOffering

    rows = session.execute(
        select(
            SubjectOffering.id,
            SubjectOffering.name,
            Subject.name,
            Section.name,
        )
        .join(
            StudentEnrolment,
            (StudentEnrolment.tenant_id == SubjectOffering.tenant_id)
            & (StudentEnrolment.offering_id == SubjectOffering.id),
        )
        .join(
            Subject,
            (Subject.tenant_id == SubjectOffering.tenant_id)
            & (Subject.id == SubjectOffering.subject_id),
        )
        .join(
            Section,
            (Section.tenant_id == SubjectOffering.tenant_id)
            & (Section.id == SubjectOffering.section_id),
        )
        .where(
            StudentEnrolment.tenant_id == tenant_id,
            StudentEnrolment.user_id == student_user_id,
            StudentEnrolment.active.is_(True),
            SubjectOffering.active.is_(True),
        )
        .order_by(Subject.name.asc(), SubjectOffering.name.asc())
    ).all()
    return [(r[0], str(r[1]), str(r[2]), str(r[3])) for r in rows]


def institution_offerings_metadata(
    session: Session, tenant_id: UUID
) -> list[tuple[UUID, str, str, str, UUID]]:
    """Return [(offering_id, offering_name, subject_name, section_name, section_id)] for active offerings."""
    from .models import Section, Subject, SubjectOffering

    rows = session.execute(
        select(
            SubjectOffering.id,
            SubjectOffering.name,
            Subject.name,
            Section.name,
            Section.id,
        )
        .join(
            Subject,
            (Subject.tenant_id == SubjectOffering.tenant_id)
            & (Subject.id == SubjectOffering.subject_id),
        )
        .join(
            Section,
            (Section.tenant_id == SubjectOffering.tenant_id)
            & (Section.id == SubjectOffering.section_id),
        )
        .where(
            SubjectOffering.tenant_id == tenant_id,
            SubjectOffering.active.is_(True),
        )
        .order_by(Section.name.asc(), Subject.name.asc())
    ).all()
    return [(r[0], str(r[1]), str(r[2]), str(r[3]), r[4]) for r in rows]


def department_offerings_metadata(
    session: Session,
    tenant_id: UUID,
    actor_id: UUID,
    roles: frozenset[str],
    *,
    department_id: UUID | None = None,
) -> list[tuple[UUID, str, str, str, UUID]]:
    """Return [(offering_id, offering_name, subject_name, section_name, section_id)] scoped to active department(s)."""
    from ..identity.public import identity_directory
    from ..security import AccessError
    from .repository import SqlAcademicRepository, SqlInstitutionDirectory

    repo = SqlAcademicRepository(session)
    if roles & {"institution_owner", "institution_admin"}:
        dept_ids = repo._scoped_department_ids(
            tenant_id, actor_id=None, department_id=department_id
        )
    else:
        directory = SqlInstitutionDirectory(
            session, identity_directory(session, institution_status(session))
        )
        headed = list(directory.headed_department_ids(tenant_id, actor_id))
        if department_id is not None:
            if department_id not in headed:
                raise AccessError(403, "forbidden", "Department is outside your scope")
            dept_ids = [department_id]
        else:
            dept_ids = headed
    rows = repo._department_offering_rows(tenant_id, dept_ids)
    return [
        (r.offering_id, r.offering_name, r.subject_name, r.section_name, r.section_id)
        for r in rows
    ]


def bind_member_department(
    session: Session,
    tenant_id: UUID,
    user_id: UUID,
    role: str,
    department_id: UUID,
) -> None:
    """Persist initial department binding for a newly onboarded student or ordinary faculty member."""
    from datetime import UTC, datetime

    from .models import Department, FacultyProfile, StudentProfile

    dept_active = session.scalar(
        select(Department.active).where(
            Department.tenant_id == tenant_id, Department.id == department_id
        )
    )
    if dept_active is None:
        raise AccessError(404, "department_missing", "Department unavailable")
    if not dept_active:
        raise AccessError(409, "inactive_parent", "Referenced department is archived")
    now = datetime.now(UTC)
    if role == "student":
        profile = session.scalar(
            select(StudentProfile)
            .where(
                StudentProfile.tenant_id == tenant_id,
                StudentProfile.user_id == user_id,
            )
            .with_for_update()
        )
        if profile is None:
            session.add(
                StudentProfile(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    department_id=department_id,
                    updated_at=now,
                )
            )
        elif profile.department_id is None:
            profile.department_id = department_id
            profile.updated_at = now
    elif role in {"subject_teacher", "class_coordinator", "department_head"}:
        f_profile = session.scalar(
            select(FacultyProfile)
            .where(
                FacultyProfile.tenant_id == tenant_id,
                FacultyProfile.user_id == user_id,
            )
            .with_for_update()
        )
        if f_profile is None:
            session.add(
                FacultyProfile(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    department_id=department_id,
                    updated_at=now,
                )
            )
        elif f_profile.department_id is None:
            f_profile.department_id = department_id
            f_profile.updated_at = now
    session.flush()


def register_models() -> None:
    """Load declarative mappings into the shared Alembic metadata."""
    from . import models  # noqa: F401


def router(access: TransactionalAccess) -> APIRouter:
    return build_router(access)
