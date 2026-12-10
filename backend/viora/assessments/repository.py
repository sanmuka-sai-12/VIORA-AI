"""Repository and authorization directory for official classroom assessments."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import ceil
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
    OfficialAssessmentResultPublication,
    OfficialAssessmentVersion,
    OfficialAttemptEvaluation,
    OfficialEvaluationAuditLog,
)
from .schemas import (
    AssessmentAccessInfo,
    AssessmentEvaluationDashboardResponse,
    AssessmentPerformanceStats,
    AssessmentQuestionInput,
    AssessmentQuestionStudentView,
    AttemptAccessInfo,
    AttemptEvaluationDetail,
    AttemptEvaluationSaveRequest,
    AttemptEvaluationSummary,
    ClassPerformanceDashboardResponse,
    ClassStudentPerformanceRow,
    ClassStudentSubjectScore,
    ClassSubjectPerformanceSummary,
    EvaluationStatus,
    InstitutionOfferingPerformanceRow,
    InstitutionPerformanceDashboardResponse,
    McqOptionInput,
    OfficialAssessmentCreateRequest,
    OfficialAssessmentDetail,
    OfficialAssessmentSummary,
    OfficialAssessmentUpdateRequest,
    OfficialAssessmentVersionSummary,
    OfficialAttemptDetail,
    OfficialAttemptSaveRequest,
    OfficialAttemptSubmitRequest,
    QuestionEvaluationDetail,
    ResultPublicationSummary,
    ResultPublishRequest,
    StudentPerformanceTrendPoint,
    StudentPersonalPerformanceResponse,
    StudentPublishedResultDetail,
    StudentQuestionResponse,
    StudentQuestionResultView,
    StudentSubjectPerformanceSummary,
    StudentSubjectRankingRow,
    SubjectPerformanceDashboardResponse,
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
                latest_result_version=row.latest_result_version,
                results_published_at=row.results_published_at,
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
            latest_result_version=row.latest_result_version,
            results_published_at=row.results_published_at,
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
                latest_result_version=row.latest_result_version,
                results_published_at=row.results_published_at,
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
            latest_result_version=row.latest_result_version,
            results_published_at=row.results_published_at,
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
            and now >= row.expires_at
        ):
            row.status = "expired"
            row.updated_at = now
            self.session.flush()

        remaining: int | None = None
        if row.expires_at is not None:
            if row.status == "in_progress":
                remaining = max(0, ceil((row.expires_at - now).total_seconds()))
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
            row.expires_at is not None and now >= row.expires_at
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

    def _finalize_expired_attempts_for_assessment(
        self, tenant_id: UUID, assessment_id: UUID, now: datetime
    ) -> None:
        in_prog = self.session.scalars(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
                OfficialAssessmentAttempt.status == "in_progress",
                OfficialAssessmentAttempt.expires_at.is_not(None),
                OfficialAssessmentAttempt.expires_at <= now,
            )
        ).all()
        for att in in_prog:
            att.status = "expired"
            att.updated_at = now
        if in_prog:
            self.session.flush()

    def _compute_question_evals(
        self,
        ver: OfficialAssessmentVersion,
        attempt: OfficialAssessmentAttempt,
        existing_eval: OfficialAttemptEvaluation | None,
    ) -> tuple[list[QuestionEvaluationDetail], EvaluationStatus, Decimal, Decimal]:
        questions = _parse_teacher_questions(ver.questions_snapshot)
        resp_map = attempt.responses or {}
        saved_q_evals = (
            dict(existing_eval.question_evaluations)
            if existing_eval and existing_eval.question_evaluations
            else {}
        )
        details: list[QuestionEvaluationDetail] = []
        awarded_sum = Decimal(0)
        max_sum = Decimal(0)
        all_manual_graded = True
        any_manual_graded = False
        has_manual_questions = False

        for q in sorted(questions, key=lambda item: item.order_index):
            q_max = Decimal(str(q.marks)).quantize(Decimal("0.01"))
            max_sum += q_max
            r = resp_map.get(q.question_id) or {}
            sel_opt = r.get("selected_option_id")
            txt_resp = r.get("text_response")
            saved = saved_q_evals.get(q.question_id) or {}
            feedback = str(saved["feedback"]) if saved.get("feedback") else None

            if q.question_type == "mcq":
                is_correct = bool(sel_opt and q.correct_option_id and sel_opt == q.correct_option_id)
                q_awarded = q_max if is_correct else Decimal(0)
                awarded_sum += q_awarded
                details.append(
                    QuestionEvaluationDetail(
                        question_id=q.question_id,
                        order_index=q.order_index,
                        question_type=q.question_type,
                        prompt=q.prompt,
                        max_marks=float(q_max),
                        options=q.options,
                        correct_option_id=q.correct_option_id,
                        answer_key=q.answer_key,
                        selected_option_id=sel_opt,
                        text_response=txt_resp,
                        awarded_marks=float(q_awarded),
                        feedback=feedback,
                        is_auto_scored=True,
                    )
                )
            else:
                has_manual_questions = True
                raw_awarded = saved.get("awarded_marks")
                if raw_awarded is not None:
                    q_awarded = Decimal(str(raw_awarded)).quantize(Decimal("0.01"))
                    awarded_sum += q_awarded
                    any_manual_graded = True
                    awarded_float: float | None = float(q_awarded)
                else:
                    all_manual_graded = False
                    awarded_float = None
                details.append(
                    QuestionEvaluationDetail(
                        question_id=q.question_id,
                        order_index=q.order_index,
                        question_type=q.question_type,
                        prompt=q.prompt,
                        max_marks=float(q_max),
                        options=(),
                        correct_option_id=None,
                        answer_key=q.answer_key,
                        selected_option_id=sel_opt,
                        text_response=txt_resp,
                        awarded_marks=awarded_float,
                        feedback=feedback,
                        is_auto_scored=False,
                    )
                )

        if attempt.status == "in_progress":
            ev_status: EvaluationStatus = "pending"
        elif not has_manual_questions or all_manual_graded:
            ev_status = "completed"
        elif any_manual_graded:
            ev_status = "in_progress"
        else:
            ev_status = "pending"

        return (
            details,
            ev_status,
            awarded_sum.quantize(Decimal("0.01")),
            max_sum.quantize(Decimal("0.01")),
        )

    def _published_deadline(self, assessment: OfficialAssessment) -> datetime | None:
        """Use the same immutable availability window as student attempt admission."""
        if assessment.published_version_id is None:
            return None
        return self._require_version(
            assessment.tenant_id, assessment.published_version_id
        ).available_until

    def _is_closed_for_results(
        self, assessment: OfficialAssessment, now: datetime
    ) -> bool:
        if assessment.status == "withdrawn":
            return True
        deadline = self._published_deadline(assessment)
        return deadline is not None and now >= deadline

    def get_evaluation_dashboard(
        self, context: TenantContext, assessment_id: UUID
    ) -> AssessmentEvaluationDashboardResponse:
        from ..institution.public import student_labels_for_users

        now = datetime.now(UTC)
        assessment = self._require_assessment(context.tenant_id, assessment_id)
        self._finalize_expired_attempts_for_assessment(
            context.tenant_id, assessment_id, now
        )

        attempts = self.session.scalars(
            select(OfficialAssessmentAttempt)
            .where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
            )
            .order_by(OfficialAssessmentAttempt.started_at.asc())
        ).all()
        evals = self.session.scalars(
            select(OfficialAttemptEvaluation).where(
                OfficialAttemptEvaluation.tenant_id == context.tenant_id,
                OfficialAttemptEvaluation.assessment_id == assessment_id,
            )
        ).all()
        eval_by_attempt = {e.attempt_id: e for e in evals}

        ver_ids = list({a.version_id for a in attempts})
        vers = (
            self.session.scalars(
                select(OfficialAssessmentVersion).where(
                    OfficialAssessmentVersion.tenant_id == context.tenant_id,
                    OfficialAssessmentVersion.id.in_(ver_ids),
                )
            ).all()
            if ver_ids
            else []
        )
        ver_map = {v.id: v for v in vers}

        labels = student_labels_for_users(
            self.session,
            context.tenant_id,
            [a.student_user_id for a in attempts],
        )

        summaries: list[AttemptEvaluationSummary] = []
        completed_count = 0
        in_progress_count = 0
        for att in attempts:
            if att.status == "in_progress":
                in_progress_count += 1
            ver = ver_map[att.version_id]
            _, ev_status, awarded_total, max_total = self._compute_question_evals(
                ver, att, eval_by_attempt.get(att.id)
            )
            if ev_status == "completed":
                completed_count += 1
            s_name, s_roll = labels.get(att.student_user_id, ("Student", None))
            summaries.append(
                AttemptEvaluationSummary(
                    attempt_id=att.id,
                    student_user_id=att.student_user_id,
                    student_name=s_name,
                    roll_number=s_roll,
                    attempt_status=att.status,  # type: ignore[arg-type]
                    version_number=att.version_number,
                    started_at=att.started_at,
                    submitted_at=att.submitted_at,
                    evaluation_status=ev_status,
                    awarded_total_marks=float(awarded_total),
                    max_total_marks=float(max_total),
                )
            )

        is_closed = self._is_closed_for_results(assessment, now)
        block_reason: str | None = None
        if not is_closed:
            block_reason = "Assessment must be closed or past its availability deadline before publishing results."
        elif not attempts:
            block_reason = "No student submissions or expired attempts exist yet."
        elif in_progress_count > 0:
            block_reason = "Some student attempts are still in progress."
        elif completed_count < len(attempts):
            block_reason = "Complete manual grading for all submitted/expired attempts before publishing."

        return AssessmentEvaluationDashboardResponse(
            assessment_id=assessment.id,
            title=assessment.title,
            assessment_status=assessment.status,  # type: ignore[arg-type]
            available_until=self._published_deadline(assessment),
            is_closed_for_results=is_closed,
            latest_result_version=assessment.latest_result_version,
            results_published_at=assessment.results_published_at,
            total_attempts=len(attempts),
            completed_evaluations=completed_count,
            in_progress_attempts=in_progress_count,
            can_publish_results=block_reason is None,
            publish_block_reason=block_reason,
            attempts=tuple(summaries),
        )

    def get_attempt_evaluation(
        self, context: TenantContext, attempt_id: UUID
    ) -> AttemptEvaluationDetail:
        from ..institution.public import student_labels_for_users

        now = datetime.now(UTC)
        att = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.id == attempt_id,
            )
        )
        if att is None:
            raise AccessError(404, "attempt_not_found", "Assessment attempt was not found")
        if (
            att.status == "in_progress"
            and att.expires_at is not None
            and now > att.expires_at
        ):
            att.status = "expired"
            att.updated_at = now
            self.session.flush()

        assessment = self._require_assessment(context.tenant_id, att.assessment_id)
        ver = self._require_version(context.tenant_id, att.version_id)
        existing_eval = self.session.scalar(
            select(OfficialAttemptEvaluation).where(
                OfficialAttemptEvaluation.tenant_id == context.tenant_id,
                OfficialAttemptEvaluation.attempt_id == att.id,
            )
        )
        details, ev_status, awarded_total, max_total = self._compute_question_evals(
            ver, att, existing_eval
        )
        labels = student_labels_for_users(
            self.session, context.tenant_id, [att.student_user_id]
        )
        s_name, s_roll = labels.get(att.student_user_id, ("Student", None))
        return AttemptEvaluationDetail(
            attempt_id=att.id,
            assessment_id=att.assessment_id,
            student_user_id=att.student_user_id,
            student_name=s_name,
            roll_number=s_roll,
            attempt_status=att.status,  # type: ignore[arg-type]
            version_number=att.version_number,
            evaluation_status=ev_status,
            awarded_total_marks=float(awarded_total),
            max_total_marks=float(max_total),
            overall_feedback=existing_eval.overall_feedback if existing_eval else None,
            latest_result_version=assessment.latest_result_version,
            questions=tuple(details),
        )

    def save_attempt_evaluation(
        self,
        context: TenantContext,
        attempt_id: UUID,
        req: AttemptEvaluationSaveRequest,
    ) -> AttemptEvaluationDetail:
        now = datetime.now(UTC)
        att = self.session.scalar(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.id == attempt_id,
            )
        )
        if att is None:
            raise AccessError(404, "attempt_not_found", "Assessment attempt was not found")
        if (
            att.status == "in_progress"
            and att.expires_at is not None
            and now > att.expires_at
        ):
            att.status = "expired"
            att.updated_at = now
            self.session.flush()
        if att.status == "in_progress":
            raise AccessError(
                409,
                "attempt_still_in_progress",
                "Cannot evaluate an attempt while the student is still taking it",
            )

        assessment = self._require_assessment(context.tenant_id, att.assessment_id)
        ver = self._require_version(context.tenant_id, att.version_id)
        questions = {q.question_id: q for q in _parse_teacher_questions(ver.questions_snapshot)}

        existing_eval = self.session.scalar(
            select(OfficialAttemptEvaluation).where(
                OfficialAttemptEvaluation.tenant_id == context.tenant_id,
                OfficialAttemptEvaluation.attempt_id == att.id,
            )
        )
        prev_total = existing_eval.awarded_total_marks if existing_eval else None
        q_evals: dict[str, dict[str, object]] = (
            dict(existing_eval.question_evaluations)
            if existing_eval and existing_eval.question_evaluations
            else {}
        )

        for qid, q_in in req.question_marks.items():
            q_def = questions.get(qid)
            if q_def is None:
                raise AccessError(
                    422,
                    "unknown_question_id",
                    f"Question '{qid}' does not belong to this assessment version",
                )
            if q_def.question_type == "mcq":
                # MCQs are strictly auto-scored deterministically; only feedback may be recorded
                q_evals[qid] = {
                    "feedback": q_in.feedback.strip() if q_in.feedback else None,
                    "is_auto_scored": True,
                }
            else:
                if q_in.awarded_marks > q_def.marks:
                    raise AccessError(
                        422,
                        "marks_exceed_maximum",
                        f"Awarded marks ({q_in.awarded_marks}) cannot exceed question maximum ({q_def.marks})",
                    )
                q_evals[qid] = {
                    "awarded_marks": float(Decimal(str(q_in.awarded_marks)).quantize(Decimal("0.01"))),
                    "feedback": q_in.feedback.strip() if q_in.feedback else None,
                    "is_auto_scored": False,
                }

        if existing_eval is None:
            existing_eval = OfficialAttemptEvaluation(
                tenant_id=context.tenant_id,
                id=uuid4(),
                attempt_id=att.id,
                assessment_id=att.assessment_id,
                offering_id=att.offering_id,
                student_user_id=att.student_user_id,
                evaluated_by_user_id=context.actor_id,
                question_evaluations=q_evals,
                overall_feedback=req.overall_feedback.strip() if req.overall_feedback else None,
                created_at=now,
                updated_at=now,
            )
            self.session.add(existing_eval)
        else:
            existing_eval.evaluated_by_user_id = context.actor_id
            existing_eval.question_evaluations = q_evals
            if "overall_feedback" in req.model_fields_set:
                existing_eval.overall_feedback = (
                    req.overall_feedback.strip() if req.overall_feedback else None
                )
            existing_eval.updated_at = now

        _, ev_status, awarded_total, max_total = self._compute_question_evals(
            ver, att, existing_eval
        )
        existing_eval.evaluation_status = ev_status
        existing_eval.awarded_total_marks = awarded_total
        existing_eval.max_total_marks = max_total

        if assessment.latest_result_version > 0 and prev_total != awarded_total:
            if not (req.correction_reason or "").strip():
                raise AccessError(
                    422,
                    "correction_reason_required",
                    "A correction reason is required when modifying marks after results have been published",
                )
            audit_action = "post_publish_correction"
        else:
            audit_action = "evaluation_saved"

        self.session.add(
            OfficialEvaluationAuditLog(
                tenant_id=context.tenant_id,
                id=uuid4(),
                assessment_id=att.assessment_id,
                attempt_id=att.id,
                actor_user_id=context.actor_id,
                action=audit_action,
                reason=req.correction_reason.strip() if req.correction_reason else None,
                previous_total_marks=prev_total,
                new_total_marks=awarded_total,
                created_at=now,
            )
        )
        self.session.flush()
        return self.get_attempt_evaluation(context, att.id)

    def publish_results(
        self,
        context: TenantContext,
        assessment_id: UUID,
        req: ResultPublishRequest,
    ) -> ResultPublicationSummary:
        now = datetime.now(UTC)
        assessment = self._require_assessment(context.tenant_id, assessment_id)
        self._finalize_expired_attempts_for_assessment(
            context.tenant_id, assessment_id, now
        )
        if not self._is_closed_for_results(assessment, now):
            raise AccessError(
                409,
                "assessment_still_open",
                "Results can only be published after the assessment is closed or its availability window has ended",
            )
        if assessment.latest_result_version > 0 and not (req.correction_reason or "").strip():
            raise AccessError(
                422,
                "correction_reason_required",
                "A correction reason is required when publishing a revised result version",
            )

        attempts = self.session.scalars(
            select(OfficialAssessmentAttempt).where(
                OfficialAssessmentAttempt.tenant_id == context.tenant_id,
                OfficialAssessmentAttempt.assessment_id == assessment_id,
            )
        ).all()
        if not attempts:
            raise AccessError(
                409,
                "no_attempts_to_publish",
                "Cannot publish results when no student attempts exist",
            )
        if any(a.status == "in_progress" for a in attempts):
            raise AccessError(
                409,
                "evaluation_incomplete",
                "Cannot publish results while student attempts are still in progress",
            )

        evals = self.session.scalars(
            select(OfficialAttemptEvaluation).where(
                OfficialAttemptEvaluation.tenant_id == context.tenant_id,
                OfficialAttemptEvaluation.assessment_id == assessment_id,
            )
        ).all()
        eval_by_attempt = {e.attempt_id: e for e in evals}
        ver_ids = list({a.version_id for a in attempts})
        vers = self.session.scalars(
            select(OfficialAssessmentVersion).where(
                OfficialAssessmentVersion.tenant_id == context.tenant_id,
                OfficialAssessmentVersion.id.in_(ver_ids),
            )
        ).all()
        ver_map = {v.id: v for v in vers}

        snapshot: dict[str, dict[str, object]] = {}
        for att in attempts:
            ver = ver_map[att.version_id]
            existing_eval = eval_by_attempt.get(att.id)
            details, ev_status, awarded_total, max_total = self._compute_question_evals(
                ver, att, existing_eval
            )
            if ev_status != "completed":
                raise AccessError(
                    409,
                    "evaluation_incomplete",
                    "All short-answer and descriptive questions must be graded before publishing results",
                )
            snapshot[str(att.student_user_id)] = {
                "attempt_id": str(att.id),
                "awarded_total_marks": float(awarded_total),
                "max_total_marks": float(max_total),
                "overall_feedback": existing_eval.overall_feedback if existing_eval else None,
                "questions": [
                    {
                        "question_id": d.question_id,
                        "order_index": d.order_index,
                        "question_type": d.question_type,
                        "prompt": d.prompt,
                        "max_marks": d.max_marks,
                        "awarded_marks": d.awarded_marks,
                        "feedback": d.feedback,
                        "selected_option_id": d.selected_option_id,
                        "text_response": d.text_response,
                        "options": [o.model_dump(mode="json") for o in d.options],
                    }
                    for d in details
                ],
            }

        next_ver = assessment.latest_result_version + 1
        pub_id = uuid4()
        pub = OfficialAssessmentResultPublication(
            tenant_id=context.tenant_id,
            id=pub_id,
            assessment_id=assessment.id,
            offering_id=assessment.offering_id,
            version_number=next_ver,
            published_by_user_id=context.actor_id,
            correction_reason=req.correction_reason.strip() if req.correction_reason else None,
            results_snapshot=snapshot,
            created_at=now,
        )
        self.session.add(pub)
        assessment.latest_result_version = next_ver
        assessment.results_published_at = now
        assessment.updated_at = now
        self.session.add(
            OfficialEvaluationAuditLog(
                tenant_id=context.tenant_id,
                id=uuid4(),
                assessment_id=assessment.id,
                attempt_id=None,
                actor_user_id=context.actor_id,
                action="results_published",
                reason=req.correction_reason.strip() if req.correction_reason else None,
                previous_total_marks=None,
                new_total_marks=None,
                created_at=now,
            )
        )
        self.session.flush()
        return ResultPublicationSummary(
            publication_id=pub_id,
            version_number=next_ver,
            published_by_user_id=context.actor_id,
            correction_reason=pub.correction_reason,
            student_count=len(snapshot),
            created_at=now,
        )

    def get_my_published_result(
        self, context: TenantContext, assessment_id: UUID
    ) -> StudentPublishedResultDetail:
        assessment = self._require_assessment(context.tenant_id, assessment_id)
        if assessment.latest_result_version <= 0:
            raise AccessError(
                404,
                "results_not_published",
                "Results for this assessment have not been published yet",
            )
        pub = self.session.scalar(
            select(OfficialAssessmentResultPublication).where(
                OfficialAssessmentResultPublication.tenant_id == context.tenant_id,
                OfficialAssessmentResultPublication.assessment_id == assessment_id,
                OfficialAssessmentResultPublication.version_number
                == assessment.latest_result_version,
            )
        )
        if pub is None:
            raise AccessError(
                404,
                "results_not_published",
                "Published result version was not found",
            )
        entry = (pub.results_snapshot or {}).get(str(context.actor_id))
        if entry is None:
            raise AccessError(
                404,
                "result_not_found",
                "No published result is available for your account",
            )
        q_views = tuple(
            StudentQuestionResultView.model_validate(q)
            for q in entry.get("questions", [])  # type: ignore[union-attr]
        )
        return StudentPublishedResultDetail(
            assessment_id=assessment.id,
            title=assessment.title,
            kind=assessment.kind,  # type: ignore[arg-type]
            result_version=pub.version_number,
            published_at=pub.created_at,
            awarded_total_marks=float(entry["awarded_total_marks"]),  # type: ignore[arg-type]
            max_total_marks=float(entry["max_total_marks"]),  # type: ignore[arg-type]
            overall_feedback=entry.get("overall_feedback"),  # type: ignore[arg-type]
            questions=q_views,
        )

    def _latest_publications_for_offerings(
        self, tenant_id: UUID, offering_ids: list[UUID]
    ) -> list[tuple[OfficialAssessment, OfficialAssessmentResultPublication]]:
        if not offering_ids:
            return []
        assessments = self.session.scalars(
            select(OfficialAssessment)
            .where(
                OfficialAssessment.tenant_id == tenant_id,
                OfficialAssessment.offering_id.in_(offering_ids),
                OfficialAssessment.latest_result_version > 0,
            )
            .order_by(OfficialAssessment.results_published_at.asc())
        ).all()
        if not assessments:
            return []
        a_ids = [a.id for a in assessments]
        pubs = self.session.scalars(
            select(OfficialAssessmentResultPublication).where(
                OfficialAssessmentResultPublication.tenant_id == tenant_id,
                OfficialAssessmentResultPublication.assessment_id.in_(a_ids),
            )
        ).all()
        pub_by_key = {(p.assessment_id, p.version_number): p for p in pubs}
        out: list[tuple[OfficialAssessment, OfficialAssessmentResultPublication]] = []
        for a in assessments:
            pub = pub_by_key.get((a.id, a.latest_result_version))
            if pub is not None:
                out.append((a, pub))
        return out

    @staticmethod
    def _competition_ranks(
        items: list[tuple[UUID, str, float | None]],
    ) -> dict[UUID, tuple[int | None, bool]]:
        """Assign standard competition ranks (1, 1, 3) descending by percentage."""
        present = [item for item in items if item[2] is not None]
        present.sort(key=lambda it: (-it[2], it[1].lower(), str(it[0])))  # type: ignore[operator]
        ranks: dict[UUID, tuple[int | None, bool]] = {
            item[0]: (None, False) for item in items if item[2] is None
        }
        pct_counts: dict[float, int] = {}
        for _, _, pct in present:
            assert pct is not None
            pct_counts[pct] = pct_counts.get(pct, 0) + 1
        prev_pct: float | None = None
        prev_rank = 0
        for idx, (uid, _, pct) in enumerate(present):
            assert pct is not None
            rank = prev_rank if (prev_pct is not None and pct == prev_pct) else (idx + 1)
            ranks[uid] = (rank, pct_counts[pct] > 1)
            prev_pct = pct
            prev_rank = rank
        return ranks

    @staticmethod
    def _publication_max_marks(pub: OfficialAssessmentResultPublication) -> float:
        """Absent students use the largest immutable attempt maximum in this result.

        Publications can contain multiple assessment versions. Present students
        retain their own maximum; absence has no attempt version to select from.
        Never infer historical marks from the current draft or current roster.
        """
        if not pub.results_snapshot:
            raise AccessError(409, "invalid_result_snapshot", "Published results contain no mark denominators")
        return max(float(str(entry["max_total_marks"])) for entry in pub.results_snapshot.values())

    def get_subject_performance(
        self, context: TenantContext, offering_id: UUID
    ) -> SubjectPerformanceDashboardResponse:
        from ..institution.public import offering_enrolled_students, offering_metadata

        meta = offering_metadata(self.session, context.tenant_id, offering_id)
        if meta is None:
            raise AccessError(404, "offering_not_found", "Subject offering was not found")
        off_name, subj_name, sec_name = meta
        enrolled = offering_enrolled_students(
            self.session, context.tenant_id, offering_id
        )
        enrolled_ids = {uid for uid, _, _ in enrolled}
        pubs = self._latest_publications_for_offerings(context.tenant_id, [offering_id])

        # Per-student accumulators across latest published results
        stu_awarded: dict[UUID, float] = {uid: 0.0 for uid in enrolled_ids}
        stu_completed: dict[UUID, int] = {uid: 0 for uid in enrolled_ids}
        stu_absent: dict[UUID, int] = {uid: 0 for uid in enrolled_ids}
        stu_max: dict[UUID, float] = {uid: 0.0 for uid in enrolled_ids}

        assessment_stats: list[AssessmentPerformanceStats] = []
        for assessment, pub in pubs:
            snapshot = pub.results_snapshot or {}
            present_pcts: list[float] = []
            present_marks: list[float] = []
            max_m = self._publication_max_marks(pub)
            for uid in enrolled_ids:
                entry = snapshot.get(str(uid))
                if entry is not None:
                    aw = float(entry["awarded_total_marks"])  # type: ignore[arg-type]
                    mx = float(entry["max_total_marks"])  # type: ignore[arg-type]
                    stu_max[uid] += mx
                    stu_awarded[uid] += aw
                    stu_completed[uid] += 1
                    present_marks.append(aw)
                    if mx > 0:
                        present_pcts.append(round((aw / mx) * 100.0, 2))
                else:
                    stu_absent[uid] += 1
                    stu_max[uid] += max_m
            present_cnt = len(present_marks)
            absent_cnt = len(enrolled_ids) - present_cnt
            assessment_stats.append(
                AssessmentPerformanceStats(
                    assessment_id=assessment.id,
                    title=assessment.title,
                    kind=assessment.kind,  # type: ignore[arg-type]
                    result_version=pub.version_number,
                    published_at=pub.created_at,
                    max_marks=max_m,
                    present_count=present_cnt,
                    absent_count=absent_cnt,
                    average_marks=(
                        round(sum(present_marks) / present_cnt, 2)
                        if present_cnt > 0
                        else None
                    ),
                    average_percentage=(
                        round(sum(present_pcts) / len(present_pcts), 2)
                        if present_pcts
                        else None
                    ),
                    highest_percentage=max(present_pcts) if present_pcts else None,
                    lowest_percentage=min(present_pcts) if present_pcts else None,
                )
            )

        rank_inputs: list[tuple[UUID, str, float | None]] = []
        pct_by_student: dict[UUID, float | None] = {}
        for uid, s_name, _ in enrolled:
            pct = (
                round((stu_awarded[uid] / stu_max[uid]) * 100.0, 2)
                if (stu_max[uid] > 0 and stu_completed[uid] > 0)
                else None
            )
            pct_by_student[uid] = pct
            rank_inputs.append((uid, s_name, pct))
        ranks = self._competition_ranks(rank_inputs)

        ranking_rows: list[StudentSubjectRankingRow] = []
        for uid, s_name, s_roll in enrolled:
            rank, tied = ranks[uid]
            ranking_rows.append(
                StudentSubjectRankingRow(
                    rank=rank,
                    tied=tied,
                    student_user_id=uid,
                    student_name=s_name,
                    roll_number=s_roll,
                    assessments_completed=stu_completed[uid],
                    published_assessments_count=len(pubs),
                    absent_count=stu_absent[uid],
                    total_awarded_marks=round(stu_awarded[uid], 2),
                    total_max_marks=round(stu_max[uid], 2),
                    percentage=pct_by_student[uid],
                )
            )
        ranking_rows.sort(
            key=lambda r: (
                r.rank if r.rank is not None else 10**9,
                r.roll_number or "~",
                r.student_name.lower(),
            )
        )

        present_student_pcts = [p for p in pct_by_student.values() if p is not None]
        avg_pct = (
            round(sum(present_student_pcts) / len(present_student_pcts), 2)
            if present_student_pcts
            else None
        )
        return SubjectPerformanceDashboardResponse(
            offering_id=offering_id,
            offering_name=off_name,
            subject_name=subj_name,
            section_name=sec_name,
            enrolled_count=len(enrolled),
            published_assessments_count=len(pubs),
            average_percentage=avg_pct,
            assessments=tuple(assessment_stats),
            rankings=tuple(ranking_rows),
        )

    def get_class_performance(
        self, context: TenantContext, section_id: UUID
    ) -> ClassPerformanceDashboardResponse:
        from ..institution.public import (
            offering_enrolled_students,
            section_offerings_metadata,
        )

        sec_meta = section_offerings_metadata(
            self.session, context.tenant_id, section_id
        )
        if sec_meta is None:
            raise AccessError(404, "section_not_found", "Section was not found")
        sec_name, sec_offerings = sec_meta
        off_ids = [oid for oid, _, _ in sec_offerings]
        pubs = self._latest_publications_for_offerings(context.tenant_id, off_ids)
        pubs_by_off: dict[UUID, list[tuple[OfficialAssessment, OfficialAssessmentResultPublication]]] = {
            oid: [] for oid in off_ids
        }
        for a, p in pubs:
            pubs_by_off.setdefault(a.offering_id, []).append((a, p))

        # Union of active enrolled students across section's offerings
        students_map: dict[UUID, tuple[str, str | None]] = {}
        enrolled_by_off: dict[UUID, set[UUID]] = {}
        for oid, _, _ in sec_offerings:
            enr = offering_enrolled_students(self.session, context.tenant_id, oid)
            enrolled_by_off[oid] = {uid for uid, _, _ in enr}
            for uid, s_name, s_roll in enr:
                students_map[uid] = (s_name, s_roll)

        subj_summaries: list[ClassSubjectPerformanceSummary] = []
        # (student_id, off_id) -> (awarded, max, completed, absent)
        stu_off_stats: dict[tuple[UUID, UUID], tuple[float, float, int, int]] = {}

        for oid, off_name, subj_name in sec_offerings:
            off_pubs = pubs_by_off.get(oid, [])
            publication_maxima = {p.id: self._publication_max_marks(p) for _, p in off_pubs}
            enr_set = enrolled_by_off.get(oid, set())
            off_pcts: list[float] = []
            present_slots = 0
            absent_slots = 0
            for uid in enr_set:
                aw_sum = 0.0
                max_sum = 0.0
                comp = 0
                abs_c = 0
                for _, p in off_pubs:
                    entry = (p.results_snapshot or {}).get(str(uid))
                    if entry is not None:
                        aw_sum += float(entry["awarded_total_marks"])  # type: ignore[arg-type]
                        max_sum += float(str(entry["max_total_marks"]))
                        comp += 1
                        present_slots += 1
                    else:
                        max_sum += publication_maxima[p.id]
                        abs_c += 1
                        absent_slots += 1
                stu_off_stats[(uid, oid)] = (aw_sum, max_sum, comp, abs_c)
                if max_sum > 0 and comp > 0:
                    off_pcts.append(round((aw_sum / max_sum) * 100.0, 2))
            subj_summaries.append(
                ClassSubjectPerformanceSummary(
                    offering_id=oid,
                    offering_name=off_name,
                    subject_name=subj_name,
                    published_assessments_count=len(off_pubs),
                    present_count=present_slots,
                    absent_count=absent_slots,
                    average_percentage=(
                        round(sum(off_pcts) / len(off_pcts), 2) if off_pcts else None
                    ),
                )
            )

        rank_inputs: list[tuple[UUID, str, float | None]] = []
        stu_totals: dict[UUID, tuple[float, float, int, int, int, float | None, list[ClassStudentSubjectScore]]] = {}
        for uid, (s_name, _) in students_map.items():
            tot_aw = 0.0
            tot_mx = 0.0
            tot_comp = 0
            tot_abs = 0
            tot_pub = 0
            subj_scores: list[ClassStudentSubjectScore] = []
            for oid, _, subj_name in sec_offerings:
                if uid not in enrolled_by_off.get(oid, set()):
                    continue
                off_pubs_len = len(pubs_by_off.get(oid, []))
                tot_pub += off_pubs_len
                aw, mx, comp, abs_c = stu_off_stats.get((uid, oid), (0.0, 0.0, 0, 0))
                tot_aw += aw
                tot_mx += mx
                tot_comp += comp
                tot_abs += abs_c
                subj_scores.append(
                    ClassStudentSubjectScore(
                        offering_id=oid,
                        subject_name=subj_name,
                        assessments_completed=comp,
                        published_assessments_count=off_pubs_len,
                        percentage=(
                            round((aw / mx) * 100.0, 2)
                            if (mx > 0 and comp > 0)
                            else None
                        ),
                    )
                )
            ov_pct = (
                round((tot_aw / tot_mx) * 100.0, 2)
                if (tot_mx > 0 and tot_comp > 0)
                else None
            )
            stu_totals[uid] = (tot_aw, tot_mx, tot_comp, tot_pub, tot_abs, ov_pct, subj_scores)
            rank_inputs.append((uid, s_name, ov_pct))

        ranks = self._competition_ranks(rank_inputs)
        rows: list[ClassStudentPerformanceRow] = []
        for uid, (s_name, s_roll) in students_map.items():
            tot_aw, tot_mx, tot_comp, tot_pub, tot_abs, ov_pct, subj_scores = stu_totals[uid]
            rank, tied = ranks[uid]
            rows.append(
                ClassStudentPerformanceRow(
                    rank=rank,
                    tied=tied,
                    student_user_id=uid,
                    student_name=s_name,
                    roll_number=s_roll,
                    assessments_completed=tot_comp,
                    published_assessments_count=tot_pub,
                    absent_count=tot_abs,
                    total_awarded_marks=round(tot_aw, 2),
                    total_max_marks=round(tot_mx, 2),
                    overall_percentage=ov_pct,
                    subjects=tuple(subj_scores),
                )
            )
        rows.sort(
            key=lambda r: (
                r.rank if r.rank is not None else 10**9,
                r.roll_number or "~",
                r.student_name.lower(),
            )
        )
        all_ov = [r.overall_percentage for r in rows if r.overall_percentage is not None]
        return ClassPerformanceDashboardResponse(
            section_id=section_id,
            section_name=sec_name,
            published_assessments_count=len(pubs),
            class_average_percentage=(
                round(sum(all_ov) / len(all_ov), 2) if all_ov else None
            ),
            subjects=tuple(subj_summaries),
            rankings=tuple(rows),
        )

    def get_student_personal_performance(
        self, context: TenantContext
    ) -> StudentPersonalPerformanceResponse:
        from ..institution.public import student_enrolled_offerings_metadata

        enr_offerings = student_enrolled_offerings_metadata(
            self.session, context.tenant_id, context.actor_id
        )
        subj_summaries: list[StudentSubjectPerformanceSummary] = []
        trends: list[StudentPerformanceTrendPoint] = []
        tot_aw = 0.0
        tot_mx = 0.0
        tot_comp = 0
        tot_pub = 0
        tot_abs = 0

        for oid, off_name, subj_name, sec_name in enr_offerings:
            subj_perf = self.get_subject_performance(context, oid)
            my_row = next(
                (r for r in subj_perf.rankings if r.student_user_id == context.actor_id),
                None,
            )
            cohort_size = sum(1 for r in subj_perf.rankings if r.rank is not None)
            if my_row is not None:
                tot_aw += my_row.total_awarded_marks
                tot_mx += my_row.total_max_marks
                tot_comp += my_row.assessments_completed
                tot_pub += my_row.published_assessments_count
                tot_abs += my_row.absent_count
                subj_summaries.append(
                    StudentSubjectPerformanceSummary(
                        offering_id=oid,
                        offering_name=off_name,
                        subject_name=subj_name,
                        section_name=sec_name,
                        rank=my_row.rank,
                        cohort_size=cohort_size,
                        tied=my_row.tied,
                        assessments_completed=my_row.assessments_completed,
                        published_assessments_count=my_row.published_assessments_count,
                        absent_count=my_row.absent_count,
                        total_awarded_marks=my_row.total_awarded_marks,
                        total_max_marks=my_row.total_max_marks,
                        percentage=my_row.percentage,
                    )
                )

            pubs = self._latest_publications_for_offerings(context.tenant_id, [oid])
            for assessment, pub in pubs:
                entry = (pub.results_snapshot or {}).get(str(context.actor_id))
                if entry is not None:
                    aw = float(entry["awarded_total_marks"])  # type: ignore[arg-type]
                    mx = float(entry["max_total_marks"])  # type: ignore[arg-type]
                    trends.append(
                        StudentPerformanceTrendPoint(
                            assessment_id=assessment.id,
                            offering_id=oid,
                            subject_name=subj_name,
                            title=assessment.title,
                            kind=assessment.kind,  # type: ignore[arg-type]
                            result_version=pub.version_number,
                            published_at=pub.created_at,
                            status="present",
                            awarded_marks=aw,
                            max_marks=mx,
                            percentage=round((aw / mx) * 100.0, 2) if mx > 0 else None,
                        )
                    )
                else:
                    trends.append(
                        StudentPerformanceTrendPoint(
                            assessment_id=assessment.id,
                            offering_id=oid,
                            subject_name=subj_name,
                            title=assessment.title,
                            kind=assessment.kind,  # type: ignore[arg-type]
                            result_version=pub.version_number,
                            published_at=pub.created_at,
                            status="absent",
                            awarded_marks=None,
                            max_marks=self._publication_max_marks(pub),
                            percentage=None,
                        )
                    )

        trends.sort(key=lambda t: t.published_at)
        return StudentPersonalPerformanceResponse(
            assessments_completed=tot_comp,
            published_assessments_count=tot_pub,
            absent_count=tot_abs,
            total_awarded_marks=round(tot_aw, 2),
            total_max_marks=round(tot_mx, 2),
            overall_percentage=round((tot_aw / tot_mx) * 100.0, 2) if tot_mx > 0 else None,
            subjects=tuple(subj_summaries),
            trends=tuple(trends),
        )

    def get_institution_performance(
        self,
        context: TenantContext,
        *,
        offering_ids: set[UUID] | None = None,
    ) -> InstitutionPerformanceDashboardResponse:
        from ..institution.public import institution_offerings_metadata

        all_offerings = institution_offerings_metadata(self.session, context.tenant_id)
        if offering_ids is not None:
            all_offerings = [row for row in all_offerings if row[0] in offering_ids]
        rows: list[InstitutionOfferingPerformanceRow] = []
        pcts: list[float] = []
        total_pub = 0
        with_results = 0

        for oid, _, _, _, _ in all_offerings:
            subj_perf = self.get_subject_performance(context, oid)
            total_pub += subj_perf.published_assessments_count
            if subj_perf.published_assessments_count > 0:
                with_results += 1
            if subj_perf.average_percentage is not None:
                pcts.append(subj_perf.average_percentage)
            rows.append(
                InstitutionOfferingPerformanceRow(
                    offering_id=oid,
                    offering_name=subj_perf.offering_name,
                    subject_name=subj_perf.subject_name,
                    section_name=subj_perf.section_name,
                    enrolled_count=subj_perf.enrolled_count,
                    published_assessments_count=subj_perf.published_assessments_count,
                    average_percentage=subj_perf.average_percentage,
                )
            )

        return InstitutionPerformanceDashboardResponse(
            total_offerings=len(all_offerings),
            offerings_with_results=with_results,
            total_published_assessments=total_pub,
            institution_average_percentage=(
                round(sum(pcts) / len(pcts), 2) if pcts else None
            ),
            offerings=tuple(rows),
        )
