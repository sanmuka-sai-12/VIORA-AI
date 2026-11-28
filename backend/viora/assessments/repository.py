"""Repository and authorization directory for official classroom assessments."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts import TenantContext
from ..security import AccessError
from .models import OfficialAssessment, OfficialAssessmentVersion
from .schemas import (
    AssessmentAccessInfo,
    AssessmentQuestionInput,
    AssessmentQuestionStudentView,
    McqOptionInput,
    OfficialAssessmentCreateRequest,
    OfficialAssessmentDetail,
    OfficialAssessmentSummary,
    OfficialAssessmentUpdateRequest,
    OfficialAssessmentVersionSummary,
)


def _serialize_questions(
    questions: tuple[AssessmentQuestionInput, ...],
) -> list[dict[str, Any]]:
    ordered = sorted(questions, key=lambda q: q.order_index)
    return [q.model_dump(mode="json") for q in ordered]


def _compute_total_marks(questions: list[dict[str, Any]]) -> Decimal:
    total = Decimal(0)
    for q in questions:
        total += Decimal(str(q.get("marks", 0)))
    return total.quantize(Decimal("0.01"))


def _parse_teacher_questions(
    raw: list[dict[str, Any]] | None,
) -> tuple[AssessmentQuestionInput, ...]:
    if not raw:
        return ()
    return tuple(AssessmentQuestionInput.model_validate(item) for item in raw)


def _project_student_questions(
    raw: list[dict[str, Any]] | None,
) -> tuple[AssessmentQuestionStudentView, ...]:
    if not raw:
        return ()
    result: list[AssessmentQuestionStudentView] = []
    for item in raw:
        q = AssessmentQuestionInput.model_validate(item)
        result.append(
            AssessmentQuestionStudentView(
                question_id=q.question_id,
                order_index=q.order_index,
                question_type=q.question_type,
                prompt=q.prompt,
                marks=q.marks,
                options=tuple(
                    McqOptionInput(option_id=o.option_id, text=o.text)
                    for o in q.options
                ),
            )
        )
    return tuple(result)


class SqlAssessmentDirectory:
    def __init__(self, session: Session) -> None:
        self.session = session

    def assessment_access_info(
        self, tenant_id: UUID, assessment_id: UUID
    ) -> AssessmentAccessInfo | None:
        row = self.session.scalar(
            select(OfficialAssessment).where(
                OfficialAssessment.tenant_id == tenant_id,
                OfficialAssessment.id == assessment_id,
            )
        )
        if row is None:
            return None
        return AssessmentAccessInfo(
            assessment_id=row.id,
            offering_id=row.offering_id,
            status=row.status,  # type: ignore[arg-type]
        )


class SqlAssessmentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _require_assessment(
        self, tenant_id: UUID, assessment_id: UUID
    ) -> OfficialAssessment:
        row = self.session.scalar(
            select(OfficialAssessment).where(
                OfficialAssessment.tenant_id == tenant_id,
                OfficialAssessment.id == assessment_id,
            )
        )
        if row is None:
            raise AccessError(
                404, "assessment_not_found", "Official assessment was not found"
            )
        return row

    def _version_dto(
        self, row: OfficialAssessmentVersion
    ) -> OfficialAssessmentVersionSummary:
        return OfficialAssessmentVersionSummary(
            version_id=row.id,
            version_number=row.version_number,
            published_by_user_id=row.published_by_user_id,
            kind=row.kind,  # type: ignore[arg-type]
            title=row.title,
            instructions=row.instructions,
            duration_minutes=row.duration_minutes,
            available_from=row.available_from,
            available_until=row.available_until,
            total_marks=float(row.total_marks),
            question_count=len(row.questions_snapshot or ()),
            created_at=row.created_at,
        )

    def _summary_dto(
        self,
        row: OfficialAssessment,
        *,
        published_version: OfficialAssessmentVersion | None = None,
    ) -> OfficialAssessmentSummary:
        if published_version is not None:
            return OfficialAssessmentSummary(
                id=row.id,
                offering_id=row.offering_id,
                kind=published_version.kind,  # type: ignore[arg-type]
                title=published_version.title,
                instructions=published_version.instructions,
                duration_minutes=published_version.duration_minutes,
                available_from=published_version.available_from,
                available_until=published_version.available_until,
                status=row.status,  # type: ignore[arg-type]
                total_marks=float(published_version.total_marks),
                question_count=len(published_version.questions_snapshot or ()),
                latest_published_version=row.latest_published_version,
                published_at=row.published_at,
                withdrawn_at=row.withdrawn_at,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        return OfficialAssessmentSummary(
            id=row.id,
            offering_id=row.offering_id,
            kind=row.kind,  # type: ignore[arg-type]
            title=row.title,
            instructions=row.instructions,
            duration_minutes=row.duration_minutes,
            available_from=row.available_from,
            available_until=row.available_until,
            status=row.status,  # type: ignore[arg-type]
            total_marks=float(row.total_marks),
            question_count=len(row.draft_questions or ()),
            latest_published_version=row.latest_published_version,
            published_at=row.published_at,
            withdrawn_at=row.withdrawn_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def list_offering_assessments(
        self,
        context: TenantContext,
        offering_id: UUID,
        *,
        include_unpublished: bool,
    ) -> tuple[OfficialAssessmentSummary, ...]:
        stmt = select(OfficialAssessment).where(
            OfficialAssessment.tenant_id == context.tenant_id,
            OfficialAssessment.offering_id == offering_id,
        )
        if not include_unpublished:
            stmt = stmt.where(
                OfficialAssessment.status == "published",
                OfficialAssessment.published_version_id.is_not(None),
            )
        rows = self.session.scalars(
            stmt.order_by(OfficialAssessment.updated_at.desc())
        ).all()
        if not rows:
            return ()

        if not include_unpublished:
            ver_ids = [r.published_version_id for r in rows if r.published_version_id]
            versions = self.session.scalars(
                select(OfficialAssessmentVersion).where(
                    OfficialAssessmentVersion.tenant_id == context.tenant_id,
                    OfficialAssessmentVersion.id.in_(ver_ids),
                )
            ).all()
            ver_map = {v.id: v for v in versions}
            return tuple(
                self._summary_dto(r, published_version=ver_map.get(r.published_version_id))
                for r in rows
                if r.published_version_id in ver_map
            )

        return tuple(self._summary_dto(r) for r in rows)

    def get_assessment(
        self,
        context: TenantContext,
        assessment_id: UUID,
        *,
        include_teacher_fields: bool,
    ) -> OfficialAssessmentDetail:
        row = self._require_assessment(context.tenant_id, assessment_id)
        if not include_teacher_fields:
            if row.status != "published" or row.published_version_id is None:
                raise AccessError(
                    404, "assessment_not_found", "Official assessment was not found"
                )
            pub_ver = self.session.scalar(
                select(OfficialAssessmentVersion).where(
                    OfficialAssessmentVersion.tenant_id == context.tenant_id,
                    OfficialAssessmentVersion.id == row.published_version_id,
                )
            )
            if pub_ver is None:
                raise AccessError(
                    404, "assessment_not_found", "Official assessment was not found"
                )
            return OfficialAssessmentDetail(
                id=row.id,
                offering_id=row.offering_id,
                kind=pub_ver.kind,  # type: ignore[arg-type]
                title=pub_ver.title,
                instructions=pub_ver.instructions,
                duration_minutes=pub_ver.duration_minutes,
                available_from=pub_ver.available_from,
                available_until=pub_ver.available_until,
                status=row.status,  # type: ignore[arg-type]
                total_marks=float(pub_ver.total_marks),
                latest_published_version=row.latest_published_version,
                published_version_id=row.published_version_id,
                published_at=row.published_at,
                withdrawn_at=row.withdrawn_at,
                created_at=row.created_at,
                updated_at=row.updated_at,
                draft_questions=(),
                published_questions=_project_student_questions(
                    pub_ver.questions_snapshot
                ),
                versions=(),
            )

        versions = self.session.scalars(
            select(OfficialAssessmentVersion)
            .where(
                OfficialAssessmentVersion.tenant_id == context.tenant_id,
                OfficialAssessmentVersion.assessment_id == row.id,
            )
            .order_by(OfficialAssessmentVersion.version_number.desc())
        ).all()
        pub_ver = next(
            (v for v in versions if v.id == row.published_version_id), None
        )
        return OfficialAssessmentDetail(
            id=row.id,
            offering_id=row.offering_id,
            kind=row.kind,  # type: ignore[arg-type]
            title=row.title,
            instructions=row.instructions,
            duration_minutes=row.duration_minutes,
            available_from=row.available_from,
            available_until=row.available_until,
            status=row.status,  # type: ignore[arg-type]
            total_marks=float(row.total_marks),
            latest_published_version=row.latest_published_version,
            published_version_id=row.published_version_id,
            published_at=row.published_at,
            withdrawn_at=row.withdrawn_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
            draft_questions=_parse_teacher_questions(row.draft_questions),
            published_questions=(
                _parse_teacher_questions(pub_ver.questions_snapshot)
                if pub_ver is not None
                else ()
            ),
            versions=tuple(self._version_dto(v) for v in versions),
        )

    def create_assessment(
        self,
        context: TenantContext,
        offering_id: UUID,
        req: OfficialAssessmentCreateRequest,
    ) -> OfficialAssessmentDetail:
        clean_title = " ".join(req.title.split()).strip()
        if not clean_title:
            raise AccessError(
                422, "invalid_assessment_title", "Assessment title cannot be empty"
            )
        now = datetime.now(UTC)
        serialized = _serialize_questions(req.questions)
        total_marks = _compute_total_marks(serialized)
        row = OfficialAssessment(
            tenant_id=context.tenant_id,
            id=uuid4(),
            offering_id=offering_id,
            created_by_user_id=context.actor_id,
            kind=req.kind,
            title=clean_title,
            instructions=req.instructions.strip() if req.instructions else None,
            duration_minutes=req.duration_minutes,
            available_from=req.available_from,
            available_until=req.available_until,
            status="draft",
            draft_questions=serialized,
            total_marks=total_marks,
            latest_published_version=0,
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        self.session.flush()
        return self.get_assessment(context, row.id, include_teacher_fields=True)

    def update_assessment(
        self,
        context: TenantContext,
        assessment_id: UUID,
        req: OfficialAssessmentUpdateRequest,
    ) -> OfficialAssessmentDetail:
        row = self._require_assessment(context.tenant_id, assessment_id)
        if req.kind is not None:
            row.kind = req.kind
        if req.title is not None:
            clean = " ".join(req.title.split()).strip()
            if not clean:
                raise AccessError(
                    422, "invalid_assessment_title", "Assessment title cannot be empty"
                )
            row.title = clean
        if "instructions" in req.model_fields_set:
            row.instructions = req.instructions.strip() if req.instructions else None
        if "duration_minutes" in req.model_fields_set:
            row.duration_minutes = req.duration_minutes
        if "available_from" in req.model_fields_set:
            row.available_from = req.available_from
        if "available_until" in req.model_fields_set:
            row.available_until = req.available_until
        if (
            row.available_from is not None
            and row.available_until is not None
            and row.available_until <= row.available_from
        ):
            raise AccessError(
                422,
                "invalid_assessment_schedule",
                "available_until must be after available_from",
            )
        if req.questions is not None:
            serialized = _serialize_questions(req.questions)
            row.draft_questions = serialized
            row.total_marks = _compute_total_marks(serialized)
        row.updated_at = datetime.now(UTC)
        self.session.flush()
        return self.get_assessment(context, row.id, include_teacher_fields=True)

    def publish_assessment(
        self, context: TenantContext, assessment_id: UUID
    ) -> OfficialAssessmentDetail:
        row = self._require_assessment(context.tenant_id, assessment_id)
        questions = row.draft_questions or []
        if not questions:
            raise AccessError(
                422,
                "empty_assessment",
                "Add at least one question before publishing an official assessment",
            )
        if row.total_marks <= 0:
            raise AccessError(
                422,
                "invalid_assessment_marks",
                "Total marks must be greater than zero to publish",
            )
        now = datetime.now(UTC)
        next_ver = row.latest_published_version + 1
        ver_id = uuid4()
        snapshot = [dict(q) for q in questions]
        ver = OfficialAssessmentVersion(
            tenant_id=context.tenant_id,
            id=ver_id,
            assessment_id=row.id,
            offering_id=row.offering_id,
            version_number=next_ver,
            published_by_user_id=context.actor_id,
            kind=row.kind,
            title=row.title,
            instructions=row.instructions,
            duration_minutes=row.duration_minutes,
            available_from=row.available_from,
            available_until=row.available_until,
            total_marks=row.total_marks,
            questions_snapshot=snapshot,
            created_at=now,
        )
        self.session.add(ver)
        row.latest_published_version = next_ver
        row.published_version_id = ver_id
        row.status = "published"
        row.published_at = now
        row.withdrawn_at = None
        row.updated_at = now
        self.session.flush()
        return self.get_assessment(context, row.id, include_teacher_fields=True)

    def withdraw_assessment(
        self, context: TenantContext, assessment_id: UUID
    ) -> OfficialAssessmentDetail:
        row = self._require_assessment(context.tenant_id, assessment_id)
        if row.status != "published":
            raise AccessError(
                409,
                "assessment_not_published",
                "Only published assessments can be withdrawn",
            )
        now = datetime.now(UTC)
        row.status = "withdrawn"
        row.withdrawn_at = now
        row.updated_at = now
        self.session.flush()
        return self.get_assessment(context, row.id, include_teacher_fields=True)

    def delete_draft_assessment(
        self, context: TenantContext, assessment_id: UUID
    ) -> bool:
        row = self._require_assessment(context.tenant_id, assessment_id)
        if row.latest_published_version > 0:
            raise AccessError(
                409,
                "assessment_already_published",
                "Published or previously published assessments cannot be deleted; withdraw instead",
            )
        self.session.delete(row)
        self.session.flush()
        return True
