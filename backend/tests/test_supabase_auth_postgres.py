"""Disposable PostgreSQL workflows for Supabase authentication adapter (AUTH-2B)."""

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text, update
from test_h2_identity_security_postgres import SecurityEnv
from test_h2_identity_security_postgres import security_env as security_env  # noqa: PLC0414 -- explicit pytest fixture re-export

from viora.authorization.public import AuthorizationService
from viora.config import AuthSettings, Settings, SupabaseAuthSettings
from viora.contracts import ResourceRef
from viora.identity.auth import AuthFailure, AuthService, Passwords
from viora.identity.models import (
    AccountInvitation,
    AuthSession,
    MembershipRecord,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.public import build_auth_service
from viora.identity.router import build_auth_router
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    MembershipStatus,
)
from viora.identity.supabase import build_supabase_provider
from viora.institution.bootstrap import bootstrap_institution
from viora.main import create_app
from viora.security import AccessError

pytestmark = pytest.mark.postgres

SUPABASE_URL = "https://project-ref.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
ANON_KEY = SecretStr("sb-anon-test-key")
SIGNING_KEY = SecretStr("s" * 64)
LOCAL_PASSWORD = SecretStr("Local-Password-1234!")
SUPA_PASSWORD = SecretStr("Supabase-Password-1234!")


def _supabase_settings() -> AuthSettings:
    return AuthSettings(
        signing_key=SIGNING_KEY,
        provider="supabase",
        supabase=SupabaseAuthSettings(url=SUPABASE_URL, anon_key=ANON_KEY),
    )


def _ec_keypair(
    kid: str = "supa-k1",
) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return private_key, jwk


def _sign_supabase_jwt(
    key: ec.EllipticCurvePrivateKey, *, subject: str, kid: str = "supa-k1"
) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "sub": subject,
            "iss": ISSUER,
            "aud": "authenticated",
            "iat": now - 5,
            "exp": now + 300,
        },
        key,
        algorithm="ES256",
        headers={"kid": kid},
    )


def _seed_user(env: SecurityEnv) -> tuple[UUID, str]:
    user_id = uuid4()
    email = f"{user_id}@example.test"
    passwords = Passwords()
    with env.admin_db.sessions.begin() as db:
        db.add(
            User(
                user_id=user_id,
                display_name="Supabase mapped user",
                status=AccountStatus.active,
            )
        )
        db.flush()
        db.add(
            VerifiedIdentityAttribute(
                user_id=user_id,
                kind="email",
                normalized_value=email,
                verified_at=datetime.now(UTC),
            )
        )
        db.add(
            PasswordCredential(
                user_id=user_id, password_hash=passwords.hash(LOCAL_PASSWORD)
            )
        )
    return user_id, email


def _seed_mapping(env: SecurityEnv, user_id: UUID, subject: str) -> None:
    with env.admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO external_identities (provider, issuer, external_subject, user_id) "
                "VALUES ('supabase', :issuer, :subject, :user_id)"
            ),
            {"issuer": ISSUER, "subject": subject, "user_id": user_id},
        )


def _mock_supabase_service(env: SecurityEnv, handler: Any) -> AuthService:
    auth_settings = _supabase_settings()
    assert auth_settings.supabase is not None
    provider = build_supabase_provider(
        auth_settings.supabase,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return AuthService(env.app_db.sessions, auth_settings, provider=provider)


def test_build_auth_service_wires_supabase_without_local_fallback(
    security_env: SecurityEnv,
) -> None:
    user_id, email = _seed_user(security_env)
    auth_settings = _supabase_settings()
    settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@localhost/viora_test"),
        auth=auth_settings,
    )
    service = build_auth_service(security_env.app_db, settings)
    assert service.provider.__class__.__name__ == "ExternalAuthProvider"

    # Even with a valid local PasswordCredential, local fallback never occurs.
    _, jwk = _ec_keypair()
    _seed_mapping(security_env, user_id, "supa-sub-no-fallback")

    def reject_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(400, json={"error": "invalid_grant"})

    mocked = _mock_supabase_service(security_env, reject_handler)
    with pytest.raises(AuthFailure):
        mocked.login(IdentityAttributeKind.email, email, LOCAL_PASSWORD)

    with security_env.admin_db.sessions() as db:
        assert (
            len(
                db.scalars(
                    select(AuthSession).where(AuthSession.user_id == user_id)
                ).all()
            )
            == 0
        )


def test_supabase_login_preserves_viora_sessions_revocation_and_tenant_isolation(
    security_env: SecurityEnv,
) -> None:
    user_id, email = _seed_user(security_env)
    subject = f"supa-{uuid4()}"
    _seed_mapping(security_env, user_id, subject)

    other_owner, _ = _seed_user(security_env)
    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"Supa Tenant A {uuid4().hex[:8]}",
        owner_user_id=user_id,
    ).tenant_id
    tenant_b = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"Supa Tenant B {uuid4().hex[:8]}",
        owner_user_id=other_owner,
    ).tenant_id

    key, jwk = _ec_keypair()
    supa_jwt = _sign_supabase_jwt(key, subject=subject)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(200, json={"access_token": supa_jwt})

    service = _mock_supabase_service(security_env, ok_handler)
    pair = service.login(IdentityAttributeKind.email, email, SUPA_PASSWORD)
    bearer = pair.access_token.get_secret_value()
    assert bearer != supa_jwt

    access = AuthorizationService(security_env.app_db, service)
    with access.transaction(
        bearer,
        "institution.read",
        ResourceRef(kind="institution", tenant_id=tenant_a, resource_id=tenant_a),
    ) as ctx:
        assert ctx.context.actor_id == user_id
        assert ctx.context.tenant_id == tenant_a

    # Tenant isolation holds.
    with (
        pytest.raises(AccessError),
        access.transaction(
            bearer,
            "institution.read",
            ResourceRef(kind="institution", tenant_id=tenant_b, resource_id=tenant_b),
        ),
    ):
        pass

    # Immediate revocation via logout_all invalidates the VIORA session immediately.
    service.logout_all(bearer)
    assert service.verify(bearer) is None
    with (
        pytest.raises(AccessError),
        access.transaction(
            bearer,
            "institution.read",
            ResourceRef(kind="institution", tenant_id=tenant_a, resource_id=tenant_a),
        ),
    ):
        pass


def test_unknown_supabase_identity_fails_closed_without_linking(
    security_env: SecurityEnv,
) -> None:
    user_id, email = _seed_user(security_env)
    key, jwk = _ec_keypair()
    unmapped_jwt = _sign_supabase_jwt(key, subject=f"unmapped-{uuid4()}")

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(200, json={"access_token": unmapped_jwt})

    service = _mock_supabase_service(security_env, ok_handler)
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, SUPA_PASSWORD)

    with security_env.admin.begin() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM external_identities WHERE user_id=:id"),
                {"id": user_id},
            )
            == 0
        )


def test_provider_outage_returns_503_without_leaking_secrets(
    security_env: SecurityEnv,
) -> None:
    user_id, email = _seed_user(security_env)
    _seed_mapping(security_env, user_id, f"supa-{uuid4()}")

    def outage_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="supabase upstream outage")

    service = _mock_supabase_service(security_env, outage_handler)
    settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@localhost/viora_test"),
        auth=service.settings,
        cors_origins=("https://app.example.test",),
    )
    app = create_app(settings=settings, database=security_env.app_db)
    # Replace /api/v1/auth router service via direct router mount for mocked transport.
    app.router.routes = [
        route
        for route in app.router.routes
        if not getattr(route, "path", "").startswith("/api/v1/auth")
    ]
    app.include_router(
        build_auth_router(settings, security_env.app_db, service),
        prefix="/api/v1",
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login",
            headers={
                "Origin": "https://app.example.test",
                "X-Viora-CSRF": "1",
            },
            json={
                "kind": "email",
                "identifier": email,
                "password": SUPA_PASSWORD.get_secret_value(),
            },
        )
    assert response.status_code == 503
    payload = response.json()
    assert payload["code"] == "auth_unavailable"
    assert SUPA_PASSWORD.get_secret_value() not in response.text
    assert ANON_KEY.get_secret_value() not in response.text


def test_h2_consent_preserved_under_supabase_provider(
    security_env: SecurityEnv,
) -> None:
    user_id, email = _seed_user(security_env)
    subject = f"supa-{uuid4()}"
    _seed_mapping(security_env, user_id, subject)

    raw_token = "S" * 43
    token_hash = __import__("hashlib").sha256(raw_token.encode("utf-8")).hexdigest()

    inviter, _ = _seed_user(security_env)
    tenant_id = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"Supa H2 {uuid4().hex[:8]}",
        owner_user_id=inviter,
    ).tenant_id
    with security_env.admin_db.sessions.begin() as db:
        db.add(
            MembershipRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                status=MembershipStatus.invited,
                consent_required=True,
            )
        )
        db.flush()
        db.add(
            AccountInvitation(
                invitation_id=uuid4(),
                token_hash=token_hash,
                user_id=user_id,
                invited_tenant_id=tenant_id,
                invited_email=email,
                purpose="membership",
                created_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )

    key, jwk = _ec_keypair()
    supa_jwt = _sign_supabase_jwt(key, subject=subject)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(200, json={"access_token": supa_jwt})

    service = _mock_supabase_service(security_env, ok_handler)
    with pytest.raises(AuthFailure):
        service.accept_invite(raw_token, SUPA_PASSWORD)

    pair = service.login(IdentityAttributeKind.email, email, SUPA_PASSWORD)
    assert (
        service.accept_membership_invite(
            pair.access_token.get_secret_value(), raw_token
        )
        == user_id
    )

    # Disabling user immediately revokes access.
    with security_env.admin_db.sessions.begin() as db:
        db.execute(
            update(User)
            .where(User.user_id == user_id)
            .values(status=AccountStatus.disabled)
        )
    assert service.verify(pair.access_token.get_secret_value()) is None
