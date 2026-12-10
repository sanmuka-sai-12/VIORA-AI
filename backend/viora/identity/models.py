from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from .schemas import AccountStatus, InstitutionRole, MembershipStatus


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("btrim(display_name) <> ''", name="ck_users_display_name"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    status: Mapped[AccountStatus] = mapped_column(
        Enum(
            AccountStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_users_status",
        ),
        server_default=AccountStatus.pending.value,
    )


class VerifiedIdentityAttribute(Base):
    """Email values are case-insensitive login identifiers; pending claims live outside this table."""

    __tablename__ = "verified_identity_attributes"
    __table_args__ = (
        UniqueConstraint("kind", "normalized_value", name="uq_verified_identifier"),
        CheckConstraint("kind IN ('email', 'phone')", name="ck_verified_kind"),
        CheckConstraint(
            "normalized_value = btrim(normalized_value) AND normalized_value <> ''",
            name="ck_verified_normalized",
        ),
        CheckConstraint(
            "kind <> 'email' OR normalized_value = lower(normalized_value)",
            name="ck_verified_email_case",
        ),
        CheckConstraint(
            "kind <> 'phone' OR normalized_value ~ '^\\+[1-9][0-9]{1,14}$'",
            name="ck_verified_phone_e164",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    normalized_value: Mapped[str] = mapped_column(Text)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# Bounded identity keys keep composite PostgreSQL B-tree entries below page limits.
PROVIDER_NAME_LENGTH = 64
ISSUER_LENGTH = 256
EXTERNAL_SUBJECT_LENGTH = 255


class ExternalIdentityMapping(Base):
    """Operator-provisioned global identity binding; runtime access is SELECT only."""

    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint(
            "provider", "issuer", "user_id", name="uq_external_identity_user"
        ),
        CheckConstraint(
            "provider = btrim(provider) AND provider <> ''", name="ck_external_provider"
        ),
        CheckConstraint(
            "issuer = btrim(issuer) AND issuer <> ''", name="ck_external_issuer"
        ),
        CheckConstraint("btrim(external_subject) <> ''", name="ck_external_subject"),
    )

    provider: Mapped[str] = mapped_column(
        String(PROVIDER_NAME_LENGTH), primary_key=True
    )
    issuer: Mapped[str] = mapped_column(String(ISSUER_LENGTH), primary_key=True)
    external_subject: Mapped[str] = mapped_column(
        String(EXTERNAL_SUBJECT_LENGTH), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PasswordCredential(Base):
    """Only the credential adapter reads encoded verifier material."""

    __tablename__ = "password_credentials"
    __table_args__ = (
        CheckConstraint("btrim(password_hash) <> ''", name="ck_password_hash_present"),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True
    )
    password_hash: Mapped[str] = mapped_column(Text)


class MembershipRecord(Base):
    __tablename__ = "memberships"
    __table_args__ = (Index("ix_memberships_user_status", "user_id", "status"),)
    consent_required: Mapped[bool | None] = mapped_column(Boolean, default=None)

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("institutions.tenant_id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[MembershipStatus] = mapped_column(
        Enum(
            MembershipStatus,
            native_enum=False,
            create_constraint=True,
            name="ck_memberships_status",
        ),
        server_default=MembershipStatus.invited.value,
    )


class RoleGrant(Base):
    __tablename__ = "role_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_role_grants_membership",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    role: Mapped[InstitutionRole] = mapped_column(
        Enum(
            InstitutionRole,
            native_enum=False,
            create_constraint=True,
            name="ck_role_grants_role",
        ),
        primary_key=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    """One login is one family; all refresh generations share this revocation root."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_user_id", "user_id"),
        CheckConstraint("expires_at > created_at", name="ck_auth_session_lifetime"),
        CheckConstraint(
            "refresh_expires_at <= expires_at", name="ck_auth_refresh_limit"
        ),
    )

    session_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RefreshToken(Base):
    """Retain consumed hashes until the family expires to detect replay."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_session_id", "session_id"),)

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[UUID] = mapped_column(
        ForeignKey("auth_sessions.session_id", ondelete="CASCADE")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthRateLimit(Base):
    """Multi-worker rate-limit buckets for authentication transport endpoints."""

    __tablename__ = "auth_rate_limits"
    __table_args__ = (
        CheckConstraint("request_count >= 1", name="ck_auth_rate_limit_count"),
        Index("ix_auth_rate_limits_window_started_at", "window_started_at"),
    )

    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    bucket_key: Mapped[str] = mapped_column(Text, primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    request_count: Mapped[int] = mapped_column(Integer)


INVITATION_STATUS_VALUES = (
    "pending",
    "provisioning",
    "awaiting_activation",
    "accepted",
    "expired",
    "revoked",
    "failed",
    "provisioning_indeterminate",
)


class AccountInvitation(Base):
    """One-time institution-issued invitation token for activating a pending account."""

    __tablename__ = "account_invitations"
    __table_args__ = (
        Index("ix_account_invitations_user_id", "user_id"),
        Index(
            "uq_account_invitations_active_tenant_email",
            "invited_tenant_id",
            "invited_email",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'provisioning', 'awaiting_activation', 'provisioning_indeterminate') "
                "AND invited_tenant_id IS NOT NULL AND invited_email IS NOT NULL"
            ),
        ),
        Index(
            "uq_account_invitations_external_user",
            "provider",
            "issuer",
            "external_user_id",
            unique=True,
            postgresql_where=text(
                "provider IS NOT NULL AND issuer IS NOT NULL AND external_user_id IS NOT NULL "
                "AND status IN ('awaiting_activation', 'accepted')"
            ),
        ),
        CheckConstraint(
            "purpose IS NULL OR purpose IN ('activation', 'membership')",
            name="ck_account_invitation_purpose",
        ),
        CheckConstraint(
            "invited_email IS NULL OR (invited_email = lower(btrim(invited_email)) AND invited_email <> '')",
            name="ck_account_invitation_email",
        ),
        CheckConstraint(
            "status IN ('pending', 'provisioning', 'awaiting_activation', 'accepted', 'expired', 'revoked', 'failed', 'provisioning_indeterminate')",
            name="ck_account_invitation_status",
        ),
    )

    invitation_id: Mapped[UUID] = mapped_column(primary_key=True)
    invited_tenant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("institutions.tenant_id", ondelete="RESTRICT")
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE")
    )
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    purpose: Mapped[str | None] = mapped_column(Text, default=None)
    invited_email: Mapped[str | None] = mapped_column(Text, default=None)
    intended_role: Mapped[str | None] = mapped_column(Text, default=None)
    invited_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), default=None
    )
    provider: Mapped[str | None] = mapped_column(
        String(PROVIDER_NAME_LENGTH), default=None
    )
    issuer: Mapped[str | None] = mapped_column(String(ISSUER_LENGTH), default=None)
    external_user_id: Mapped[str | None] = mapped_column(
        String(EXTERNAL_SUBJECT_LENGTH), default=None
    )
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    provisioning_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    failure_code: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ManagedInvitationProvision(Base):
    """Verifier-written provenance binding an invitation to a provider-issued subject."""

    __tablename__ = "managed_invitation_provisions"

    invitation_id: Mapped[UUID] = mapped_column(
        ForeignKey("account_invitations.invitation_id", ondelete="CASCADE"),
        primary_key=True,
    )
    tenant_id: Mapped[UUID]
    user_id: Mapped[UUID]
    email: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(PROVIDER_NAME_LENGTH))
    issuer: Mapped[str] = mapped_column(String(ISSUER_LENGTH))
    external_user_id: Mapped[str] = mapped_column(String(EXTERNAL_SUBJECT_LENGTH))
    provisioned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ManagedActivationSession(Base):
    """Durable, Fernet-encrypted activation state; plaintext tokens are never stored."""

    __tablename__ = "managed_activation_sessions"
    __table_args__ = (Index("ix_managed_activation_sessions_expires_at", "expires_at"),)

    jti_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    invitation_id: Mapped[UUID] = mapped_column(
        ForeignKey("account_invitations.invitation_id", ondelete="CASCADE")
    )
    external_subject: Mapped[str] = mapped_column(String(EXTERNAL_SUBJECT_LENGTH))
    email: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(PROVIDER_NAME_LENGTH))
    issuer: Mapped[str] = mapped_column(String(ISSUER_LENGTH))
    encrypted_token: Mapped[str | None] = mapped_column(Text, default=None)
    password_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    password_set: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
