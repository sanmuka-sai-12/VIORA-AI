"""HTTP router for official classroom quizzes and examinations."""

from uuid import UUID

from fastapi import APIRouter, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..contracts import ResourceRef
from ..security import AccessError, TransactionalAccess
from .repository import SqlAssessmentRepository
from .schemas import (
    OfficialAssessmentCreateRequest,
    OfficialAssessmentDetail,
    OfficialAssessmentListResponse,
    OfficialAssessmentUpdateRequest,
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
            include_unpublished = "subject_teacher" in scope.context.roles
            items = _repo(scope).list_offering_assessments(
                scope.context,
                offering_id,
                include_unpublished=include_unpublished,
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
            include_teacher = "subject_teacher" in scope.context.roles
            return _repo(scope).get_assessment(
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

    return router
