"""Real restricted-role checks; only the external credential verifier is mocked."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from test_h2_identity_security_postgres import SecurityEnv
from test_h2_identity_security_postgres import security_env as security_env  # noqa: PLC0414 -- explicit pytest fixture re-export

from viora.authorization.public import AuthorizationService
from viora.config import AuthSettings
from viora.contracts import ResourceRef
from viora.identity.auth import AuthFailure, AuthService
from viora.identity.models import (
    AuthSession,
    MembershipRecord,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.schemas import (
    AccountStatus,
    IdentityAttributeKind,
    MembershipStatus,
)
from viora.institution.bootstrap import bootstrap_institution
from viora.security import AccessError

pytestmark = pytest.mark.postgres
PASSWORD = SecretStr("AUTH-2A local test password")
SETTINGS = AuthSettings(signing_key=SecretStr("a" * 64))
ISSUER = "https://identity.example.test/auth"


@dataclass(frozen=True)
class RejectingProvider:
    def authenticate(
        self,
        db: Session,
        kind: IdentityAttributeKind,
        identifier: str,
        password: SecretStr,
    ) -> UUID | None:
        return None


def test_selected_provider_never_falls_back(security_env: SecurityEnv) -> None:
    user_id, email = seed_user(security_env)
    local = AuthService(security_env.app_db.sessions, SETTINGS)
    assert local.login(IdentityAttributeKind.email, email, PASSWORD)
    service = AuthService(
        security_env.app_db.sessions, SETTINGS, provider=RejectingProvider()
    )
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, PASSWORD)
    with security_env.admin_db.sessions() as db:
        assert (
            len(
                db.scalars(
                    select(AuthSession).where(AuthSession.user_id == user_id)
                ).all()
            )
            == 1
        )


def seed_user(env: SecurityEnv) -> tuple[UUID, str]:
    user_id = uuid4()
    email = f"{user_id}@example.test"
    local = AuthService(env.app_db.sessions, SETTINGS)
    with env.admin_db.sessions.begin() as db:
        db.add(
            User(
                user_id=user_id,
                display_name="Provider test",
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
                user_id=user_id, password_hash=local.passwords.hash(PASSWORD)
            )
        )
    return user_id, email


def external_service(
    env: SecurityEnv,
    subject: str,
    *,
    claim_issuer: str = ISSUER,
    claim_provider: str = "mock",
) -> AuthService:
    from viora.identity.providers import ExternalAuthProvider, ExternalIdentity

    class MockVerifier:
        def authenticate(
            self, kind: IdentityAttributeKind, identifier: str, password: SecretStr
        ) -> ExternalIdentity | None:
            return ExternalIdentity(
                provider=claim_provider, issuer=claim_issuer, subject=subject
            )

    return AuthService(
        env.app_db.sessions,
        SETTINGS,
        provider=ExternalAuthProvider(
            provider="mock", issuer=ISSUER, verifier=MockVerifier()
        ),
    )


def seed_mapping(
    env: SecurityEnv, user_id: UUID, subject: str, *, issuer: str = ISSUER
) -> None:
    with env.admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO external_identities (provider, issuer, external_subject, user_id) VALUES ('mock', :issuer, :subject, :user_id)"
            ),
            {"issuer": issuer, "subject": subject, "user_id": user_id},
        )


def test_unmapped_identity_cannot_link_by_matching_email(
    security_env: SecurityEnv,
) -> None:
    user_id, email = seed_user(security_env)
    service = external_service(security_env, str(uuid4()))
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, PASSWORD)
    with security_env.admin.begin() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM external_identities WHERE user_id=:id"),
                {"id": user_id},
            )
            == 0
        )


@pytest.mark.parametrize("collision", ["subject", "user", "missing_user"])
def test_mapping_constraints(security_env: SecurityEnv, collision: str) -> None:
    first, _ = seed_user(security_env)
    second, _ = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, first, subject)
    with pytest.raises(IntegrityError):
        seed_mapping(
            security_env,
            second
            if collision == "subject"
            else first
            if collision == "user"
            else uuid4(),
            subject if collision == "subject" else str(uuid4()),
        )


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO external_identities (provider, issuer, external_subject, user_id) VALUES ('mock', :issuer, :subject, :id)",
        "UPDATE external_identities SET user_id=:id WHERE external_subject=:subject",
        "DELETE FROM external_identities WHERE external_subject=:subject",
        "TRUNCATE external_identities",
    ],
)
def test_runtime_cannot_link_or_rebind(
    security_env: SecurityEnv, statement: str
) -> None:
    user_id, _ = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    with pytest.raises(DBAPIError) as error, security_env.app_db.sessions.begin() as db:
        db.execute(
            text(statement), {"issuer": ISSUER, "subject": subject, "id": user_id}
        )
    assert getattr(error.value.orig, "sqlstate", None) == "42501"


@pytest.mark.parametrize(
    "claim_provider,claim_issuer", [("other", ISSUER), ("mock", ISSUER + "/other")]
)
def test_untrusted_authority_rejected(
    security_env: SecurityEnv, claim_provider: str, claim_issuer: str
) -> None:
    user_id, email = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(
        security_env, subject, claim_provider=claim_provider, claim_issuer=claim_issuer
    )
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, PASSWORD)


def test_same_subject_in_different_issuer_is_not_same_identity(
    security_env: SecurityEnv,
) -> None:
    first, email = seed_user(security_env)
    second, _ = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, first, subject)
    seed_mapping(security_env, second, subject, issuer=ISSUER + "/other")
    service = external_service(security_env, subject)
    pair = service.login(IdentityAttributeKind.email, email, PASSWORD)
    actor = service.verify(pair.access_token.get_secret_value())
    assert actor is not None and actor.actor_id == first


@pytest.mark.parametrize("state", [AccountStatus.disabled, AccountStatus.pending])
def test_account_state_rechecked_for_external_login_and_session(
    security_env: SecurityEnv, state: AccountStatus
) -> None:
    user_id, email = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(security_env, subject)
    pair = service.login(IdentityAttributeKind.email, email, PASSWORD)
    with security_env.admin_db.sessions.begin() as db:
        db.execute(update(User).where(User.user_id == user_id).values(status=state))
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, PASSWORD)
    assert service.verify(pair.access_token.get_secret_value()) is None
    with pytest.raises(AuthFailure):
        service.refresh(pair.refresh_token)


def test_external_sessions_revoke_immediately(security_env: SecurityEnv) -> None:
    user_id, email = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(security_env, subject)
    first = service.login(IdentityAttributeKind.email, email, PASSWORD)
    second = service.refresh(first.refresh_token)
    with pytest.raises(AuthFailure):
        service.refresh(first.refresh_token)
    assert service.verify(second.access_token.get_secret_value()) is None
    third = service.login(IdentityAttributeKind.email, email, PASSWORD)
    service.logout_all(third.access_token.get_secret_value())
    assert service.verify(third.access_token.get_secret_value()) is None


def test_external_provider_cannot_change_local_credentials(
    security_env: SecurityEnv,
) -> None:
    user_id, email = seed_user(security_env)
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(security_env, subject)
    pair = service.login(IdentityAttributeKind.email, email, PASSWORD)
    with pytest.raises(AuthFailure):
        service.change_password(
            pair.access_token.get_secret_value(),
            PASSWORD,
            SecretStr("different new password"),
        )
    assert AuthService(security_env.app_db.sessions, SETTINGS).login(
        IdentityAttributeKind.email, email, PASSWORD
    )


def test_external_login_preserves_tenant_isolation_and_pending_consent(
    security_env: SecurityEnv,
) -> None:
    user_id, email = seed_user(security_env)
    other, _ = seed_user(security_env)
    own = bootstrap_institution(
        security_env.admin_db.sessions, name="Own", owner_user_id=user_id
    )
    foreign = bootstrap_institution(
        security_env.admin_db.sessions, name="Foreign", owner_user_id=other
    )
    with security_env.admin_db.sessions.begin() as db:
        db.add(
            MembershipRecord(
                tenant_id=foreign.tenant_id,
                user_id=user_id,
                status=MembershipStatus.invited,
                consent_required=True,
            )
        )
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(security_env, subject)
    bearer = service.login(
        IdentityAttributeKind.email, email, PASSWORD
    ).access_token.get_secret_value()
    gate = AuthorizationService(security_env.app_db, service)
    own_ref = ResourceRef(
        tenant_id=own.tenant_id, kind="institution", resource_id=own.tenant_id
    )
    other_ref = ResourceRef(
        tenant_id=foreign.tenant_id, kind="institution", resource_id=foreign.tenant_id
    )
    with gate.transaction(bearer, "institution.read", own_ref) as scope:
        assert (
            scope.session.scalar(
                text("SELECT count(*) FROM institutions WHERE tenant_id=:id"),
                {"id": foreign.tenant_id},
            )
            == 0
        )
    with (
        pytest.raises(AccessError) as error,
        gate.transaction(bearer, "institution.read", other_ref),
    ):
        pytest.fail("Foreign institution must remain inaccessible")
    assert error.value.status == 403
    with security_env.admin_db.sessions() as db:
        membership = db.get(MembershipRecord, (foreign.tenant_id, user_id))
        assert (
            membership is not None
            and membership.status == MembershipStatus.invited
            and membership.consent_required is True
        )


def test_upgrade_restricts_inherited_grants_and_preserves_users(
    security_env: SecurityEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from psycopg import sql
    from sqlalchemy import create_engine
    from sqlalchemy.schema import CreateSchema, DropSchema

    schema, role = f"auth2a_upgrade_{uuid4().hex}", f"auth2a_reader_{uuid4().hex}"
    url = security_env.admin.url.update_query_dict(
        {"options": f"-csearch_path={schema}"}
    )
    admin = create_engine(url)
    with security_env.admin.begin() as connection:
        connection.execute(CreateSchema(schema))
        connection.connection.driver_connection.execute(
            sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(
                sql.Identifier(role)
            )
        )
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    monkeypatch.setenv(
        "MIGRATION_DATABASE_URL", url.render_as_string(hide_password=False)
    )
    try:
        command.upgrade(config, "0025_invitation_security")
        user_id = uuid4()
        with admin.begin() as connection:
            driver = connection.connection.driver_connection
            driver.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role)
                )
            )
            driver.execute(
                sql.SQL("GRANT SELECT ON verified_identity_attributes TO {}").format(
                    sql.Identifier(role)
                )
            )
            driver.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT ALL ON TABLES TO {}, PUBLIC"
                ).format(sql.Identifier(schema), sql.Identifier(role))
            )
            connection.execute(
                text(
                    "INSERT INTO users (user_id, display_name, status) VALUES (:id, 'Preserved', 'active')"
                ),
                {"id": user_id},
            )
        command.upgrade(config, "head")
        command.check(config)
        with admin.begin() as connection:
            assert (
                connection.scalar(
                    text("SELECT display_name FROM users WHERE user_id=:id"),
                    {"id": user_id},
                )
                == "Preserved"
            )
            assert (
                connection.scalar(text("SELECT count(*) FROM external_identities")) == 0
            )
            for privilege in (
                "SELECT",
                "INSERT",
                "UPDATE",
                "DELETE",
                "TRUNCATE",
                "REFERENCES",
                "TRIGGER",
            ):
                assert connection.scalar(
                    text(
                        "SELECT has_table_privilege(:role, 'external_identities', :privilege)"
                    ),
                    {"role": role, "privilege": privilege},
                ) is (privilege == "SELECT")
            assert (
                connection.scalar(
                    text(
                        "SELECT count(*) FROM pg_class c, LATERAL aclexplode(c.relacl) acl WHERE c.oid='external_identities'::regclass AND acl.grantee=0"
                    )
                )
                == 0
            )
        with admin.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO external_identities (provider, issuer, external_subject, user_id) VALUES ('mock', :issuer, 'preserved', :id)"
                ),
                {"issuer": ISSUER, "id": user_id},
            )
        with pytest.raises(DBAPIError, match="Existing external identity bindings"):
            command.downgrade(config, "0025_invitation_security")
        with admin.begin() as connection:
            assert (
                connection.scalar(text("SELECT count(*) FROM external_identities")) == 1
            )
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0027_managed_onboarding"
            )
            connection.execute(text("DELETE FROM external_identities"))
        command.downgrade(config, "0025_invitation_security")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        admin.dispose()
        with security_env.admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
            connection.connection.driver_connection.execute(
                sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
            )


def test_external_failure_does_not_use_valid_local_password(
    security_env: SecurityEnv,
) -> None:
    from viora.identity.providers import ExternalAuthProvider, ExternalIdentity

    _, email = seed_user(security_env)

    class UnavailableVerifier:
        def authenticate(
            self, kind: IdentityAttributeKind, identifier: str, password: SecretStr
        ) -> ExternalIdentity | None:
            raise ConnectionError("Mock external outage")

    service = AuthService(
        security_env.app_db.sessions,
        SETTINGS,
        provider=ExternalAuthProvider(
            provider="mock", issuer=ISSUER, verifier=UnavailableVerifier()
        ),
    )
    with pytest.raises(ConnectionError, match="Mock external outage"):
        service.login(IdentityAttributeKind.email, email, PASSWORD)


def test_external_activation_is_denied_but_signed_in_consent_is_preserved(
    security_env: SecurityEnv,
) -> None:
    from test_h2_identity_security_postgres import _invitation

    user_id, email = seed_user(security_env)
    owner, _ = seed_user(security_env)
    tenant = bootstrap_institution(
        security_env.admin_db.sessions, name="Consent", owner_user_id=owner
    )
    token = _invitation(
        security_env,
        tenant_id=tenant.tenant_id,
        user_id=user_id,
        purpose="membership",
        email=email,
    )
    subject = str(uuid4())
    seed_mapping(security_env, user_id, subject)
    service = external_service(security_env, subject)
    with pytest.raises(AuthFailure):
        service.accept_invite(token, SecretStr("replacement password"))
    pair = service.login(IdentityAttributeKind.email, email, PASSWORD)
    assert (
        service.accept_membership_invite(pair.access_token.get_secret_value(), token)
        == user_id
    )
    with security_env.admin_db.sessions() as db:
        membership = db.get(MembershipRecord, (tenant.tenant_id, user_id))
        assert membership is not None and membership.status == MembershipStatus.active
        assert membership.consent_required is False
    with pytest.raises(AuthFailure):
        service.accept_membership_invite(pair.access_token.get_secret_value(), token)


@pytest.mark.parametrize("subject", ["Subject", " subject "])
def test_subject_is_opaque_not_casefolded_or_trimmed(
    security_env: SecurityEnv, subject: str
) -> None:
    user_id, email = seed_user(security_env)
    unique = str(uuid4())
    seed_mapping(security_env, user_id, unique + "subject")
    service = external_service(security_env, unique + subject)
    with pytest.raises(AuthFailure):
        service.login(IdentityAttributeKind.email, email, PASSWORD)
