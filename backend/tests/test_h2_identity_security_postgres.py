"""Disposable PostgreSQL security tests for H2 invitation redemption and isolation."""

import hashlib
import os
import secrets
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from viora.config import AuthSettings, Settings
from viora.database_roles import (
    grant_application_privileges,
    grant_onboarding_verifier_privileges,
)
from viora.db import Database
from viora.identity.auth import AuthFailure, AuthService
from viora.identity.models import (
    AccountInvitation,
    AuthSession,
    MembershipRecord,
    PasswordCredential,
    User,
)
from viora.identity.provision import provision_account, verify_invited_email
from viora.identity.repository import SqlMembershipRepository
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    MembershipStatus,
)
from viora.institution.bootstrap import bootstrap_institution
from viora.security import AccessError

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
PASSWORD = SecretStr("H2 existing account password")
NEW_PASSWORD = SecretStr("H2 activated account password")


@dataclass(frozen=True)
class SecurityEnv:
    admin: Engine
    admin_db: Database
    app_db: Database
    verifier_db: Database


@pytest.fixture(scope="module")
def security_env() -> Iterator[SecurityEnv]:
    raw = os.environ.get("VIORA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Disposable VIORA_TEST_DATABASE_URL is required")
    base = make_url(raw)
    if base.database != "viora_test":
        pytest.fail("H2 security tests require the dedicated viora_test database")
    schema = f"h2_{uuid4().hex}"
    role = f"h2_app_{uuid4().hex[:8]}"
    verifier_role = f"h2_verify_{uuid4().hex[:8]}"
    role_password = secrets.token_urlsafe(32)
    verifier_password = secrets.token_urlsafe(32)
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    admin_url = scoped.render_as_string(hide_password=False)
    app_url = scoped.set(username=role, password=role_password).render_as_string(
        hide_password=False
    )
    verifier_url = scoped.set(
        username=verifier_role, password=verifier_password
    ).render_as_string(hide_password=False)
    root = create_engine(base)
    with root.begin() as connection:
        connection.execute(CreateSchema(schema))
        connection.connection.driver_connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS "
                "NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(role), sql.Literal(role_password))
        )
        connection.connection.driver_connection.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS "
                "NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            ).format(sql.Identifier(verifier_role), sql.Literal(verifier_password))
        )
    cfg = Config(str(ROOT / "alembic.ini"))
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    try:
        command.upgrade(cfg, "head")
        command.check(cfg)
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        grant_application_privileges(connection, role, schema)
        grant_onboarding_verifier_privileges(connection, verifier_role, schema)
        quoted_schema = connection.dialect.identifier_preparer.quote(schema)
        quoted_verifier = connection.dialect.identifier_preparer.quote(verifier_role)
        connection.execute(
            text(f"GRANT USAGE ON SCHEMA {quoted_schema} TO {quoted_verifier}")
        )
        connection.execute(
            text(
                f"GRANT SELECT, UPDATE (status) ON {quoted_schema}.users TO {quoted_verifier}"
            )
        )
        connection.execute(
            text(
                f"GRANT SELECT ON {quoted_schema}.password_credentials TO {quoted_verifier}"
            )
        )
        connection.execute(
            text(
                f"GRANT SELECT, INSERT, UPDATE (verified_at) ON "
                f"{quoted_schema}.verified_identity_attributes TO {quoted_verifier}"
            )
        )
        connection.execute(
            text(
                f"GRANT SELECT, UPDATE (purpose, invited_email, token_hash) ON "
                f"{quoted_schema}.account_invitations TO {quoted_verifier}"
            )
        )
    admin_db = Database(Settings(database_url=SecretStr(admin_url)))
    app_db = Database(Settings(database_url=SecretStr(app_url)))
    verifier_db = Database(Settings(database_url=SecretStr(verifier_url)))
    try:
        yield SecurityEnv(admin, admin_db, app_db, verifier_db)
    finally:
        verifier_db.close()
        app_db.close()
        admin_db.close()
        admin.dispose()
        with root.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
            connection.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
            )
            connection.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(verifier_role))
            )
        root.dispose()


def _invitation(
    env: SecurityEnv,
    *,
    tenant_id: UUID,
    user_id: UUID,
    purpose: str,
    email: str,
    expires_at: datetime | None = None,
) -> str:
    raw = secrets.token_urlsafe(32)
    with env.admin_db.sessions.begin() as db:
        db.add(
            MembershipRecord(
                tenant_id=tenant_id,
                user_id=user_id,
                status=MembershipStatus.invited,
                consent_required=True,
            )
        )
        db.add(
            AccountInvitation(
                invitation_id=uuid4(),
                invited_tenant_id=tenant_id,
                user_id=user_id,
                purpose=purpose,
                invited_email=email,
                token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                expires_at=expires_at or datetime.now(UTC) + timedelta(hours=1),
                created_at=datetime.now(UTC),
            )
        )
    return raw


def test_existing_account_requires_authentication_and_concurrent_redemption_is_single_use(
    security_env: SecurityEnv,
) -> None:
    env = security_env
    existing = provision_account(
        env.admin_db.sessions,
        email=f"existing-{uuid4()}@h2.test",
        display_name="Existing User",
        password=PASSWORD,
    )
    owner = provision_account(
        env.admin_db.sessions,
        email=f"owner-{uuid4()}@h2.test",
        display_name="Owner",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env.admin_db.sessions, name=f"H2 {uuid4()}", owner_user_id=owner.user_id
    ).tenant_id
    token = _invitation(
        env,
        tenant_id=tenant,
        user_id=existing.user_id,
        purpose="membership",
        email=f"existing-{existing.user_id}@ignored.test",
    )
    auth = AuthService(
        env.app_db.sessions, AuthSettings(signing_key=SecretStr("h" * 64))
    )
    pair = auth.login(
        IdentityAttributeKind.email, _email(env, existing.user_id), PASSWORD
    )
    with pytest.raises(AuthFailure):
        auth.accept_invite(token, SecretStr("attacker replacement password"))

    barrier = Barrier(2)

    def redeem() -> bool:
        barrier.wait()
        try:
            auth.accept_membership_invite(pair.access_token.get_secret_value(), token)
            return True
        except AuthFailure:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: redeem(), range(2)))
    assert sorted(outcomes) == [False, True]
    assert auth.verify(pair.access_token.get_secret_value()) is not None
    assert auth.login(
        IdentityAttributeKind.email, _email(env, existing.user_id), PASSWORD
    )
    with env.admin_db.sessions() as db:
        membership = db.get(MembershipRecord, (tenant, existing.user_id))
        assert membership is not None
        assert membership.status == MembershipStatus.active
        assert membership.consent_required is False


def _email(env: SecurityEnv, user_id: UUID) -> str:
    with env.admin_db.sessions() as db:
        return str(
            db.scalar(
                text(
                    "SELECT normalized_value FROM verified_identity_attributes "
                    "WHERE user_id=:user_id AND kind='email'"
                ),
                {"user_id": user_id},
            )
        )


def test_wrong_account_and_cross_tenant_invitation_access_are_denied(
    security_env: SecurityEnv,
) -> None:
    env = security_env
    owner_a = provision_account(
        env.admin_db.sessions,
        email=f"owner-a-{uuid4()}@h2.test",
        display_name="Owner A",
        password=PASSWORD,
    )
    owner_b = provision_account(
        env.admin_db.sessions,
        email=f"owner-b-{uuid4()}@h2.test",
        display_name="Owner B",
        password=PASSWORD,
    )
    tenant_a = bootstrap_institution(
        env.admin_db.sessions, name=f"A {uuid4()}", owner_user_id=owner_a.user_id
    ).tenant_id
    tenant_b = bootstrap_institution(
        env.admin_db.sessions, name=f"B {uuid4()}", owner_user_id=owner_b.user_id
    ).tenant_id
    invitee_b = provision_account(
        env.admin_db.sessions,
        email=f"invitee-b-{uuid4()}@h2.test",
        display_name="Invitee B",
        password=PASSWORD,
    )
    token_b = _invitation(
        env,
        tenant_id=tenant_b,
        user_id=invitee_b.user_id,
        purpose="membership",
        email=_email(env, invitee_b.user_id),
    )
    auth = AuthService(
        env.app_db.sessions, AuthSettings(signing_key=SecretStr("i" * 64))
    )
    bearer_a = auth.login(
        IdentityAttributeKind.email, _email(env, owner_a.user_id), PASSWORD
    ).access_token.get_secret_value()
    with pytest.raises(AuthFailure):
        auth.accept_membership_invite(bearer_a, token_b)

    with env.app_db.sessions.begin() as db:
        assert db.scalar(
            text(
                "SELECT has_column_privilege(current_user, 'account_invitations', "
                "'accepted_at', 'UPDATE')"
            )
        )
        assert not db.scalar(
            text(
                "SELECT has_column_privilege(current_user, 'account_invitations', "
                "'token_hash', 'UPDATE')"
            )
        )
        assert not db.scalar(
            text(
                "SELECT has_table_privilege(current_user, "
                "'verified_identity_attributes', 'INSERT')"
            )
        )
        db.execute(
            text("SELECT set_config('viora.tenant_id', :tenant, true)"),
            {"tenant": str(tenant_a)},
        )
        assert db.scalar(select(func.count()).select_from(AccountInvitation)) == 0
        digest = hashlib.sha256(token_b.encode()).hexdigest()
        db.execute(
            text("SELECT set_config('viora.invitation_hash', :digest, true)"),
            {"digest": digest},
        )
        visible = db.scalars(select(AccountInvitation)).all()
        assert len(visible) == 1 and visible[0].invited_tenant_id == tenant_b


def test_verified_new_account_activation_revokes_preexisting_sessions(
    security_env: SecurityEnv,
) -> None:
    env = security_env
    owner = provision_account(
        env.admin_db.sessions,
        email=f"activation-owner-{uuid4()}@h2.test",
        display_name="Owner",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env.admin_db.sessions, name=f"Activation {uuid4()}", owner_user_id=owner.user_id
    ).tenant_id
    user_id = uuid4()
    email = f"new-{user_id}@h2.test"
    with env.admin_db.sessions.begin() as db:
        db.add(
            User(user_id=user_id, display_name="New User", status=AccountStatus.pending)
        )
    token = _invitation(
        env,
        tenant_id=tenant,
        user_id=user_id,
        purpose="activation",
        email=email,
    )
    auth = AuthService(
        env.app_db.sessions, AuthSettings(signing_key=SecretStr("j" * 64))
    )
    with pytest.raises(AuthFailure):
        auth.accept_invite(token, NEW_PASSWORD)
    rotated_token = verify_invited_email(
        env.verifier_db.sessions, tenant_id=tenant, user_id=user_id, email=email
    ).get_secret_value()
    with pytest.raises(AuthFailure):
        auth.accept_invite(token, NEW_PASSWORD)
    old_session = uuid4()
    now = datetime.now(UTC)
    with env.admin_db.sessions.begin() as db:
        db.add(
            AuthSession(
                session_id=old_session,
                user_id=user_id,
                created_at=now,
                expires_at=now + timedelta(hours=2),
                refresh_expires_at=now + timedelta(hours=1),
            )
        )
    auth.accept_invite(rotated_token, NEW_PASSWORD)
    with env.admin_db.sessions() as db:
        assert db.get(PasswordCredential, user_id) is not None
        session = db.get(AuthSession, old_session)
        assert session is not None and session.revoked_at is not None
        membership = db.get(MembershipRecord, (tenant, user_id))
        assert membership is not None and membership.status == MembershipStatus.active
    assert auth.login(IdentityAttributeKind.email, email, NEW_PASSWORD)


def test_expired_activation_invitation_cannot_be_verified_or_redeemed(
    security_env: SecurityEnv,
) -> None:
    env = security_env
    owner = provision_account(
        env.admin_db.sessions,
        email=f"expired-owner-{uuid4()}@h2.test",
        display_name="Owner",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env.admin_db.sessions, name=f"Expired {uuid4()}", owner_user_id=owner.user_id
    ).tenant_id
    user_id = uuid4()
    email = f"expired-{user_id}@h2.test"
    with env.admin_db.sessions.begin() as db:
        db.add(
            User(user_id=user_id, display_name="Expired", status=AccountStatus.pending)
        )
    token = _invitation(
        env,
        tenant_id=tenant,
        user_id=user_id,
        purpose="activation",
        email=email,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    with pytest.raises(ValueError):
        verify_invited_email(
            env.verifier_db.sessions,
            tenant_id=tenant,
            user_id=user_id,
            email=email,
        )
    auth = AuthService(
        env.app_db.sessions, AuthSettings(signing_key=SecretStr("k" * 64))
    )
    with pytest.raises(AuthFailure):
        auth.accept_invite(token, NEW_PASSWORD)


def test_legacy_invitation_cannot_bypass_consent_through_status_transitions(
    security_env: SecurityEnv,
) -> None:
    env = security_env
    owner = provision_account(
        env.admin_db.sessions,
        email=f"legacy-owner-{uuid4()}@h2.test",
        display_name="Owner",
        password=PASSWORD,
    )
    invitee = provision_account(
        env.admin_db.sessions,
        email=f"legacy-invitee-{uuid4()}@h2.test",
        display_name="Invitee",
        password=PASSWORD,
    )
    tenant = bootstrap_institution(
        env.admin_db.sessions, name=f"Legacy {uuid4()}", owner_user_id=owner.user_id
    ).tenant_id
    with env.admin_db.sessions.begin() as db:
        db.add(
            MembershipRecord(
                tenant_id=tenant,
                user_id=invitee.user_id,
                status=MembershipStatus.invited,
                consent_required=None,
            )
        )
    with env.admin_db.sessions.begin() as db:
        repo = SqlMembershipRepository(db)
        repo.set_membership_status(tenant, invitee.user_id, MembershipStatus.disabled)
    with env.admin_db.sessions.begin() as db:
        membership = db.get(MembershipRecord, (tenant, invitee.user_id))
        assert membership is not None and membership.consent_required is True
        with pytest.raises(AccessError):
            SqlMembershipRepository(db).set_membership_status(
                tenant, invitee.user_id, MembershipStatus.active
            )
