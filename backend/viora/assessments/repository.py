"""Repository and authorization directory for official classroom assessments."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..contracts import TenantContext
from ..security import AccessError
from .models import (
    OfficialAssessment,
    OfficialAssessmentAttempt,
    OfficialAssessmentVersion,
)
from .schemas import (
    AssessmentAccessInfo,
    AssessmentQuestionInput,
    AssessmentQuestionStudentView,
    AttemptAccessInfo,
    McqOptionInput,
    OfficialAssessmentCreateRequest,
    OfficialAssessmentDetail,
    OfficialAssessmentSummary,
    OfficialAssessmentUpdateRequest,
    OfficialAssessmentVersionSummary,
    OfficialAttemptDetail,
    OfficialAttemptSaveRequest,
    OfficialAttemptSubmitRequest,
    StudentQuestionResponse,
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

    def attempt_access_info(
        self, tenant_id: UUID, attempt_id: UUID
    ) -> AttemptAccessInfo | None:
        row = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == tenant_id,
                OfficialAssessmentAttempt.id == attempt_id,
            )
        )
        if row is None:
            return None
        return AttemptAccessInfo(
            attempt_id=row.id,
            assessment_id=row.assessment_id,
            offering_id=row.offering_id,
            student_user_id=row.student_user_id,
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

    def _require_attempt(
        self, context: TenantContext, attempt_id: UUID
    ) -> OfficialAssessmentAttempt:
        row = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.id == attempt_id,
                OfficialAssessmentAttempt.student_user_id == context.actor_id,
            )
        )
        if row is None:
            raise AccessError(
                404, "attempt_not_found", "Assessment attempt was not found"
            )
        return row

    def _require_version(
        self, tenant_id: UUID, version_id: UUID
    ) -> OfficialAssessmentVersion:
        ver = self.session.scalar(
            select(OfficialAssessmentVersion).where(
                OfficialAssessmentVersion.tenant_id == tenant_id,
                OfficialAssessmentVersion.id == version_id,
            )
        )
        if ver is None:
            raise AccessError(
                404, "assessment_version_not_found", "Published assessment version was not found"
            )
        return ver

    def _attempt_dto(
        self,
        row: OfficialAssessmentAttempt,
        ver: OfficialAssessmentVersion,
        now: datetime,
    ) -> OfficialAttemptDetail:
        if (
            row.status == "in_progress"
            and row.expires_at is not None
            and now > row.expires_at
        ):
            row.status = "expired"
            row.updated_at = now
            self.session.flush()

        remaining: int | None = None
        if row.expires_at is not None:
            if row.status == "in_progress":
                remaining = max(0, int((row.expires_at - now).total_seconds()))
            else:
                remaining = 0

        parsed_responses = {
            qid: StudentQuestionResponse.model_validate(val)
            for qid, val in (row.responses or {}).items()
        }
        return OfficialAttemptDetail(
            attempt_id=row.id,
            assessment_id=row.assessment_id,
            version_id=row.version_id,
            version_number=row.version_number,
            offering_id=row.offering_id,
            kind=ver.kind,  # type: ignore[arg-type]
            title=ver.title,
            instructions=ver.instructions,
            duration_minutes=ver.duration_minutes,
            available_from=ver.available_from,
            available_until=ver.available_until,
            total_marks=float(ver.total_marks),
            status=row.status,  # type: ignore[arg-type]
            started_at=row.started_at,
            expires_at=row.expires_at,
            server_now=now,
            remaining_seconds=remaining,
            submitted_at=row.submitted_at,
            last_saved_at=row.last_saved_at,
            questions=_project_student_questions(ver.questions_snapshot),
            responses=parsed_responses,
            marked_for_review=tuple(str(q) for q in (row.marked_for_review or ())),
        )

    def get_my_attempt(
        self, context: TenantContext, assessment_id: UUID
    ) -> OfficialAttemptDetail:
        row = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
                OfficialAssessmentAttempt.student_user_id == context.actor_id,
            )
        )
        if row is None:
            raise AccessError(
                404, "attempt_not_found", "No attempt has been started for this assessment"
            )
        ver = self._require_version(context.tenant_id, row.version_id)
        return self._attempt_dto(row, ver, datetime.now(UTC))

    def start_attempt(
        self, context: TenantContext, assessment_id: UUID
    ) -> OfficialAttemptDetail:
        now = datetime.now(UTC)
        existing = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
                OfficialAssessmentAttempt.student_user_id == context.actor_id,
            )
        )
        if existing is not None:
            ver = self._require_version(context.tenant_id, existing.version_id)
            return self._attempt_dto(existing, ver, now)

        assessment = self._require_assessment(context.tenant_id, assessment_id)
        if assessment.status != "published" or assessment.published_version_id is None:
            raise AccessError(
                409,
                "assessment_not_published",
                "This assessment is not currently published",
            )
        ver = self._require_version(context.tenant_id, assessment.published_version_id)
        if ver.available_from is not None and now < ver.available_from:
            raise AccessError(
                409,
                "assessment_not_open",
                "This assessment is not open yet",
            )
        if ver.available_until is not None and now >= ver.available_until:
            raise AccessError(
                409,
                "assessment_closed",
                "This assessment's availability window has closed",
            )

        candidates: list[datetime] = []
        if ver.duration_minutes is not None:
            candidates.append(now + timedelta(minutes=ver.duration_minutes))
        if ver.available_until is not None:
            candidates.append(ver.available_until)
        expires_at = min(candidates) if candidates else None

        stmt = (
            pg_insert(OfficialAssessmentAttempt)
            .values(
                tenant_id=context.tenant_id,
                id=uuid4(),
                assessment_id=assessment.id,
                version_id=ver.id,
                offering_id=assessment.offering_id,
                student_user_id=context.actor_id,
                version_number=ver.version_number,
                status="in_progress",
                responses={},
                marked_for_review=[],
                started_at=now,
                expires_at=expires_at,
                submitted_at=None,
                last_saved_at=now,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(
                constraint="uq_official_attempts_one_per_student"
            )
        )
        self.session.execute(stmt)
        self.session.flush()

        row = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
                OfficialAssessmentAttempt.student_user_id == context.actor_id,
            )
        )
        assert row is not None
        ver = self._require_version(context.tenant_id, row.version_id)
        return self._attempt_dto(row, ver, now)

    def get_attempt(
        self, context: TenantContext, attempt_id: UUID
    ) -> OfficialAttemptDetail:
        row = self._require_attempt(context, attempt_id)
        ver = self._require_version(context.tenant_id, row.version_id)
        return self._attempt_dto(row, ver, datetime.now(UTC))

    def _validate_mutable_attempt(
        self,
        context: TenantContext,
        attempt_id: UUID,
        now: datetime,
    ) -> tuple[OfficialAssessmentAttempt, OfficialAssessmentVersion]:
        row = self._require_attempt(context, attempt_id)
        assessment = self._require_assessment(context.tenant_id, row.assessment_id)
        if assessment.status != "published":
            raise AccessError(
                409,
                "assessment_withdrawn",
                "This assessment has been withdrawn and can no longer be modified",
            )
        if row.status == "submitted":
            raise AccessError(
                409,
                "assessment_already_submitted",
                "This assessment attempt has already been submitted",
            )
        if row.status == "expired" or (
            row.expires_at is not None and now > row.expires_at
        ):
            raise AccessError(
                409,
                "attempt_expired",
                "The deadline for this assessment attempt has passed",
            )
        ver = self._require_version(context.tenant_id, row.version_id)
        return row, ver

    def _filter_responses(
        self,
        ver: OfficialAssessmentVersion,
        responses: dict[str, StudentQuestionResponse],
    ) -> dict[str, dict[str, str | None]]:
        valid_qids = {
            str(q.get("question_id"))
            for q in (ver.questions_snapshot or ())
            if q.get("question_id")
        }
        return {
            qid: val.model_dump(mode="json")
            for qid, val in responses.items()
            if qid in valid_qids
        }

    def save_attempt_responses(
        self,
        context: TenantContext,
        attempt_id: UUID,
        req: OfficialAttemptSaveRequest,
    ) -> OfficialAttemptDetail:
        now = datetime.now(UTC)
        row, ver = self._validate_mutable_attempt(context, attempt_id, now)
        valid_qids = {
            str(q.get("question_id"))
            for q in (ver.questions_snapshot or ())
            if q.get("question_id")
        }
        row.responses = self._filter_responses(ver, req.responses)
        row.marked_for_review = [
            qid for qid in dict.fromkeys(req.marked_for_review) if qid in valid_qids
        ]
        row.last_saved_at = now
        row.updated_at = now
        self.session.flush()
        return self._attempt_dto(row, ver, now)

    def submit_attempt(
        self,
        context: TenantContext,
        attempt_id: UUID,
        req: OfficialAttemptSubmitRequest,
    ) -> OfficialAttemptDetail:
        now = datetime.now(UTC)
        row, ver = self._validate_mutable_attempt(context, attempt_id, now)
        valid_qids = {
            str(q.get("question_id"))
            for q in (ver.questions_snapshot or ())
            if q.get("question_id")
        }
        if req.responses is not None:
            row.responses = self._filter_responses(ver, req.responses)
        if req.marked_for_review is not None:
            row.marked_for_review = [
                qid for qid in dict.fromkeys(req.marked_for_review) if qid in valid_qids
            ]
        row.status = "submitted"
        row.submitted_at = now
        row.last_saved_at = now
        row.updated_at = now
        self.session.flush()
        return self._attempt_dto(row, ver, now)
