"""Disposable PostgreSQL and mocked-HTTP security tests for AUTH-3B.2 managed onboarding."""

import hashlib
import json
import logging
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.schema import CreateSchema, DropSchema
from test_h2_identity_security_postgres import SecurityEnv
from test_h2_identity_security_postgres import security_env as security_env  # noqa: PLC0414 -- explicit pytest fixture re-export
from viora.authorization.public import AuthorizationService
from viora.config import (
    AuthSettings,
    Settings,
    SupabaseAdminSettings,
    SupabaseAuthSettings,
)
from viora.contracts import ResourceRef
from viora.database_roles import (
    grant_application_privileges,
    grant_onboarding_verifier_privileges,
)
from viora.identity.auth import AuthFailure, AuthService
from viora.identity.models import (
    AccountInvitation,
    ExternalIdentityMapping,
    ManagedActivationSession,
    ManagedInvitationProvision,
    MembershipRecord,
    RoleGrant,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.onboarding import ManagedOnboardingService
from viora.identity.public import build_managed_onboarding_service
from viora.identity.router import DEV_REFRESH_COOKIE, PROD_REFRESH_COOKIE
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    InstitutionRole,
    MembershipStatus,
)
from viora.identity.supabase import (
    BoundedJwksCache,
    SupabaseJwtVerifier,
    build_supabase_provider,
)
from viora.identity.supabase_admin import SupabaseAdminClient
from viora.institution.bootstrap import bootstrap_institution
from viora.main import create_app
from viora.security import AccessError

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[2]
SUPABASE_URL = "https://project-ref.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
PUBLISHABLE_KEY = SecretStr("sb_publishable_test_key_material")
SECRET_KEY = SecretStr("sb_secret_privileged_admin_key_material")
SIGNING_KEY = SecretStr("m" * 64)
HEAD_PASSWORD = SecretStr("College-Head-Password-123!")
USER_PASSWORD = SecretStr("Activated-User-Password-123!")
TRUSTED_REDIRECT = "https://app.example.test/auth/activate"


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
            "iat": now - 2,
            "exp": now + 300,
        },
        key,
        algorithm="ES256",
        headers={"kid": kid},
    )


def _auth_settings() -> AuthSettings:
    return AuthSettings(
        signing_key=SIGNING_KEY,
        provider="supabase",
        login_rate_limit=100,
        supabase=SupabaseAuthSettings(url=SUPABASE_URL, anon_key=PUBLISHABLE_KEY),
        supabase_admin=SupabaseAdminSettings(
            url=SUPABASE_URL,
            secret_key=SECRET_KEY,
            redirect_urls=(TRUSTED_REDIRECT,),
        ),
    )


def _seed_mapped_user(
    env: SecurityEnv, *, subject: str | None = None
) -> tuple[UUID, str, str]:
    uid = uuid4()
    email = f"{uid}@example.test"
    sub = subject or str(uuid4())
    with env.admin_db.sessions.begin() as db:
        db.add(
            User(
                user_id=uid,
                display_name="Seeded Actor",
                status=AccountStatus.active,
            )
        )
        db.flush()
        db.add(
            VerifiedIdentityAttribute(
                user_id=uid,
                kind="email",
                normalized_value=email,
                verified_at=datetime.now(UTC),
            )
        )
        db.add(
            ExternalIdentityMapping(
                provider="supabase",
                issuer=ISSUER,
                external_subject=sub,
                user_id=uid,
            )
        )
    return uid, email, sub


def _compose_stack(
    env: SecurityEnv,
    handler: Any,
    *,
    with_verifier: bool = True,
) -> tuple[AuthService, ManagedOnboardingService, AuthorizationService, TestClient]:
    base_auth = _auth_settings()
    assert base_auth.supabase_admin is not None
    settings_auth = base_auth.model_copy(
        update={
            "cookie_secure": False,
            "supabase_admin": base_auth.supabase_admin.model_copy(
                update={"redirect_urls": (TRUSTED_REDIRECT, "http://localhost:5173/auth/activate")}
            ),
        }
    )
    assert settings_auth.supabase is not None
    assert settings_auth.supabase_admin is not None
    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = build_supabase_provider(settings_auth.supabase, http_client=client)
    auth_service = AuthService(env.app_db.sessions, settings_auth, provider=provider)
    jwt_verifier = SupabaseJwtVerifier(
        issuer=ISSUER,
        audience="authenticated",
        jwks_cache=BoundedJwksCache(
            f"{ISSUER}/.well-known/jwks.json", http_client=client
        ),
    )
    admin_client = SupabaseAdminClient.from_settings(
        settings_auth.supabase_admin,
        anon_key=PUBLISHABLE_KEY,
        http_client=client,
    )
    onboarding = ManagedOnboardingService(
        env.app_db.sessions,
        settings_auth,
        verifier_sessions=env.verifier_db.sessions if with_verifier else None,
        admin_client=admin_client,
        jwt_verifier=jwt_verifier,
    )
    app_settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@localhost/viora_test"),
        auth=settings_auth,
        cors_origins=("https://app.example.test",),
    )
    access = AuthorizationService(env.app_db, auth_service)
    app = create_app(
        settings=app_settings,
        database=env.app_db,
        access=access,
        auth_service=auth_service,
        onboarding_service=onboarding,
    )
    return auth_service, onboarding, access, TestClient(app)


def test_admin_and_publishable_key_separation_and_headers() -> None:
    with pytest.raises(ValidationError):
        SupabaseAdminSettings(url=SUPABASE_URL, secret_key=PUBLISHABLE_KEY)
    with pytest.raises(ValidationError):
        SupabaseAuthSettings(url=SUPABASE_URL, anon_key=SECRET_KEY)

    admin_cfg = SupabaseAdminSettings(
        url=SUPABASE_URL, secret_key=SECRET_KEY, redirect_urls=(TRUSTED_REDIRECT,)
    )
    assert SECRET_KEY.get_secret_value() not in repr(admin_cfg)

    seen_headers: dict[str, str] = {}
    seen_params: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        seen_params.update(dict(request.url.params))
        return httpx.Response(200, json={"id": str(uuid4()), "email": "a@example.test"})

    admin_client = SupabaseAdminClient.from_settings(
        admin_cfg,
        anon_key=PUBLISHABLE_KEY,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    admin_client.invite_user(email="a@example.test", redirect_to=TRUSTED_REDIRECT)
    assert seen_headers.get("apikey") == SECRET_KEY.get_secret_value()
    assert "authorization" not in seen_headers
    assert seen_params.get("redirect_to") == TRUSTED_REDIRECT


def test_restricted_runtime_role_cannot_abuse_finalization_or_revoked_rows(
    security_env: SecurityEnv,
) -> None:
    owner, _, _ = _seed_mapped_user(security_env)
    tenant = bootstrap_institution(
        security_env.admin_db.sessions, name="Priv Boundary", owner_user_id=owner
    ).tenant_id
    pending_uid = uuid4()
    inv_id = uuid4()
    ext_sub = str(uuid4())
    email = f"priv-{uuid4()}@example.test"

    with security_env.admin_db.sessions.begin() as db:
        db.add(
            User(
                user_id=pending_uid,
                display_name="Pending",
                status=AccountStatus.pending,
            )
        )
        db.flush()
        db.add(
            MembershipRecord(
                tenant_id=tenant,
                user_id=pending_uid,
                status=MembershipStatus.invited,
                consent_required=True,
            )
        )
        db.add(
            AccountInvitation(
                invitation_id=inv_id,
                invited_tenant_id=tenant,
                user_id=pending_uid,
                token_hash="h" * 64,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                created_at=datetime.now(UTC),
                purpose="activation",
                invited_email=email,
                intended_role="student",
                invited_by_user_id=owner,
                provider="supabase",
                issuer=ISSUER,
                external_user_id=ext_sub,
                status="awaiting_activation",
            )
        )
        db.flush()
        db.add(
            ManagedInvitationProvision(
                invitation_id=inv_id,
                tenant_id=tenant,
                user_id=pending_uid,
                email=email,
                provider="supabase",
                issuer=ISSUER,
                external_user_id=ext_sub,
                provisioned_at=datetime.now(UTC),
            )
        )

    # 1. Restricted runtime role (viora_app) CANNOT execute provisioning or finalization functions.
    with pytest.raises(DBAPIError) as err1, security_env.app_db.sessions.begin() as db:
        db.scalar(
            text(
                "SELECT finalize_managed_invitation_activation(:iid, 'supabase', :iss, :sub, :email)"
            ),
            {"iid": inv_id, "iss": ISSUER, "sub": ext_sub, "email": email},
        )
    assert getattr(err1.value.orig, "sqlstate", None) == "42501"
    with pytest.raises(DBAPIError) as err1b, security_env.app_db.sessions.begin() as db:
        db.execute(
            text(
                "SELECT record_managed_invitation_provisioning(:iid, 'supabase', :iss, :sub, :email)"
            ),
            {"iid": inv_id, "iss": ISSUER, "sub": ext_sub, "email": email},
        )
    assert getattr(err1b.value.orig, "sqlstate", None) == "42501"

    # 2. Restricted runtime role CANNOT read or write verifier tables (managed_activation_sessions / managed_invitation_provisions).
    with pytest.raises(DBAPIError) as err2, security_env.app_db.sessions.begin() as db:
        db.execute(text("SELECT count(*) FROM managed_activation_sessions"))
    assert getattr(err2.value.orig, "sqlstate", None) == "42501"
    with pytest.raises(DBAPIError) as err2b, security_env.app_db.sessions.begin() as db:
        db.execute(text("SELECT count(*) FROM managed_invitation_provisions"))
    assert getattr(err2b.value.orig, "sqlstate", None) == "42501"

    # 3. Restricted runtime role CANNOT mutate provider/issuer/invited_email OR external_user_id,
    #    cannot flip status='awaiting_activation', and cannot INSERT pre-bound activation invitations.
    with pytest.raises(DBAPIError) as err3, security_env.app_db.sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        db.execute(
            text(
                "UPDATE account_invitations SET provider='evil' WHERE invitation_id=:iid"
            ),
            {"iid": inv_id},
        )
    assert getattr(err3.value.orig, "sqlstate", None) == "42501"
    with pytest.raises(DBAPIError) as err3b, security_env.app_db.sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        db.execute(
            text(
                "UPDATE account_invitations SET external_user_id=:evil WHERE invitation_id=:iid"
            ),
            {"evil": str(uuid4()), "iid": inv_id},
        )
    assert getattr(err3b.value.orig, "sqlstate", None) == "42501"
    with pytest.raises(DBAPIError) as err3c, security_env.app_db.sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        db.execute(
            text(
                "UPDATE account_invitations SET status='awaiting_activation' WHERE invitation_id=:iid"
            ),
            {"iid": inv_id},
        )
    assert getattr(err3c.value.orig, "sqlstate", None) == "42501"

    forged_uid = uuid4()
    forged_inv_id = uuid4()
    forged_ext_sub = str(uuid4())
    forged_email = f"forged-{uuid4()}@example.test"
    with security_env.admin_db.sessions.begin() as db:
        db.add(User(user_id=forged_uid, display_name="Forged", status=AccountStatus.pending))
        db.flush()
        db.add(
            MembershipRecord(
                tenant_id=tenant,
                user_id=forged_uid,
                status=MembershipStatus.invited,
                consent_required=True,
            )
        )
    with pytest.raises(DBAPIError) as err3d, security_env.app_db.sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        db.execute(
            text(
                "INSERT INTO account_invitations "
                "(invitation_id, invited_tenant_id, user_id, token_hash, expires_at, created_at, "
                "purpose, invited_email, intended_role, invited_by_user_id, provider, issuer, external_user_id, status) "
                "VALUES (:iid, :t, :u, :th, :exp, :now, 'activation', :em, 'student', :owner, 'supabase', :iss, :sub, 'awaiting_activation')"
            ),
            {
                "iid": forged_inv_id,
                "t": tenant,
                "u": forged_uid,
                "th": "f" * 64,
                "exp": datetime.now(UTC) + timedelta(hours=1),
                "now": datetime.now(UTC),
                "em": forged_email,
                "owner": owner,
                "iss": ISSUER,
                "sub": forged_ext_sub,
            },
        )
    assert getattr(err3d.value.orig, "sqlstate", None) == "42501"

    # Even if account_invitations had an external_user_id without trusted managed_invitation_provisions,
    # verifier_db refuses finalization cleanly.
    with security_env.admin_db.sessions.begin() as db:
        db.add(
            AccountInvitation(
                invitation_id=forged_inv_id,
                invited_tenant_id=tenant,
                user_id=forged_uid,
                token_hash="f" * 64,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                created_at=datetime.now(UTC),
                purpose="activation",
                invited_email=forged_email,
                intended_role="student",
                invited_by_user_id=owner,
                provider="supabase",
                issuer=ISSUER,
                external_user_id=forged_ext_sub,
                status="awaiting_activation",
            )
        )
    with pytest.raises(DBAPIError), security_env.verifier_db.sessions.begin() as db:
        db.scalar(
            text(
                "SELECT finalize_managed_invitation_activation(:iid, 'supabase', :iss, :sub, :email)"
            ),
            {"iid": forged_inv_id, "iss": ISSUER, "sub": forged_ext_sub, "email": forged_email},
        )

    # 4. Restricted runtime role CANNOT un-revoke a revoked invitation.
    with security_env.admin_db.sessions.begin() as db:
        db.execute(
            update(AccountInvitation)
            .where(AccountInvitation.invitation_id == inv_id)
            .values(status="revoked", revoked_at=datetime.now(UTC))
        )
    with security_env.app_db.sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :t, true)"), {"t": str(tenant)}
        )
        res = db.execute(
            text(
                "UPDATE account_invitations SET status='awaiting_activation', revoked_at=NULL "
                "WHERE invitation_id=:iid"
            ),
            {"iid": inv_id},
        )
        assert res.rowcount == 0

    # 5. Even verifier_db fails closed when calling finalization on a revoked or membership-purpose row.
    with pytest.raises(DBAPIError), security_env.verifier_db.sessions.begin() as db:
        db.scalar(
            text(
                "SELECT finalize_managed_invitation_activation(:iid, 'supabase', :iss, :sub, :email)"
            ),
            {"iid": inv_id, "iss": ISSUER, "sub": ext_sub, "email": email},
        )


def test_managed_onboarding_authorization_and_role_escalation(
    security_env: SecurityEnv,
) -> None:
    owner_a, owner_a_email, owner_a_sub = _seed_mapped_user(security_env)
    admin_a, admin_a_email, admin_a_sub = _seed_mapped_user(security_env)
    student_a, student_a_email, student_a_sub = _seed_mapped_user(security_env)
    owner_b, _, _ = _seed_mapped_user(security_env)

    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions, name="Managed A", owner_user_id=owner_a
    ).tenant_id
    tenant_b = bootstrap_institution(
        security_env.admin_db.sessions, name="Managed B", owner_user_id=owner_b
    ).tenant_id

    with security_env.admin_db.sessions.begin() as db:
        db.add(
            MembershipRecord(
                tenant_id=tenant_a, user_id=admin_a, status=MembershipStatus.active
            )
        )
        db.add(
            MembershipRecord(
                tenant_id=tenant_a, user_id=student_a, status=MembershipStatus.active
            )
        )
        db.flush()
        db.add(
            RoleGrant(
                tenant_id=tenant_a,
                user_id=admin_a,
                role=InstitutionRole.institution_admin,
            )
        )
        db.add(
            RoleGrant(
                tenant_id=tenant_a, user_id=student_a, role=InstitutionRole.student
            )
        )

    key, jwk = _ec_keypair()
    ext_subjects = {
        owner_a_email: owner_a_sub,
        admin_a_email: admin_a_sub,
        student_a_email: student_a_sub,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            body = json.loads(request.content.decode())
            sub = ext_subjects.get(body.get("email", ""))
            return httpx.Response(
                200, json={"access_token": _sign_supabase_jwt(key, subject=sub)}
            )
        if request.url.path.endswith("/invite"):
            assert request.headers["apikey"] == SECRET_KEY.get_secret_value()
            assert "authorization" not in request.headers
            body = json.loads(request.content.decode())
            return httpx.Response(
                200, json={"id": str(uuid4()), "email": body["email"]}
            )
        return httpx.Response(404)

    auth_service, _, _, client = _compose_stack(security_env, handler)
    owner_bearer = auth_service.login(
        IdentityAttributeKind.email, owner_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()
    admin_bearer = auth_service.login(
        IdentityAttributeKind.email, admin_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()
    student_bearer = auth_service.login(
        IdentityAttributeKind.email, student_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()

    with client:
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {student_bearer}"},
                json={
                    "email": f"new-{uuid4()}@example.test",
                    "display_name": "Student",
                    "role": "student",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_b}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": f"new-{uuid4()}@example.test",
                    "display_name": "Cross",
                    "role": "student",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {admin_bearer}"},
                json={
                    "email": f"esc-{uuid4()}@example.test",
                    "display_name": "Esc",
                    "role": "institution_admin",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": f"own-{uuid4()}@example.test",
                    "display_name": "Own",
                    "role": "institution_owner",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": f"badredir-{uuid4()}@example.test",
                    "display_name": "Redir",
                    "role": "student",
                    "redirect_to": "https://evil.example.test/phish",
                },
            ).status_code
            == 422
        )

        invited_email = f"student-{uuid4()}@example.test"
        r = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={
                "email": invited_email,
                "display_name": "New Student",
                "role": "student",
                "redirect_to": TRUSTED_REDIRECT,
            },
        )
        assert r.status_code == 201
        assert r.json()["status"] == "awaiting_activation"
        assert SECRET_KEY.get_secret_value() not in r.text

        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": invited_email,
                    "display_name": "New Student",
                    "role": "student",
                },
            ).status_code
            == 409
        )

        # Local-only unmapped existing account returns 409 identity_reconciliation_required.
        local_uid = uuid4()
        local_email = f"local-{uuid4()}@example.test"
        with security_env.admin_db.sessions.begin() as db:
            db.add(
                User(
                    user_id=local_uid, display_name="Local", status=AccountStatus.active
                )
            )
            db.flush()
            db.add(
                VerifiedIdentityAttribute(
                    user_id=local_uid,
                    kind="email",
                    normalized_value=local_email,
                    verified_at=datetime.now(UTC),
                )
            )
        r_conflict = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={"email": local_email, "display_name": "Local", "role": "student"},
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["code"] == "identity_reconciliation_required"

        # Disabled actor rejected.
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(User)
                .where(User.user_id == admin_a)
                .values(status=AccountStatus.disabled)
            )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {admin_bearer}"},
                json={
                    "email": f"dis-{uuid4()}@example.test",
                    "display_name": "Dis",
                    "role": "student",
                },
            ).status_code
            == 401
        )


def test_full_activation_lifecycle_and_security_invariants(
    security_env: SecurityEnv,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    owner_a, owner_a_email, owner_a_sub = _seed_mapped_user(security_env)
    owner_b, _, _ = _seed_mapped_user(security_env)
    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions, name="Act A", owner_user_id=owner_a
    ).tenant_id
    tenant_b = bootstrap_institution(
        security_env.admin_db.sessions, name="Act B", owner_user_id=owner_b
    ).tenant_id

    key, jwk = _ec_keypair()
    invited_ext_uid = str(uuid4())
    invited_email = f"act-{uuid4()}@example.test"
    valid_token_hash = "otp-token-hash-valid-123"
    supa_access_jwt = _sign_supabase_jwt(key, subject=invited_ext_uid)
    password_updated = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal password_updated
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            body = json.loads(request.content.decode())
            if body.get("email") == owner_a_email:
                return httpx.Response(
                    200,
                    json={"access_token": _sign_supabase_jwt(key, subject=owner_a_sub)},
                )
            if body.get("email") == invited_email and password_updated:
                return httpx.Response(
                    200,
                    json={
                        "access_token": _sign_supabase_jwt(key, subject=invited_ext_uid)
                    },
                )
            return httpx.Response(400, json={"error": "invalid_grant"})
        if request.url.path.endswith("/invite"):
            return httpx.Response(
                200, json={"id": invited_ext_uid, "email": invited_email}
            )
        if request.url.path.endswith("/verify"):
            body = json.loads(request.content.decode())
            assert body["type"] == "invite"
            if body["token_hash"] == valid_token_hash:
                return httpx.Response(
                    200,
                    json={
                        "access_token": supa_access_jwt,
                        "user": {"id": invited_ext_uid, "email": invited_email},
                    },
                )
            if body["token_hash"] == "wrong-sub-token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": _sign_supabase_jwt(key, subject=str(uuid4())),
                        "user": {"id": str(uuid4()), "email": invited_email},
                    },
                )
            return httpx.Response(400, json={"error": "otp_expired"})
        if request.url.path.endswith("/user") and request.method == "PUT":
            password_updated = True
            return httpx.Response(200, json={"id": invited_ext_uid})
        return httpx.Response(404)

    auth_service, _, access, client = _compose_stack(security_env, handler)
    owner_bearer = auth_service.login(
        IdentityAttributeKind.email, owner_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()

    headers = {
        "Origin": "https://app.example.test",
        "X-Viora-CSRF": "1",
    }

    with client:
        r_inv = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={
                "email": invited_email,
                "display_name": "Invited Student",
                "role": "student",
            },
        )
        assert r_inv.status_code == 201
        invited_user_id = UUID(r_inv.json()["user_id"])

        with pytest.raises(AuthFailure):
            auth_service.login(
                IdentityAttributeKind.email, invited_email, USER_PASSWORD
            )

        r_get = client.get("/api/v1/auth/invitations/activate")
        assert r_get.status_code == 200
        assert r_get.headers["cache-control"] == "no-store"
        assert r_get.headers["referrer-policy"] == "no-referrer"

        assert (
            client.post(
                "/api/v1/auth/invitations/verify",
                headers=headers,
                json={"token_hash": "wrong-sub-token"},
            ).status_code
            == 401
        )

        r_ver = client.post(
            "/api/v1/auth/invitations/verify",
            headers=headers,
            json={"token_hash": valid_token_hash},
        )
        assert r_ver.status_code == 200
        activation_token = r_ver.json()["activation_token"]

        # Verify encrypted storage: plaintext Supabase JWT is NEVER stored in managed_activation_sessions.
        with security_env.admin_db.sessions() as db:
            rows = db.scalars(select(ManagedActivationSession)).all()
            assert any(
                r.invitation_id == UUID(r_inv.json()["invitation_id"]) for r in rows
            )
            for row in rows:
                assert supa_access_jwt not in (row.encrypted_token or "")

        # Wrong activation token audience (normal VIORA access token) rejected.
        assert (
            client.post(
                "/api/v1/auth/invitations/complete",
                headers=headers,
                json={
                    "activation_token": owner_bearer,
                    "new_password": USER_PASSWORD.get_secret_value(),
                },
            ).status_code
            == 401
        )

        # Weak password rejected without activating membership.
        assert (
            client.post(
                "/api/v1/auth/invitations/complete",
                headers=headers,
                json={"activation_token": activation_token, "new_password": "short"},
            ).status_code
            == 422
        )

        r_comp = client.post(
            "/api/v1/auth/invitations/complete",
            headers=headers,
            json={
                "activation_token": activation_token,
                "new_password": USER_PASSWORD.get_secret_value(),
            },
        )
        assert r_comp.status_code == 200
        assert UUID(r_comp.json()["user_id"]) == invited_user_id

        # Encrypted token wiped on completion.
        with security_env.admin_db.sessions() as db:
            row = db.scalar(
                select(ManagedActivationSession).where(
                    ManagedActivationSession.invitation_id
                    == UUID(r_inv.json()["invitation_id"])
                )
            )
            assert row is not None
            assert row.consumed_at is not None
            assert row.encrypted_token is None

        # Replay of activation_token rejected.
        assert (
            client.post(
                "/api/v1/auth/invitations/complete",
                headers=headers,
                json={
                    "activation_token": activation_token,
                    "new_password": USER_PASSWORD.get_secret_value(),
                },
            ).status_code
            == 401
        )

        pair = auth_service.login(
            IdentityAttributeKind.email, invited_email, USER_PASSWORD
        )
        bearer = pair.access_token.get_secret_value()
        with access.transaction(
            bearer,
            "student.performance.read",
            ResourceRef(kind="institution", tenant_id=tenant_a, resource_id=tenant_a),
        ) as ctx:
            assert ctx.context.actor_id == invited_user_id

        with (
            pytest.raises(AccessError),
            access.transaction(
                bearer,
                "student.performance.read",
                ResourceRef(
                    kind="institution", tenant_id=tenant_b, resource_id=tenant_b
                ),
            ),
        ):
            pass

        pair2 = auth_service.refresh(pair.refresh_token)
        auth_service.logout_all(pair2.access_token.get_secret_value())
        assert auth_service.verify(pair2.access_token.get_secret_value()) is None

    assert USER_PASSWORD.get_secret_value() not in caplog.text
    assert SECRET_KEY.get_secret_value() not in caplog.text
    assert valid_token_hash not in caplog.text
    assert supa_access_jwt not in caplog.text


def test_restart_recovery_after_password_setup_and_revocation_mid_activation(
    security_env: SecurityEnv,
) -> None:
    owner_a, owner_a_email, owner_a_sub = _seed_mapped_user(security_env)
    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions, name="Restart A", owner_user_id=owner_a
    ).tenant_id
    key, jwk = _ec_keypair()
    ext_1 = str(uuid4())
    ext_2 = str(uuid4())
    email_1 = f"res1-{uuid4()}@example.test"
    email_2 = f"res2-{uuid4()}@example.test"
    pw_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pw_calls
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200, json={"access_token": _sign_supabase_jwt(key, subject=owner_a_sub)}
            )
        if request.url.path.endswith("/invite"):
            body = json.loads(request.content.decode())
            uid = ext_1 if body["email"] == email_1 else ext_2
            return httpx.Response(200, json={"id": uid, "email": body["email"]})
        if request.url.path.endswith("/verify"):
            body = json.loads(request.content.decode())
            if body["token_hash"] == "tok-1":
                return httpx.Response(
                    200,
                    json={
                        "access_token": _sign_supabase_jwt(key, subject=ext_1),
                        "user": {"id": ext_1, "email": email_1},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": _sign_supabase_jwt(key, subject=ext_2),
                    "user": {"id": ext_2, "email": email_2},
                },
            )
        if request.url.path.endswith("/user") and request.method == "PUT":
            pw_calls += 1
            return httpx.Response(200, json={"id": ext_1})
        return httpx.Response(404)

    auth_service, onboarding1, _, client = _compose_stack(security_env, handler)
    owner_bearer = auth_service.login(
        IdentityAttributeKind.email, owner_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()
    headers = {"Origin": "https://app.example.test", "X-Viora-CSRF": "1"}

    with client:
        r1 = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={"email": email_1, "display_name": "Restart 1", "role": "student"},
        )
        inv1_id = UUID(r1.json()["invitation_id"])
        tok1 = client.post(
            "/api/v1/auth/invitations/verify",
            headers=headers,
            json={"token_hash": "tok-1"},
        ).json()["activation_token"]

        # Simulate: password set succeeded, then DB finalization failed/interrupted before completion.
        # Put invitation temporarily in 'provisioning' so finalization fails with 409,
        # then restore 'awaiting_activation' and retry on a brand new ManagedOnboardingService ("worker 2").
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(AccountInvitation)
                .where(AccountInvitation.invitation_id == inv1_id)
                .values(status="provisioning")
            )
        with pytest.raises(AccessError) as exc_mid:
            onboarding1.complete_activation(tok1, USER_PASSWORD)
        assert exc_mid.value.status == 409
        assert pw_calls == 1

        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(AccountInvitation)
                .where(AccountInvitation.invitation_id == inv1_id)
                .values(status="awaiting_activation")
            )

        # Simulate backend restart / second worker instance (fresh ManagedOnboardingService).
        _, onboarding2, _, _ = _compose_stack(security_env, handler)
        activated_uid = onboarding2.complete_activation(tok1, USER_PASSWORD)
        assert activated_uid is not None
        # Password setup was NOT called a second time!
        assert pw_calls == 1

        # Revocation mid-activation (after verify, before complete) rejects completion.
        r2 = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={"email": email_2, "display_name": "Rev Mid", "role": "student"},
        )
        inv2_id = r2.json()["invitation_id"]
        tok2 = client.post(
            "/api/v1/auth/invitations/verify",
            headers=headers,
            json={"token_hash": "tok-2"},
        ).json()["activation_token"]
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed/{inv2_id}/revoke",
                headers={"Authorization": f"Bearer {owner_bearer}"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/auth/invitations/complete",
                headers=headers,
                json={
                    "activation_token": tok2,
                    "new_password": USER_PASSWORD.get_secret_value(),
                },
            ).status_code
            == 401
        )
        assert pw_calls == 1

    # Crash window + same_password recovery + expired activation session cleanup regression.
    email_3 = f"res3-{uuid4()}@example.test"
    ext_3 = str(uuid4())
    pw3_calls = 0

    def handler_crash(request: httpx.Request) -> httpx.Response:
        nonlocal pw3_calls
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200, json={"access_token": _sign_supabase_jwt(key, subject=owner_a_sub)}
            )
        if request.url.path.endswith("/invite"):
            return httpx.Response(200, json={"id": ext_3, "email": email_3})
        if request.url.path.endswith("/verify"):
            return httpx.Response(
                200,
                json={
                    "access_token": _sign_supabase_jwt(key, subject=ext_3),
                    "user": {"id": ext_3, "email": email_3},
                },
            )
        if request.url.path.endswith("/user") and request.method == "PUT":
            pw3_calls += 1
            if pw3_calls <= 2:
                return httpx.Response(
                    422,
                    json={
                        "error_code": "same_password",
                        "msg": "New password should be different from the old password.",
                    },
                )
            return httpx.Response(200, json={"id": ext_3})
        if request.url.path.endswith(f"/admin/v1/users/{ext_3}") or request.url.path.endswith(
            f"/auth/v1/admin/users/{ext_3}"
        ):
            return httpx.Response(200, json={"id": ext_3, "email": email_3})
        return httpx.Response(404)

    _, onboarding_crash, _, client_crash = _compose_stack(security_env, handler_crash)
    with client_crash:
        r3 = client_crash.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={"email": email_3, "display_name": "Crash Win", "role": "student"},
        )
        assert r3.status_code == 201
        tok3 = client_crash.post(
            "/api/v1/auth/invitations/verify",
            headers=headers,
            json={"token_hash": "tok-3"},
        ).json()["activation_token"]

        # Without a prior password_attempted_at marker, same_password is NOT treated as crash recovery.
        assert (
            client_crash.post(
                "/api/v1/auth/invitations/complete",
                headers=headers,
                json={
                    "activation_token": tok3,
                    "new_password": USER_PASSWORD.get_secret_value(),
                },
            ).status_code
            == 422
        )

        # Simulate: server had previously persisted password_attempted_at (PUT /user started/succeeded before DB commit crashed),
        # and retry receives 422 same_password from Supabase -> confirms user via admin GET and completes activation cleanly.
        jti_digest = hashlib.sha256(
            jwt.decode(tok3, options={"verify_signature": False})["jti"].encode("utf-8")
        ).hexdigest()
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(ManagedActivationSession)
                .where(ManagedActivationSession.jti_hash == jti_digest)
                .values(password_attempted_at=datetime.now(UTC) - timedelta(seconds=5))
            )
            # Also seed an already-expired session row to verify bounded retention cleanup.
            db.add(
                ManagedActivationSession(
                    jti_hash="expired-" + uuid4().hex,
                    invitation_id=UUID(r3.json()["invitation_id"]),
                    external_subject=ext_3,
                    email=email_3,
                    provider="supabase",
                    issuer=ISSUER,
                    encrypted_token=None,
                    password_attempted_at=None,
                    password_set=False,
                    created_at=datetime.now(UTC) - timedelta(hours=2),
                    expires_at=datetime.now(UTC) - timedelta(hours=1),
                )
            )
        r3_done = client_crash.post(
            "/api/v1/auth/invitations/complete",
            headers=headers,
            json={
                "activation_token": tok3,
                "new_password": USER_PASSWORD.get_secret_value(),
            },
        )
        assert r3_done.status_code == 200
        with security_env.admin_db.sessions() as db:
            remaining_expired = db.scalar(
                text(
                    "SELECT count(*) FROM managed_activation_sessions WHERE expires_at <= now()"
                )
            )
            assert remaining_expired == 0
        assert onboarding_crash.cleanup_expired_activation_sessions() == 0


def test_distributed_failures_stale_provisioning_and_reconciliation(
    security_env: SecurityEnv,
) -> None:
    owner_a, owner_a_email, owner_a_sub = _seed_mapped_user(security_env)
    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions, name="Fail A", owner_user_id=owner_a
    ).tenant_id
    key, jwk = _ec_keypair()
    mode = "ok"
    reconcile_ext_uid = str(uuid4())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200, json={"access_token": _sign_supabase_jwt(key, subject=owner_a_sub)}
            )
        if request.url.path.endswith("/invite"):
            if mode == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if mode == "connect_timeout":
                raise httpx.ConnectTimeout("connect timed out", request=request)
            if mode == "drop":
                raise httpx.RemoteProtocolError("connection dropped", request=request)
            if mode == "http500":
                return httpx.Response(500, json={"error": "server_error"})
            if mode == "malformed":
                return httpx.Response(200, content=b"{not-json")
            if mode == "missing_uuid":
                return httpx.Response(200, json={"email": "x@example.test"})
            if mode == "rate_limit":
                return httpx.Response(429, json={"error": "rate_limit"})
            if mode == "cred_error":
                return httpx.Response(401, json={"error": "invalid_key"})
            if mode == "conflict":
                return httpx.Response(422, json={"error": "email_exists"})
            return httpx.Response(
                200, json={"id": reconcile_ext_uid, "email": "rec@example.test"}
            )
        if "/admin/users/" in request.url.path:
            return httpx.Response(
                200, json={"id": reconcile_ext_uid, "email": "rec@example.test"}
            )
        return httpx.Response(404)

    auth_service, _, _, client = _compose_stack(security_env, handler)
    owner_bearer = auth_service.login(
        IdentityAttributeKind.email, owner_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()

    with client:
        for test_mode, expected_status, expected_code in [
            ("timeout", "provisioning_indeterminate", "provider_timeout"),
            ("connect_timeout", "provisioning_indeterminate", "provider_timeout"),
            ("drop", "provisioning_indeterminate", "provider_ambiguous_error"),
            ("http500", "provisioning_indeterminate", "provider_ambiguous_error"),
            ("malformed", "provisioning_indeterminate", "provider_ambiguous_error"),
            ("missing_uuid", "provisioning_indeterminate", "provider_ambiguous_error"),
            ("rate_limit", "failed", "provider_rate_limited"),
            ("cred_error", "failed", "provider_credential_error"),
            ("conflict", "failed", "provider_account_conflict"),
        ]:
            mode = test_mode
            r = client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": f"{test_mode}-{uuid4()}@example.test",
                    "display_name": test_mode,
                    "role": "student",
                },
            )
            assert r.status_code == 201
            assert r.json()["status"] == expected_status
            assert r.json()["failure_code"] == expected_code

        # Stale provisioning recovery: recent provisioning rejects reconcile (409),
        # stale provisioning (> cutoff) preserves provisioning_indeterminate (never auto-transitions to failed),
        # and repeated reconcile with external_user_id=None rejects with 409 reconciliation_required.
        mode = "timeout"
        r_stale = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={
                "email": f"stale-{uuid4()}@example.test",
                "display_name": "Stale",
                "role": "student",
            },
        )
        stale_id = UUID(r_stale.json()["invitation_id"])
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(AccountInvitation)
                .where(AccountInvitation.invitation_id == stale_id)
                .values(status="provisioning", last_attempt_at=datetime.now(UTC))
            )
        assert (
            client.post(
                f"/api/v1/tenants/{tenant_a}/invitations/managed/{stale_id}/reconcile",
                headers={"Authorization": f"Bearer {owner_bearer}"},
            ).status_code
            == 409
        )
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(AccountInvitation)
                .where(AccountInvitation.invitation_id == stale_id)
                .values(last_attempt_at=datetime.now(UTC) - timedelta(minutes=5))
            )
        r_rec_stale = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed/{stale_id}/reconcile",
            headers={"Authorization": f"Bearer {owner_bearer}"},
        )
        assert r_rec_stale.status_code == 200
        assert r_rec_stale.json()["status"] == "provisioning_indeterminate"
        assert r_rec_stale.json()["failure_code"] == "stale_provisioning_interrupted"
        r_rec_stale_retry = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed/{stale_id}/reconcile",
            headers={"Authorization": f"Bearer {owner_bearer}"},
        )
        assert r_rec_stale_retry.status_code == 409
        assert r_rec_stale_retry.json()["code"] == "reconciliation_required"

        # Reconcile indeterminate with pre-recorded external_user_id verifies exact email match.
        r_indet = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={
                "email": "rec@example.test",
                "display_name": "Rec",
                "role": "student",
            },
        )
        inv_id = UUID(r_indet.json()["invitation_id"])
        with security_env.admin_db.sessions.begin() as db:
            db.execute(
                update(AccountInvitation)
                .where(AccountInvitation.invitation_id == inv_id)
                .values(external_user_id=reconcile_ext_uid)
            )
        r_rec = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed/{inv_id}/reconcile",
            headers={"Authorization": f"Bearer {owner_bearer}"},
        )
        assert r_rec.status_code == 200
        assert r_rec.json()["status"] == "awaiting_activation"


def test_concurrent_activation_and_missing_verifier_fail_closed(
    security_env: SecurityEnv,
) -> None:
    owner_a, owner_a_email, owner_a_sub = _seed_mapped_user(security_env)
    tenant_a = bootstrap_institution(
        security_env.admin_db.sessions, name="Conc A", owner_user_id=owner_a
    ).tenant_id
    key, jwk = _ec_keypair()
    ext_uid = str(uuid4())
    email = f"conc-{uuid4()}@example.test"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200, json={"access_token": _sign_supabase_jwt(key, subject=owner_a_sub)}
            )
        if request.url.path.endswith("/invite"):
            return httpx.Response(200, json={"id": ext_uid, "email": email})
        if request.url.path.endswith("/verify"):
            return httpx.Response(
                200,
                json={
                    "access_token": _sign_supabase_jwt(key, subject=ext_uid),
                    "user": {"id": ext_uid, "email": email},
                },
            )
        if request.url.path.endswith("/user") and request.method == "PUT":
            return httpx.Response(200, json={"id": ext_uid})
        return httpx.Response(404)

    # Missing verifier_sessions fails closed (503) on activation verify.
    _, no_verifier_onboarding, _, no_verifier_client = _compose_stack(
        security_env, handler, with_verifier=False
    )
    with no_verifier_client:
        assert (
            no_verifier_client.post(
                "/api/v1/auth/invitations/verify",
                headers={"Origin": "https://app.example.test", "X-Viora-CSRF": "1"},
                json={"token_hash": "conc-tok"},
            ).status_code
            == 503
        )
    assert no_verifier_onboarding.verifier_sessions is None

    auth_service, onboarding, _, client = _compose_stack(security_env, handler)
    owner_bearer = auth_service.login(
        IdentityAttributeKind.email, owner_a_email, HEAD_PASSWORD
    ).access_token.get_secret_value()
    headers = {"Origin": "https://app.example.test", "X-Viora-CSRF": "1"}

    with client:
        r_inv = client.post(
            f"/api/v1/tenants/{tenant_a}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_bearer}"},
            json={"email": email, "display_name": "Conc", "role": "student"},
        )
        assert r_inv.status_code == 201
        r_ver = client.post(
            "/api/v1/auth/invitations/verify",
            headers=headers,
            json={"token_hash": "conc-tok"},
        )
        tok = r_ver.json()["activation_token"]

    barrier = Barrier(2)

    def attempt() -> str:
        barrier.wait()
        try:
            onboarding.complete_activation(tok, USER_PASSWORD)
            return "ok"
        except AccessError as exc:
            return f"err:{exc.status}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(lambda _: attempt(), range(2)))
    assert outcomes == ["err:401", "ok"]


def test_legacy_0025_0026_migration_compatibility_and_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Disposable VIORA_TEST_DATABASE_URL is required")
    base = make_url(raw)
    schema = f"mig27_{uuid4().hex[:10]}"
    role = f"mig27_app_{uuid4().hex[:8]}"
    verifier_role = f"mig27_ver_{uuid4().hex[:8]}"
    pw = secrets.token_urlsafe(32)
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    admin_url = scoped.render_as_string(hide_password=False)
    app_url = scoped.set(username=role, password=pw).render_as_string(
        hide_password=False
    )
    root = create_engine(base)
    with root.begin() as conn:
        conn.execute(CreateSchema(schema))
        conn.connection.driver_connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(role), sql.Literal(pw))
        )
        conn.connection.driver_connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(verifier_role), sql.Literal(pw))
        )

    admin = create_engine(admin_url)
    config = Config(str(ROOT / "alembic.ini"))
    monkeypatch.setenv("MIGRATION_DATABASE_URL", admin_url)
    try:
        command.upgrade(config, "0026_external_identities")
        with admin.begin() as conn:
            grant_application_privileges(conn, role, schema)

        t1, t2 = uuid4(), uuid4()
        u_acc, u_exp, u_multi = uuid4(), uuid4(), uuid4()
        inv_acc, inv_exp, inv_dup_old, inv_dup_new, inv_h2 = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        now = datetime.now(UTC)
        with admin.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (user_id, display_name, status) VALUES "
                    "(:ua, 'Accepted', 'active'), (:ue, 'Expired', 'pending'), (:um, 'Multi', 'active')"
                ),
                {"ua": u_acc, "ue": u_exp, "um": u_multi},
            )
            conn.execute(
                text(
                    "INSERT INTO verified_identity_attributes (user_id, kind, normalized_value, verified_at) VALUES "
                    "(:ua, 'email', 'acc@example.test', :now), (:um, 'email', 'multi@example.test', :now)"
                ),
                {"ua": u_acc, "um": u_multi, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO external_identities (provider, issuer, external_subject, user_id) VALUES "
                    "('supabase', :iss, 'ext-multi', :um)"
                ),
                {"iss": ISSUER, "um": u_multi},
            )
            conn.execute(
                text(
                    "INSERT INTO institutions (tenant_id, name, active) VALUES "
                    "(:t1, 'Inst 1', true), (:t2, 'Inst 2', true)"
                ),
                {"t1": t1, "t2": t2},
            )
            conn.execute(
                text(
                    "INSERT INTO memberships (tenant_id, user_id, status, consent_required) VALUES "
                    "(:t1, :ua, 'active', false), (:t1, :um, 'active', false), (:t2, :um, 'invited', true)"
                ),
                {"t1": t1, "t2": t2, "ua": u_acc, "um": u_multi},
            )
            # Pre-0027 rows: accepted, expired, duplicate active rows for same tenant+email, and legacy H2 membership invite.
            conn.execute(
                text(
                    "INSERT INTO account_invitations (invitation_id, invited_tenant_id, user_id, token_hash, expires_at, accepted_at, created_at, purpose, invited_email) VALUES "
                    "(:ia, :t1, :ua, 'tok-acc', :exp_fut, :now, :old, 'activation', 'acc@example.test'), "
                    "(:ie, :t1, :ue, 'tok-exp', :exp_past, NULL, :old, 'activation', 'exp@example.test'), "
                    "(:ido, :t1, :ue, 'tok-dup1', :exp_fut, NULL, :old, 'activation', 'dup@example.test'), "
                    "(:idn, :t1, :ue, 'tok-dup2', :exp_fut, NULL, :now, 'activation', 'dup@example.test'), "
                    "(:ih2, :t2, :um, 'tok-h2', :exp_fut, NULL, :now, 'membership', 'multi@example.test')"
                ),
                {
                    "ia": inv_acc,
                    "ie": inv_exp,
                    "ido": inv_dup_old,
                    "idn": inv_dup_new,
                    "ih2": inv_h2,
                    "t1": t1,
                    "t2": t2,
                    "ua": u_acc,
                    "ue": u_exp,
                    "um": u_multi,
                    "now": now,
                    "old": now - timedelta(days=2),
                    "exp_fut": now + timedelta(days=2),
                    "exp_past": now - timedelta(days=1),
                },
            )

        command.upgrade(config, "head")
        command.check(config)

        with admin.begin() as conn:
            grant_onboarding_verifier_privileges(conn, verifier_role, schema)
            statuses = dict(
                conn.execute(
                    text("SELECT invitation_id, status FROM account_invitations")
                ).all()
            )
            assert statuses[inv_acc] == "accepted"
            assert statuses[inv_exp] == "expired"
            assert statuses[inv_dup_old] == "expired"
            assert statuses[inv_dup_new] == "pending"
            assert statuses[inv_h2] == "pending"
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM memberships WHERE user_id = :u"),
                    {"u": u_multi},
                )
                == 2
            )

        # Downgrade to 0026 and re-upgrade to head cleanly.
        command.downgrade(config, "0026_external_identities")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        admin.dispose()
        app_engine = create_engine(app_url)
        app_engine.dispose()
        with root.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
            conn.connection.driver_connection.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
            )
            conn.connection.driver_connection.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(verifier_role))
            )
        root.dispose()


@pytest.mark.skipif(
    os.environ.get("VIORA_HOSTED_ONBOARDING_OPT_IN") != "1",
    reason="Opt-in hosted Supabase onboarding test disabled by default",
)
def test_hosted_supabase_managed_onboarding_opt_in(
    security_env: SecurityEnv,
) -> None:
    """Opt-in hosted Supabase end-to-end onboarding verification harness.

    Requires process-local AUTH_PROVIDER=supabase, publishable/secret keys, owner credentials
    (VIORA_HOSTED_OWNER_EMAIL / _UID / _PASSWORD or AUTH3A_TEST_*), VIORA_HOSTED_TEST_EMAIL,
    and optionally VIORA_HOSTED_INVITE_TOKEN_HASH + VIORA_HOSTED_STUDENT_PASSWORD to drive the
    post-email activation, student login, tenant isolation, refresh rotation, and logout stages.
    Never leaves persistent provider mutations when VIORA_HOSTED_CLEANUP=1.
    """
    target_email = os.environ.get("VIORA_HOSTED_TEST_EMAIL", "").strip().lower()
    owner_email = (
        os.environ.get("VIORA_HOSTED_OWNER_EMAIL")
        or os.environ.get("AUTH3A_TEST_EMAIL")
        or ""
    ).strip().lower()
    owner_uid = (
        os.environ.get("VIORA_HOSTED_OWNER_UID")
        or os.environ.get("AUTH3A_TEST_UID")
        or ""
    ).strip()
    owner_password = (
        os.environ.get("VIORA_HOSTED_OWNER_PASSWORD")
        or os.environ.get("AUTH3A_TEST_PASSWORD")
        or ""
    )
    if not target_email or not owner_email or not owner_uid or not owner_password:
        pytest.fail(
            "VIORA_HOSTED_TEST_EMAIL and owner credentials (VIORA_HOSTED_OWNER_* or AUTH3A_TEST_*) "
            "are required when VIORA_HOSTED_ONBOARDING_OPT_IN=1"
        )
    if target_email == owner_email:
        pytest.fail("VIORA_HOSTED_TEST_EMAIL must be distinct from the owner test identity")

    settings = Settings.load()
    assert settings.auth is not None
    assert settings.auth.provider == "supabase"
    assert settings.auth.supabase is not None
    assert settings.auth.supabase_admin is not None

    from viora.identity.public import build_auth_service

    auth_service = build_auth_service(security_env.app_db, settings)
    assert auth_service is not None
    onboarding = build_managed_onboarding_service(
        security_env.app_db, settings, verifier_db=security_env.verifier_db
    )
    assert onboarding is not None
    access = AuthorizationService(security_env.app_db, auth_service)
    app = create_app(
        settings=settings,
        database=security_env.app_db,
        access=access,
        auth_service=auth_service,
        onboarding_service=onboarding,
    )

    owner_id, _, _ = _seed_mapped_user(security_env, subject=owner_uid)
    primary_tenant = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"Hosted E2E Primary {uuid4().hex[:6]}",
        owner_user_id=owner_id,
    ).tenant_id
    isolated_tenant = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"Hosted E2E Isolated {uuid4().hex[:6]}",
        owner_user_id=uuid4(),
    ).tenant_id

    supabase_url = settings.auth.supabase.url.rstrip("/")
    assert settings.auth.supabase.anon_key.get_secret_value().startswith("sb_publishable_")
    secret_key = settings.auth.supabase_admin.secret_key.get_secret_value()
    origin = settings.cors_origins[0] if settings.cors_origins else "http://localhost:5173"
    csrf_headers = {"Origin": origin, "X-Viora-CSRF": "1"}
    created_external_uid: str | None = None

    try:
        with TestClient(app) as client:
            r_owner_login = client.post(
                "/api/v1/auth/login",
                headers=csrf_headers,
                json={
                    "kind": "email",
                    "identifier": owner_email,
                    "password": owner_password,
                },
            )
            assert r_owner_login.status_code == 200
            owner_bearer = r_owner_login.json()["access_token"]

            r_inv = client.post(
                f"/api/v1/tenants/{primary_tenant}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_bearer}"},
                json={
                    "email": target_email,
                    "display_name": "Hosted E2E Student",
                    "role": "student",
                    "redirect_to": f"{origin}/auth/activate",
                },
            )
            assert r_inv.status_code == 201
            inv_body = r_inv.json()
            assert inv_body["status"] == "awaiting_activation"
            created_external_uid = inv_body["external_user_id"]
            assert created_external_uid is not None

            invite_token_hash = os.environ.get("VIORA_HOSTED_INVITE_TOKEN_HASH", "").strip()
            student_pw = os.environ.get(
                "VIORA_HOSTED_STUDENT_PASSWORD", "VioraHostedTest!2026"
            )
            if not invite_token_hash:
                pytest.skip(
                    "Hosted invite provisioned and email dispatched; set VIORA_HOSTED_INVITE_TOKEN_HASH to drive automated activation completion in pytest."
                )

            assert (
                client.get("/api/v1/auth/invitations/activate").status_code == 200
            )
            r_ver = client.post(
                "/api/v1/auth/invitations/verify",
                headers=csrf_headers,
                json={"token_hash": invite_token_hash},
            )
            assert r_ver.status_code == 200
            act_token = r_ver.json()["activation_token"]

            r_comp = client.post(
                "/api/v1/auth/invitations/complete",
                headers=csrf_headers,
                json={"activation_token": act_token, "new_password": student_pw},
            )
            assert r_comp.status_code == 200

            r_stu_login = client.post(
                "/api/v1/auth/login",
                headers=csrf_headers,
                json={
                    "kind": "email",
                    "identifier": target_email,
                    "password": student_pw,
                },
            )
            assert r_stu_login.status_code == 200
            stu_access = r_stu_login.json()["access_token"]
            cookie_name = DEV_REFRESH_COOKIE
            old_refresh = client.cookies.get(DEV_REFRESH_COOKIE)
            if not old_refresh:
                cookie_name = PROD_REFRESH_COOKIE
                old_refresh = client.cookies.get(PROD_REFRESH_COOKIE)
            assert old_refresh

            assert (
                client.get(
                    f"/api/v1/tenants/{primary_tenant}/my-classrooms",
                    headers={"Authorization": f"Bearer {stu_access}"},
                ).status_code
                == 200
            )
            assert (
                client.get(
                    f"/api/v1/tenants/{isolated_tenant}/my-classrooms",
                    headers={"Authorization": f"Bearer {stu_access}"},
                ).status_code
                == 403
            )

            r_rot = client.post("/api/v1/auth/refresh", headers=csrf_headers)
            assert r_rot.status_code == 200
            rotated_access = r_rot.json()["access_token"]
            with TestClient(app) as replay_client:
                replay_client.cookies.set(cookie_name, old_refresh)
                assert (
                    replay_client.post("/api/v1/auth/refresh", headers=csrf_headers).status_code
                    == 401
                )

            assert (
                client.post(
                    "/api/v1/auth/logout",
                    headers={**csrf_headers, "Authorization": f"Bearer {rotated_access}"},
                ).status_code
                in {204, 401}
            )
            assert (
                client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {rotated_access}"},
                ).status_code
                == 401
            )
    finally:
        if (
            created_external_uid
            and created_external_uid != owner_uid
            and os.environ.get("VIORA_HOSTED_CLEANUP") == "1"
        ):
            httpx.delete(
                f"{supabase_url}/auth/v1/admin/users/{created_external_uid}",
                headers={"apikey": secret_key, "Accept": "application/json"},
                timeout=15.0,
            )


def test_hosted_e2e_script_contract_and_sanitized_422_diagnostics(
    security_env: SecurityEnv,
) -> None:
    """Exercise scripts/hosted_onboarding_e2e.py end-to-end against create_app + mocked Supabase."""
    import importlib.util

    e2e_path = Path(__file__).resolve().parents[2] / "scripts" / "hosted_onboarding_e2e.py"
    spec = importlib.util.spec_from_file_location("hosted_onboarding_e2e", e2e_path)
    assert spec is not None and spec.loader is not None
    e2e_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(e2e_mod)

    owner_id, owner_email, owner_sub = _seed_mapped_user(security_env)
    other_id, _, _ = _seed_mapped_user(security_env)
    primary_tenant = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"E2E Primary {uuid4().hex[:6]}",
        owner_user_id=owner_id,
    ).tenant_id
    isolated_tenant = bootstrap_institution(
        security_env.admin_db.sessions,
        name=f"E2E Isolated {uuid4().hex[:6]}",
        owner_user_id=other_id,
    ).tenant_id

    key, jwk = _ec_keypair()
    student_sub = str(uuid4())
    student_email = f"e2e-stu-{uuid4()}@example.test"
    student_pw = USER_PASSWORD.get_secret_value()
    activated_pw: str | None = None

    invite_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal activated_pw, invite_calls
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/token"):
            body = json.loads(request.content.decode())
            if body.get("email") == owner_email and body.get("password") == HEAD_PASSWORD.get_secret_value():
                return httpx.Response(200, json={"access_token": _sign_supabase_jwt(key, subject=owner_sub)})
            if body.get("email") == student_email and activated_pw is not None and body.get("password") == activated_pw:
                return httpx.Response(200, json={"access_token": _sign_supabase_jwt(key, subject=student_sub)})
            return httpx.Response(400, json={"error": "invalid_grant"})
        if request.url.path.endswith("/invite"):
            invite_calls += 1
            return httpx.Response(200, json={"id": student_sub, "email": student_email})
        if request.url.path.endswith("/verify"):
            return httpx.Response(
                200,
                json={
                    "access_token": _sign_supabase_jwt(key, subject=student_sub),
                    "user": {"id": student_sub, "email": student_email},
                },
            )
        if request.url.path.endswith("/user") and request.method == "PUT":
            activated_pw = json.loads(request.content.decode())["password"]
            return httpx.Response(200, json={"id": student_sub})
        return httpx.Response(404)

    base_auth = _auth_settings()
    assert base_auth.supabase_admin is not None
    settings_auth = base_auth.model_copy(
        update={
            "cookie_secure": False,
            "supabase_admin": base_auth.supabase_admin.model_copy(
                update={"redirect_urls": (TRUSTED_REDIRECT, "http://localhost:5173/auth/activate")}
            ),
        }
    )
    assert settings_auth.supabase is not None and settings_auth.supabase_admin is not None
    http_mock = httpx.Client(transport=httpx.MockTransport(handler))
    provider = build_supabase_provider(settings_auth.supabase, http_client=http_mock)
    auth_service = AuthService(security_env.app_db.sessions, settings_auth, provider=provider)
    jwt_verifier = SupabaseJwtVerifier(
        issuer=ISSUER,
        audience="authenticated",
        jwks_cache=BoundedJwksCache(f"{ISSUER}/.well-known/jwks.json", http_client=http_mock),
    )
    admin_client = SupabaseAdminClient.from_settings(
        settings_auth.supabase_admin, anon_key=PUBLISHABLE_KEY, http_client=http_mock
    )
    onboarding = ManagedOnboardingService(
        security_env.app_db.sessions,
        settings_auth,
        verifier_sessions=security_env.verifier_db.sessions,
        admin_client=admin_client,
        jwt_verifier=jwt_verifier,
    )
    app_settings = Settings(
        database_url=SecretStr("postgresql+psycopg://u:p@localhost/viora_test"),
        auth=settings_auth,
        cors_origins=("http://localhost:5173",),
    )
    access = AuthorizationService(security_env.app_db, auth_service)
    app = create_app(
        settings=app_settings,
        database=security_env.app_db,
        access=access,
        auth_service=auth_service,
        onboarding_service=onboarding,
    )

    origin = "http://localhost:5173"
    csrf_headers = {"Origin": origin, "X-Viora-CSRF": "1"}

    # 1. Sanitized HTTP 422 diagnostics identify field & validation type without echoing secrets.
    secret_pw_sentinel = "SUPER-SECRET-PW-987654321"
    secret_tok_sentinel = "SUPER-SECRET-TOKEN-HASH-999"
    with TestClient(app) as diag_client:
        r_bad_login = diag_client.post(
            "/api/v1/auth/login",
            headers=csrf_headers,
            json={"identifier_kind": "email", "identifier": owner_email, "password": secret_pw_sentinel},
        )
        assert r_bad_login.status_code == 422
        assert r_bad_login.json()["code"] == "invalid_request"
        assert "identifier_kind: extra_forbidden" in r_bad_login.json()["message"]
        assert secret_pw_sentinel not in r_bad_login.text
        assert owner_email not in r_bad_login.text

        r_short_pw = diag_client.post(
            "/api/v1/auth/invitations/complete",
            headers=csrf_headers,
            json={"activation_token": secret_tok_sentinel, "new_password": "TINY-PW-99"},
        )
        assert r_short_pw.status_code == 422
        assert "new_password: too_short" in r_short_pw.json()["message"]
        assert secret_tok_sentinel not in r_short_pw.text
        assert "TINY-PW-99" not in r_short_pw.text

    def _activate_via_http(_tid: UUID, _email: str, _iid: UUID) -> None:
        with TestClient(app) as act_client:
            assert act_client.get("/api/v1/auth/invitations/activate").status_code == 200
            r_v = act_client.post(
                "/api/v1/auth/invitations/verify",
                headers=csrf_headers,
                json={"token_hash": "e2e-mock-token-hash"},
            )
            assert r_v.status_code == 200
            r_c = act_client.post(
                "/api/v1/auth/invitations/complete",
                headers=csrf_headers,
                json={"activation_token": r_v.json()["activation_token"], "new_password": student_pw},
            )
            assert r_c.status_code == 200

    def _verify_in_test_db(tid: UUID, em: str) -> tuple[str, UUID]:
        with security_env.admin_db.sessions() as db:
            inv = db.scalar(
                select(AccountInvitation).where(
                    AccountInvitation.invited_tenant_id == tid,
                    AccountInvitation.invited_email == em,
                )
            )
            assert inv is not None and inv.status == "accepted" and inv.external_user_id == student_sub
            return str(inv.external_user_id), inv.user_id

    result = e2e_mod.run_hosted_e2e(
        client_factory=lambda: TestClient(app),
        primary_tenant=primary_tenant,
        isolated_tenant=isolated_tenant,
        owner_email=owner_email,
        owner_password=HEAD_PASSWORD.get_secret_value(),
        student_email=student_email,
        student_password=student_pw,
        student_name="Hosted E2E Student",
        frontend_origin=origin,
        wait_for_activation=_activate_via_http,
        verify_db_fn=_verify_in_test_db,
    )
    assert result["external_user_id"] == student_sub
    assert invite_calls == 1

    # Verify resume_invitation_id on an already-accepted invitation runs post-activation checks without re-inviting.
    resumed_done = e2e_mod.run_hosted_e2e(
        client_factory=lambda: TestClient(app),
        primary_tenant=primary_tenant,
        isolated_tenant=isolated_tenant,
        owner_email=owner_email,
        owner_password=HEAD_PASSWORD.get_secret_value(),
        student_email=student_email,
        student_password=student_pw,
        student_name="Hosted E2E Student",
        frontend_origin=origin,
        wait_for_activation=lambda *_: pytest.fail("wait_for_activation should not run for accepted invite"),
        verify_db_fn=_verify_in_test_db,
        resume_invitation_id=result["invitation_id"],
    )
    assert resumed_done["invitation_id"] == result["invitation_id"]
    assert invite_calls == 1

    # Verify resume_invitation_id on an awaiting_activation invitation resumes activation without re-inviting.
    student_sub_2 = str(uuid4())
    student_email_2 = f"e2e-resume-{uuid4()}@example.test"
    student_sub = student_sub_2
    student_email = student_email_2
    with TestClient(app) as c_owner:
        owner_tok = c_owner.post(
            "/api/v1/auth/login",
            headers=csrf_headers,
            json={"kind": "email", "identifier": owner_email, "password": HEAD_PASSWORD.get_secret_value()},
        ).json()["access_token"]
        r_await = c_owner.post(
            f"/api/v1/tenants/{primary_tenant}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_tok}"},
            json={
                "email": student_email_2,
                "display_name": "Resume Awaiting",
                "role": "student",
                "redirect_to": f"{origin}/auth/activate",
            },
        )
        assert r_await.status_code == 201
        await_inv_id = UUID(r_await.json()["invitation_id"])
    assert invite_calls == 2
    resumed_await = e2e_mod.run_hosted_e2e(
        client_factory=lambda: TestClient(app),
        primary_tenant=primary_tenant,
        isolated_tenant=isolated_tenant,
        owner_email=owner_email,
        owner_password=HEAD_PASSWORD.get_secret_value(),
        student_email=student_email_2,
        student_password=student_pw,
        student_name="Resume Awaiting",
        frontend_origin=origin,
        wait_for_activation=_activate_via_http,
        verify_db_fn=_verify_in_test_db,
        resume_invitation_id=await_inv_id,
    )
    assert resumed_await["invitation_id"] == await_inv_id
    assert invite_calls == 2
