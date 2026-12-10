from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .ai.public import AIGateway
from .assessments.public import register_models as register_assessments
from .assessments.public import router as assessments_router
from .authorization.public import AuthorizationService
from .authorization.public import register_models as register_authorization
from .config import Settings
from .contracts import ErrorResponse
from .db import Database
from .health import health_router
from .http import Correlation, MultipartLimitMiddleware, configure_errors
from .identity.public import (
    AuthService,
    ManagedOnboardingService,
    auth_router,
    build_auth_service,
    build_managed_onboarding_service,
    membership_router,
)
from .identity.public import register_models as register_identity
from .institution.public import register_models as register_institution
from .institution.public import router as institution_router
from .knowledge import public as knowledge
from .security import Access
from .sources import public as sources
from .storage.public import ArtifactStore
from .workflow.public import register_models as register_workflow


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    access: Access | None = None,
    *,
    ai_gateway: AIGateway | None = None,
    artifact_store: ArtifactStore | None = None,
    auth_service: AuthService | None = None,
    onboarding_service: ManagedOnboardingService | None = None,
) -> FastAPI:
    register_authorization()
    register_institution()
    register_identity()
    register_assessments()
    knowledge.register_models()
    register_workflow()
    config = settings or Settings.load()
    db = database or Database(config)
    if config.environment == "production" and config.auth is None:
        raise ValueError("AUTH_SIGNING_KEY is required in production")
    resolved_auth = auth_service or (
        build_auth_service(db, config) if config.auth is not None else None
    )
    resolved_onboarding = onboarding_service or (
        build_managed_onboarding_service(db, config)
        if config.auth is not None
        else None
    )
    effective_access = access or AuthorizationService(db, resolved_auth)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            if resolved_auth is not None and isinstance(
                effective_access, AuthorizationService
            ):
                effective_access.validate_database()
            yield
        finally:
            if onboarding_service is None and resolved_onboarding is not None:
                resolved_onboarding.close()
            db.close()

    app = FastAPI(title="VIORA-AI", version="1.0.0", lifespan=lifespan)
    configure_errors(app)
    limits = sources.clamp_source_limits(
        max_bytes=config.source_max_bytes,
        max_pdf_pages=config.source_max_pdf_pages,
        max_text_chars=config.source_max_text_chars,
        min_text_chars=config.source_min_text_chars,
    )
    app.add_middleware(
        MultipartLimitMiddleware,
        max_multipart_bytes=limits.max_bytes + 256 * 1024,
    )
    app.add_middleware(Correlation)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Request-ID",
            "X-Viora-CSRF",
        ],
        expose_headers=["X-Request-ID"],
    )
    api = APIRouter(
        prefix="/api/v1",
        responses={
            code: {"model": ErrorResponse}
            for code in (401, 403, 404, 409, 422, 500, 503)
        },
    )

    api.include_router(health_router(db))
    api.include_router(
        auth_router(config, db, resolved_auth, onboarding_service=resolved_onboarding)
    )
    if isinstance(effective_access, AuthorizationService):
        api.include_router(
            membership_router(effective_access, onboarding_service=resolved_onboarding)
        )
        api.include_router(institution_router(effective_access))
        api.include_router(assessments_router(effective_access))
    api.include_router(
        sources.router(
            db, effective_access, settings=config, artifact_store=artifact_store
        )
    )
    api.include_router(
        knowledge.router(
            effective_access,
            db,
            settings=config,
            ai_gateway=ai_gateway,
            artifact_store=artifact_store,
        )
    )
    app.include_router(api)
    return app
