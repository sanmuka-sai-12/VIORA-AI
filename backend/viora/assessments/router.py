"""HTTP router for official classroom quizzes and examinations."""

from uuid import UUID

from fastapi import APIRouter, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..contracts import ResourceRef
from ..security import AccessError, TransactionalAccess
from .repository import SqlAssessmentRepository
from .schemas import (
    AssessmentEvaluationDashboardResponse,
    AttemptEvaluationDetail,
    AttemptEvaluationSaveRequest,
    ClassPerformanceDashboardResponse,
    InstitutionPerformanceDashboardResponse,
    OfficialAssessmentCreateRequest,
    OfficialAssessmentDetail,
    OfficialAssessmentListResponse,
    OfficialAssessmentUpdateRequest,
    OfficialAttemptDetail,
    OfficialAttemptSaveRequest,
    OfficialAttemptSubmitRequest,
    ResultPublicationSummary,
    ResultPublishRequest,
    StudentPersonalPerformanceResponse,
    StudentPublishedResultDetail,
    SubjectPerformanceDashboardResponse,
)


def _token(bearer: HTTPAuthorizationCredentials | None) -> str | None:
    return bearer.credentials if bearer else None


def build_assessments_router(access: TransactionalAccess) -> APIRouter:
    router = APIRouter(tags=["assessments"])
    bearer_dep = Security(HTTPBearer(auto_error=False))

    def _repo(scope) -> SqlAssessmentRepository:
        if scope.session is None:
            raise AccessError(
                503,
                "persistence_unavailable",
                "Database persistence is required for assessments",
            )
        return SqlAssessmentRepository(scope.session)

    @router.get(
        "/tenants/{tenant_id}/offerings/{offering_id}/assessments",
        response_model=OfficialAssessmentListResponse,
    )
    def list_offering_assessments(
        tenant_id: UUID,
        offering_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentListResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="offering", resource_id=offering_id)
        with access.transaction(_token(bearer), "assessment.list", ref) as scope:
            from ..institution.public import offering_actor_access

            actor_access = offering_actor_access(
                scope.session, tenant_id, scope.context.actor_id, offering_id
            )
            items = _repo(scope).list_offering_assessments(
                scope.context,
                offering_id,
                include_unpublished=actor_access.is_assigned_teacher,
            )
            return OfficialAssessmentListResponse(items=items)

    @router.post(
        "/tenants/{tenant_id}/offerings/{offering_id}/assessments",
        response_model=OfficialAssessmentDetail,
        status_code=status.HTTP_201_CREATED,
    )
    def create_offering_assessment(
        tenant_id: UUID,
        offering_id: UUID,
        payload: OfficialAssessmentCreateRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="offering", resource_id=offering_id)
        with access.transaction(_token(bearer), "assessment.create", ref) as scope:
            return _repo(scope).create_assessment(scope.context, offering_id, payload)

    @router.get(
        "/tenants/{tenant_id}/assessments/{assessment_id}",
        response_model=OfficialAssessmentDetail,
    )
    def get_assessment_detail(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.read", ref) as scope:
            from ..institution.public import offering_actor_access

            repo = _repo(scope)
            info = repo.assessment_access_info(tenant_id, assessment_id)
            include_teacher = False
            if info is not None and "subject_teacher" in scope.context.roles:
                include_teacher = offering_actor_access(
                    scope.session, tenant_id, scope.context.actor_id, info.offering_id
                ).is_assigned_teacher
            return repo.get_assessment(
                scope.context, assessment_id, include_teacher_fields=include_teacher
            )

    @router.patch(
        "/tenants/{tenant_id}/assessments/{assessment_id}",
        response_model=OfficialAssessmentDetail,
    )
    def update_assessment_draft(
        tenant_id: UUID,
        assessment_id: UUID,
        payload: OfficialAssessmentUpdateRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.update", ref) as scope:
            return _repo(scope).update_assessment(scope.context, assessment_id, payload)

    @router.post(
        "/tenants/{tenant_id}/assessments/{assessment_id}/publish",
        response_model=OfficialAssessmentDetail,
    )
    def publish_assessment(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.publish", ref) as scope:
            return _repo(scope).publish_assessment(scope.context, assessment_id)

    @router.post(
        "/tenants/{tenant_id}/assessments/{assessment_id}/withdraw",
        response_model=OfficialAssessmentDetail,
    )
    def withdraw_assessment(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAssessmentDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.withdraw", ref) as scope:
            return _repo(scope).withdraw_assessment(scope.context, assessment_id)

    @router.delete(
        "/tenants/{tenant_id}/assessments/{assessment_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete_draft_assessment(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> None:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.delete", ref) as scope:
            _repo(scope).delete_draft_assessment(scope.context, assessment_id)

    @router.get(
        "/tenants/{tenant_id}/assessments/{assessment_id}/my-attempt",
        response_model=OfficialAttemptDetail,
    )
    def get_my_assessment_attempt(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAttemptDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.attempt.read", ref) as scope:
            return _repo(scope).get_my_attempt(scope.context, assessment_id)

    @router.post(
        "/tenants/{tenant_id}/assessments/{assessment_id}/attempts/start",
        response_model=OfficialAttemptDetail,
    )
    def start_assessment_attempt(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAttemptDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.attempt.start", ref) as scope:
            return _repo(scope).start_attempt(scope.context, assessment_id)

    @router.get(
        "/tenants/{tenant_id}/assessment-attempts/{attempt_id}",
        response_model=OfficialAttemptDetail,
    )
    def get_assessment_attempt(
        tenant_id: UUID,
        attempt_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAttemptDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment_attempt", resource_id=attempt_id)
        with access.transaction(_token(bearer), "attempt.read", ref) as scope:
            return _repo(scope).get_attempt(scope.context, attempt_id)

    @router.patch(
        "/tenants/{tenant_id}/assessment-attempts/{attempt_id}/responses",
        response_model=OfficialAttemptDetail,
    )
    def autosave_assessment_attempt(
        tenant_id: UUID,
        attempt_id: UUID,
        payload: OfficialAttemptSaveRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAttemptDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment_attempt", resource_id=attempt_id)
        with access.transaction(_token(bearer), "attempt.update", ref) as scope:
            return _repo(scope).save_attempt_responses(
                scope.context, attempt_id, payload
            )

    @router.post(
        "/tenants/{tenant_id}/assessment-attempts/{attempt_id}/submit",
        response_model=OfficialAttemptDetail,
    )
    def submit_assessment_attempt(
        tenant_id: UUID,
        attempt_id: UUID,
        payload: OfficialAttemptSubmitRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> OfficialAttemptDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment_attempt", resource_id=attempt_id)
        with access.transaction(_token(bearer), "attempt.submit", ref) as scope:
            return _repo(scope).submit_attempt(scope.context, attempt_id, payload)

    @router.get(
        "/tenants/{tenant_id}/assessments/{assessment_id}/evaluations",
        response_model=AssessmentEvaluationDashboardResponse,
    )
    def get_assessment_evaluations(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> AssessmentEvaluationDashboardResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.evaluate", ref) as scope:
            return _repo(scope).get_evaluation_dashboard(scope.context, assessment_id)

    @router.get(
        "/tenants/{tenant_id}/assessment-attempts/{attempt_id}/evaluation",
        response_model=AttemptEvaluationDetail,
    )
    def get_attempt_evaluation(
        tenant_id: UUID,
        attempt_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> AttemptEvaluationDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment_attempt", resource_id=attempt_id)
        with access.transaction(_token(bearer), "attempt.evaluate.read", ref) as scope:
            return _repo(scope).get_attempt_evaluation(scope.context, attempt_id)

    @router.put(
        "/tenants/{tenant_id}/assessment-attempts/{attempt_id}/evaluation",
        response_model=AttemptEvaluationDetail,
    )
    def save_attempt_evaluation(
        tenant_id: UUID,
        attempt_id: UUID,
        payload: AttemptEvaluationSaveRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> AttemptEvaluationDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment_attempt", resource_id=attempt_id)
        with access.transaction(_token(bearer), "attempt.evaluate.write", ref) as scope:
            return _repo(scope).save_attempt_evaluation(
                scope.context, attempt_id, payload
            )

    @router.post(
        "/tenants/{tenant_id}/assessments/{assessment_id}/results/publish",
        response_model=ResultPublicationSummary,
    )
    def publish_assessment_results(
        tenant_id: UUID,
        assessment_id: UUID,
        payload: ResultPublishRequest,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> ResultPublicationSummary:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.results.publish", ref) as scope:
            return _repo(scope).publish_results(scope.context, assessment_id, payload)

    @router.get(
        "/tenants/{tenant_id}/assessments/{assessment_id}/my-result",
        response_model=StudentPublishedResultDetail,
    )
    def get_my_assessment_result(
        tenant_id: UUID,
        assessment_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> StudentPublishedResultDetail:
        ref = ResourceRef(tenant_id=tenant_id, kind="assessment", resource_id=assessment_id)
        with access.transaction(_token(bearer), "assessment.result.read", ref) as scope:
            return _repo(scope).get_my_published_result(scope.context, assessment_id)

    @router.get(
        "/tenants/{tenant_id}/offerings/{offering_id}/performance",
        response_model=SubjectPerformanceDashboardResponse,
    )
    def get_offering_performance(
        tenant_id: UUID,
        offering_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> SubjectPerformanceDashboardResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="offering", resource_id=offering_id)
        with access.transaction(_token(bearer), "assessment.performance.read", ref) as scope:
            return _repo(scope).get_subject_performance(scope.context, offering_id)

    @router.get(
        "/tenants/{tenant_id}/sections/{section_id}/performance",
        response_model=ClassPerformanceDashboardResponse,
    )
    def get_section_performance(
        tenant_id: UUID,
        section_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> ClassPerformanceDashboardResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="section", resource_id=section_id)
        with access.transaction(_token(bearer), "section.performance.read", ref) as scope:
            return _repo(scope).get_class_performance(scope.context, section_id)

    @router.get(
        "/tenants/{tenant_id}/my-performance",
        response_model=StudentPersonalPerformanceResponse,
    )
    def get_my_performance(
        tenant_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> StudentPersonalPerformanceResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="institution", resource_id=tenant_id)
        with access.transaction(_token(bearer), "student.performance.read", ref) as scope:
            return _repo(scope).get_student_personal_performance(scope.context)

    @router.get(
        "/tenants/{tenant_id}/institution-performance",
        response_model=InstitutionPerformanceDashboardResponse,
        operation_id="readInstitutionPerformance",
    )
    def get_institution_performance(
        tenant_id: UUID,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> InstitutionPerformanceDashboardResponse:
        ref = ResourceRef(tenant_id=tenant_id, kind="institution", resource_id=tenant_id)
        with access.transaction(_token(bearer), "institution.performance.read", ref) as scope:
            return _repo(scope).get_institution_performance(scope.context)

    @router.get(
        "/tenants/{tenant_id}/department-performance",
        response_model=InstitutionPerformanceDashboardResponse,
        operation_id="readDepartmentPerformance",
    )
    def get_department_performance(
        tenant_id: UUID,
        department_id: UUID | None = None,
        bearer: HTTPAuthorizationCredentials | None = bearer_dep,
    ) -> InstitutionPerformanceDashboardResponse:
        from ..institution.public import department_offerings_metadata

        ref = ResourceRef(tenant_id=tenant_id, kind="institution", resource_id=tenant_id)
        with access.transaction(_token(bearer), "department.performance.read", ref) as scope:
            dept_offerings = department_offerings_metadata(
                scope.session,
                tenant_id,
                scope.context.actor_id,
                scope.context.roles,
                department_id=department_id,
            )
            return _repo(scope).get_institution_performance(
                scope.context, offering_ids={row[0] for row in dept_offerings}
            )

    return router
