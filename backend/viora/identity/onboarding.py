"""Managed institutional onboarding, encrypted activation state, and reconciliation."""

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

import jwt
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import delete, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ..config import AuthSettings
from ..contracts import Contract
from ..security import AccessError
from .auth import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from .models import (
    AccountInvitation,
    ExternalIdentityMapping,
    ManagedActivationSession,
    ManagedInvitationProvision,
    MembershipRecord,
    RoleGrant,
    User,
    VerifiedIdentityAttribute,
)
from .schemas import AccountStatus, InstitutionRole, MembershipStatus
from .supabase import SUPABASE_PROVIDER, SupabaseJwtVerifier
from .supabase_admin import (
    SupabaseAdminClient,
    SupabaseAdminConflictError,
    SupabaseAdminCredentialError,
    SupabaseAdminRateLimitError,
    SupabaseAdminTimeoutError,
    SupabaseAdminUnavailableError,
    SupabaseSamePasswordError,
    SupabaseTokenRejectedError,
    _validate_redirect_destination,
)

ACTIVATION_AUDIENCE = "viora-activation"
ACTIVATION_TTL_SECONDS = 600
ACTIVATION_SESSION_RETENTION_SECONDS = ACTIVATION_TTL_SECONDS

ManagedInvitationStatus = Literal[
    "pending",
    "provisioning",
    "awaiting_activation",
    "accepted",
    "expired",
    "revoked",
    "failed",
    "provisioning_indeterminate",
]


class ManagedInvitationSummary(Contract):
    invitation_id: UUID
    tenant_id: UUID
    user_id: UUID
    email: str
    display_name: str
    intended_role: InstitutionRole | None = None
    invited_by_user_id: UUID | None = None
    provider: str | None = None
    external_user_id: str | None = None
    status: ManagedInvitationStatus
    purpose: str | None = None
    provisioning_attempts: int = 0
    failure_code: str | None = None
    created_at: datetime
    expires_at: datetime
    activated_at: datetime | None = None
    revoked_at: datetime | None = None
    last_attempt_at: datetime | None = None


class ActivationVerifyResponse(Contract):
    activation_token: str
    expires_in: int = ACTIVATION_TTL_SECONDS


class ActivationCompleteResponse(Contract):
    user_id: UUID
    status: Literal["activated"] = "activated"


def _activation_fernet(signing_key: SecretStr) -> Fernet:
    derived = hmac.new(
        signing_key.get_secret_value().encode("utf-8"),
        b"viora-activation-session-v1",
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def _hash_jti(jti: str) -> str:
    return hashlib.sha256(jti.encode("utf-8")).hexdigest()


def _to_summary(inv: AccountInvitation, display_name: str) -> ManagedInvitationSummary:
    assert inv.invited_tenant_id is not None
    assert inv.invited_email is not None
    role = InstitutionRole(inv.intended_role) if inv.intended_role is not None else None
    return ManagedInvitationSummary(
        invitation_id=inv.invitation_id,
        tenant_id=inv.invited_tenant_id,
        user_id=inv.user_id,
        email=inv.invited_email,
        display_name=display_name,
        intended_role=role,
        invited_by_user_id=inv.invited_by_user_id,
        provider=inv.provider,
        external_user_id=inv.external_user_id,
        status=cast(ManagedInvitationStatus, inv.status),
        purpose=inv.purpose,
        provisioning_attempts=inv.provisioning_attempts,
        failure_code=inv.failure_code,
        created_at=inv.created_at,
        expires_at=inv.expires_at,
        activated_at=inv.activated_at,
        revoked_at=inv.revoked_at,
        last_attempt_at=inv.last_attempt_at,
    )


class ManagedOnboardingService:
    """Coordinates authorized invitation provisioning and least-privilege activation."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: AuthSettings,
        *,
        verifier_sessions: sessionmaker[Session] | None = None,
        admin_client: SupabaseAdminClient | None = None,
        jwt_verifier: SupabaseJwtVerifier | None = None,
        on_close: object | None = None,
    ) -> None:
        bind: object = sessions.kw.get("bind")
        if not isinstance(bind, Engine) or bind.dialect.name != "postgresql":
            raise ValueError(
                "ManagedOnboardingService requires a PostgreSQL session factory"
            )
        self.sessions: sessionmaker[Session] = sessionmaker(
            bind.execution_options(isolation_level="READ COMMITTED"),
            expire_on_commit=False,
        )
        self.verifier_sessions: sessionmaker[Session] | None = None
        if verifier_sessions is not None:
            v_bind: object = verifier_sessions.kw.get("bind")
            if not isinstance(v_bind, Engine) or v_bind.dialect.name != "postgresql":
                raise ValueError(
                    "verifier_sessions requires a PostgreSQL session factory"
                )
            self.verifier_sessions = sessionmaker(
                v_bind.execution_options(isolation_level="READ COMMITTED"),
                expire_on_commit=False,
            )
        self.settings = settings
        self.admin_client = admin_client
        self.jwt_verifier = jwt_verifier
        self._on_close = on_close

    def close(self) -> None:
        if callable(self._on_close):
            self._on_close()

    def _require_provisioning(
        self,
    ) -> tuple[SupabaseAdminClient, SupabaseJwtVerifier, str]:
        admin_client, jwt_verifier, issuer, _ = self._require_activation_runtime()
        return admin_client, jwt_verifier, issuer

    def _require_activation_runtime(
        self,
    ) -> tuple[SupabaseAdminClient, SupabaseJwtVerifier, str, sessionmaker[Session]]:
        if (
            self.settings.provider != SUPABASE_PROVIDER
            or self.admin_client is None
            or self.jwt_verifier is None
        ):
            raise AccessError(
                503,
                "managed_onboarding_unavailable",
                "Managed external onboarding is not configured",
            )
        if self.verifier_sessions is None:
            raise AccessError(
                503,
                "managed_onboarding_unavailable",
                "Managed activation verifier database role is not configured",
            )
        return (
            self.admin_client,
            self.jwt_verifier,
            self.admin_client.settings.effective_issuer,
            self.verifier_sessions,
        )

    def _cleanup_expired_activation_sessions(
        self, db: Session, now: datetime
    ) -> int:
        res = db.execute(
            delete(ManagedActivationSession).where(
                ManagedActivationSession.expires_at <= now
            )
        )
        return int(res.rowcount or 0)

    def cleanup_expired_activation_sessions(
        self, now: datetime | None = None
    ) -> int:
        """Delete expired encrypted activation session records beyond retention."""
        _, _, _, verifier_sessions = self._require_activation_runtime()
        ts = now or datetime.now(UTC)
        with verifier_sessions.begin() as db:
            return self._cleanup_expired_activation_sessions(db, ts)

    def _record_trusted_provisioning(
        self,
        verifier_sessions: sessionmaker[Session],
        *,
        invitation_id: UUID,
        issuer: str,
        external_user_id: str,
        email: str,
    ) -> None:
        with verifier_sessions.begin() as vdb:
            vdb.execute(
                text(
                    "SELECT record_managed_invitation_provisioning(:iid, :provider, :issuer, :ext_uid, :email)"
                ),
                {
                    "iid": invitation_id,
                    "provider": SUPABASE_PROVIDER,
                    "issuer": issuer,
                    "ext_uid": external_user_id,
                    "email": email,
                },
            )

    def _bind_tenant(self, db: Session, tenant_id: UUID) -> None:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :tenant, true)"),
            {"tenant": str(tenant_id)},
        )

    def create_and_provision(
        self,
        *,
        tenant_id: UUID,
        actor_id: UUID,
        actor_roles: frozenset[str],
        email: str,
        display_name: str,
        role: InstitutionRole,
        redirect_to: str | None = None,
    ) -> ManagedInvitationSummary:
        admin_client, _, issuer = self._require_provisioning()

        if role == InstitutionRole.institution_owner:
            raise AccessError(
                403,
                "forbidden",
                "Institution owners cannot be provisioned via invitation",
            )
        if (
            role == InstitutionRole.institution_admin
            and InstitutionRole.institution_owner.value not in actor_roles
        ):
            raise AccessError(
                403,
                "forbidden",
                "Only an institution owner can invite an institution admin",
            )

        normalized_email = email.strip().lower()
        cleaned_name = display_name.strip()
        if not normalized_email or "@" not in normalized_email:
            raise AccessError(
                422, "invalid_request", "A valid email address is required"
            )
        if not cleaned_name:
            raise AccessError(
                422, "invalid_request", "A non-empty display name is required"
            )

        try:
            validated_redirect = _validate_redirect_destination(
                redirect_to, admin_client.settings.redirect_urls
            )
        except ValueError as exc:
            raise AccessError(422, "invalid_redirect", str(exc)) from None

        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self.settings.invitation_ttl_seconds)
        invitation_id = uuid4()
        needs_external_provision = False

        try:
            with self.sessions.begin() as db:
                self._bind_tenant(db, tenant_id)
                existing_uid = db.scalar(
                    select(VerifiedIdentityAttribute.user_id).where(
                        VerifiedIdentityAttribute.kind == "email",
                        VerifiedIdentityAttribute.normalized_value == normalized_email,
                    )
                )
                if existing_uid is not None:
                    user = db.scalar(
                        select(User)
                        .where(User.user_id == existing_uid)
                        .with_for_update()
                    )
                    if user is None or user.status == AccountStatus.disabled:
                        raise AccessError(
                            409,
                            "user_ineligible",
                            "Cannot invite a disabled user account",
                        )
                    existing_mem = db.scalar(
                        select(MembershipRecord)
                        .where(
                            MembershipRecord.tenant_id == tenant_id,
                            MembershipRecord.user_id == existing_uid,
                        )
                        .with_for_update()
                    )
                    if existing_mem is not None:
                        raise AccessError(
                            409,
                            "duplicate_record",
                            "User already has a membership record in this institution",
                        )
                    existing_mapping = db.scalar(
                        select(ExternalIdentityMapping).where(
                            ExternalIdentityMapping.provider == SUPABASE_PROVIDER,
                            ExternalIdentityMapping.issuer == issuer,
                            ExternalIdentityMapping.user_id == existing_uid,
                        )
                    )
                    if existing_mapping is None:
                        raise AccessError(
                            409,
                            "identity_reconciliation_required",
                            "Existing account lacks a verified external identity mapping",
                        )
                    uid = existing_uid
                    effective_name = user.display_name
                    purpose = "membership"
                    initial_status = "pending"
                    external_subject: str | None = None
                else:
                    uid = uuid4()
                    effective_name = cleaned_name
                    purpose = "activation"
                    initial_status = "provisioning"
                    external_subject = None
                    needs_external_provision = True
                    db.add(
                        User(
                            user_id=uid,
                            display_name=cleaned_name,
                            status=AccountStatus.pending,
                        )
                    )
                    db.flush()

                db.add(
                    MembershipRecord(
                        tenant_id=tenant_id,
                        user_id=uid,
                        status=MembershipStatus.invited,
                        consent_required=True,
                    )
                )
                db.add(RoleGrant(tenant_id=tenant_id, user_id=uid, role=role))
                token_digest = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
                db.add(
                    AccountInvitation(
                        invitation_id=invitation_id,
                        invited_tenant_id=tenant_id,
                        user_id=uid,
                        token_hash=token_digest,
                        expires_at=expires_at,
                        created_at=now,
                        purpose=purpose,
                        invited_email=normalized_email,
                        intended_role=role.value,
                        invited_by_user_id=actor_id,
                        provider=SUPABASE_PROVIDER,
                        issuer=issuer,
                        external_user_id=external_subject,
                        status=initial_status,
                        provisioning_attempts=1 if needs_external_provision else 0,
                        last_attempt_at=now if needs_external_provision else None,
                        updated_at=now,
                    )
                )
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23505":
                raise AccessError(
                    409,
                    "duplicate_invitation",
                    "An active invitation or membership already exists for this email",
                ) from None
            raise

        if not needs_external_provision:
            with self.sessions() as db:
                self._bind_tenant(db, tenant_id)
                inv = db.get(AccountInvitation, invitation_id)
                assert inv is not None
                return _to_summary(inv, effective_name)

        return self._provision_external_identity(
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            email=normalized_email,
            display_name=effective_name,
            redirect_to=validated_redirect,
        )

    def _provision_external_identity(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        email: str,
        display_name: str,
        redirect_to: str | None,
    ) -> ManagedInvitationSummary:
        admin_client, _, issuer, verifier_sessions = self._require_activation_runtime()
        new_status: ManagedInvitationStatus
        failure_code: str | None = None
        external_subject: str | None = None

        try:
            ext_user = admin_client.invite_user(
                email=email,
                redirect_to=redirect_to,
                idempotency_key=str(invitation_id),
            )
            new_status = "awaiting_activation"
            external_subject = ext_user.external_user_id
        except SupabaseAdminTimeoutError:
            new_status = "provisioning_indeterminate"
            failure_code = "provider_timeout"
        except SupabaseAdminUnavailableError:
            # 5xx, connection drops, and malformed responses may still have mutated Supabase.
            new_status = "provisioning_indeterminate"
            failure_code = "provider_ambiguous_error"
        except SupabaseAdminConflictError:
            new_status = "failed"
            failure_code = "provider_account_conflict"
        except SupabaseAdminCredentialError:
            new_status = "failed"
            failure_code = "provider_credential_error"
        except SupabaseAdminRateLimitError:
            new_status = "failed"
            failure_code = "provider_rate_limited"

        now = datetime.now(UTC)
        try:
            if external_subject is not None:
                self._record_trusted_provisioning(
                    verifier_sessions,
                    invitation_id=invitation_id,
                    issuer=issuer,
                    external_user_id=external_subject,
                    email=email,
                )
                with self.sessions() as db:
                    self._bind_tenant(db, tenant_id)
                    inv = db.scalar(
                        select(AccountInvitation).where(
                            AccountInvitation.invitation_id == invitation_id
                        )
                    )
                    if inv is None:
                        raise AccessError(404, "not_found", "Invitation not found")
                    return _to_summary(inv, display_name)

            with self.sessions.begin() as db:
                self._bind_tenant(db, tenant_id)
                inv = db.scalar(
                    select(AccountInvitation)
                    .where(AccountInvitation.invitation_id == invitation_id)
                    .with_for_update()
                )
                if inv is None:
                    raise AccessError(404, "not_found", "Invitation not found")
                inv.status = new_status
                inv.failure_code = failure_code
                inv.updated_at = now
                summary = _to_summary(inv, display_name)
        except AccessError:
            raise
        except SQLAlchemyError:
            raise AccessError(
                503,
                "onboarding_persistence_error",
                "Failed to persist invitation provisioning state; reconcile before retrying",
            ) from None

        return summary

    def list_invitations(
        self, db: Session, tenant_id: UUID
    ) -> list[ManagedInvitationSummary]:
        rows = db.execute(
            select(AccountInvitation, User.display_name)
            .join(User, User.user_id == AccountInvitation.user_id)
            .where(AccountInvitation.invited_tenant_id == tenant_id)
            .order_by(AccountInvitation.created_at.desc())
        ).all()
        return [_to_summary(inv, name) for inv, name in rows]

    def revoke_invitation(
        self, db: Session, tenant_id: UUID, invitation_id: UUID
    ) -> ManagedInvitationSummary:
        inv = db.scalar(
            select(AccountInvitation)
            .where(
                AccountInvitation.invitation_id == invitation_id,
                AccountInvitation.invited_tenant_id == tenant_id,
            )
            .with_for_update()
        )
        if inv is None:
            raise AccessError(404, "not_found", "Invitation not found")
        if inv.status in {"accepted", "revoked"}:
            raise AccessError(
                409,
                "invalid_invitation_state",
                f"Cannot revoke an invitation in '{inv.status}' state",
            )
        now = datetime.now(UTC)
        inv.status = "revoked"
        inv.revoked_at = now
        inv.updated_at = now
        if self.verifier_sessions is not None:
            with self.verifier_sessions.begin() as vdb:
                sessions_to_wipe = vdb.scalars(
                    select(ManagedActivationSession).where(
                        ManagedActivationSession.invitation_id == invitation_id,
                        ManagedActivationSession.consumed_at.is_(None),
                    )
                ).all()
                for act_row in sessions_to_wipe:
                    act_row.consumed_at = now
                    act_row.encrypted_token = None
        user = db.get(User, inv.user_id)
        return _to_summary(inv, user.display_name if user else "")

    def reconcile_or_reissue(
        self,
        *,
        tenant_id: UUID,
        invitation_id: UUID,
        redirect_to: str | None = None,
    ) -> ManagedInvitationSummary:
        admin_client, _, issuer, verifier_sessions = self._require_activation_runtime()
        try:
            validated_redirect = _validate_redirect_destination(
                redirect_to, admin_client.settings.redirect_urls
            )
        except ValueError as exc:
            raise AccessError(422, "invalid_redirect", str(exc)) from None

        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(
            seconds=max(30, int(admin_client.settings.request_timeout_seconds * 4))
        )

        record_ext_id: str | None = None
        record_email: str | None = None
        target_email: str | None = None
        display_name = ""

        with self.sessions.begin() as db:
            self._bind_tenant(db, tenant_id)
            inv = db.scalar(
                select(AccountInvitation)
                .where(
                    AccountInvitation.invitation_id == invitation_id,
                    AccountInvitation.invited_tenant_id == tenant_id,
                )
                .with_for_update()
            )
            if inv is None:
                raise AccessError(404, "not_found", "Invitation not found")
            user = db.get(User, inv.user_id)
            display_name = user.display_name if user else ""

            if inv.status == "provisioning":
                if (
                    inv.last_attempt_at is not None
                    and inv.last_attempt_at > stale_cutoff
                ):
                    raise AccessError(
                        409,
                        "invalid_invitation_state",
                        "Provisioning is currently in progress",
                    )
                inv.status = "provisioning_indeterminate"
                if inv.external_user_id is None:
                    inv.failure_code = "stale_provisioning_interrupted"
                    inv.updated_at = now
                    return _to_summary(inv, display_name)

            if inv.status == "provisioning_indeterminate":
                ext_id = inv.external_user_id
                if ext_id is None:
                    raise AccessError(
                        409,
                        "reconciliation_required",
                        "Invitation provisioning outcome is indeterminate; operator reconciliation is required before reissuing",
                    )
                try:
                    ext_user = admin_client.get_user_by_id(ext_id)
                except (
                    SupabaseAdminTimeoutError,
                    SupabaseAdminUnavailableError,
                    SupabaseAdminRateLimitError,
                    SupabaseAdminCredentialError,
                ):
                    raise AccessError(
                        503,
                        "auth_unavailable",
                        "Unable to reconcile external identity right now",
                    ) from None
                if (
                    ext_user is not None
                    and ext_user.email is not None
                    and ext_user.email == inv.invited_email
                ):
                    record_ext_id = ext_id
                    record_email = inv.invited_email
                else:
                    inv.status = "failed"
                    inv.failure_code = "not_provisioned"
                    inv.updated_at = now
                    return _to_summary(inv, display_name)
            else:
                if inv.status not in {"failed", "expired"}:
                    raise AccessError(
                        409,
                        "invalid_invitation_state",
                        f"Cannot reissue an invitation in '{inv.status}' state",
                    )
                if inv.invited_email is None:
                    raise AccessError(
                        409, "invalid_invitation_state", "Invitation is missing email"
                    )
                inv.status = "provisioning"
                inv.failure_code = None
                inv.provisioning_attempts += 1
                inv.last_attempt_at = now
                inv.expires_at = now + timedelta(
                    seconds=self.settings.invitation_ttl_seconds
                )
                inv.updated_at = now
                target_email = inv.invited_email

        if record_ext_id is not None and record_email is not None:
            self._record_trusted_provisioning(
                verifier_sessions,
                invitation_id=invitation_id,
                issuer=issuer,
                external_user_id=record_ext_id,
                email=record_email,
            )
            with self.sessions() as db:
                self._bind_tenant(db, tenant_id)
                updated_inv = db.get(AccountInvitation, invitation_id)
                assert updated_inv is not None
                return _to_summary(updated_inv, display_name)

        assert target_email is not None
        return self._provision_external_identity(
            tenant_id=tenant_id,
            invitation_id=invitation_id,
            email=target_email,
            display_name=display_name,
            redirect_to=validated_redirect,
        )

    def verify_activation_token(self, token_hash: str) -> ActivationVerifyResponse:
        admin_client, jwt_verifier, issuer, verifier_sessions = (
            self._require_activation_runtime()
        )
        try:
            otp = admin_client.verify_invitation_token_hash(
                token_hash=token_hash, jwt_verifier=jwt_verifier
            )
        except SupabaseTokenRejectedError:
            raise AccessError(
                401,
                "invalid_activation_token",
                "Invalid or expired activation token",
            ) from None
        except SupabaseAdminRateLimitError:
            raise AccessError(
                429, "rate_limited", "Too many activation attempts"
            ) from None
        except (SupabaseAdminTimeoutError, SupabaseAdminUnavailableError):
            raise AccessError(
                503, "auth_unavailable", "Authentication provider unavailable"
            ) from None

        now = datetime.now(UTC)
        jti = secrets.token_urlsafe(32)
        fernet = _activation_fernet(self.settings.signing_key)
        encrypted_tok = fernet.encrypt(
            otp.access_token.get_secret_value().encode("utf-8")
        ).decode("ascii")

        with verifier_sessions.begin() as db:
            self._cleanup_expired_activation_sessions(db, now)
            db.execute(
                text("SELECT set_config('viora.external_subject', :sub, true)"),
                {"sub": otp.external_subject},
            )
            row = db.execute(
                select(AccountInvitation, ManagedInvitationProvision)
                .join(
                    ManagedInvitationProvision,
                    ManagedInvitationProvision.invitation_id == AccountInvitation.invitation_id,
                )
                .where(
                    AccountInvitation.provider == SUPABASE_PROVIDER,
                    AccountInvitation.issuer == issuer,
                    AccountInvitation.external_user_id == otp.external_subject,
                )
            ).first()
            inv = row[0] if row is not None else None
            prov = row[1] if row is not None else None
            if (
                inv is None
                or prov is None
                or inv.purpose != "activation"
                or inv.status != "awaiting_activation"
                or inv.revoked_at is not None
                or inv.accepted_at is not None
                or inv.expires_at <= now
                or inv.invited_email is None
                or inv.invited_tenant_id is None
                or prov.tenant_id != inv.invited_tenant_id
                or prov.user_id != inv.user_id
                or prov.email != inv.invited_email
                or prov.provider != SUPABASE_PROVIDER
                or prov.issuer != issuer
                or prov.external_user_id != otp.external_subject
                or (otp.email is not None and inv.invited_email != otp.email)
            ):
                raise AccessError(
                    401,
                    "invalid_activation_token",
                    "Invalid or expired activation token",
                )
            invitation_id = inv.invitation_id
            invited_email = inv.invited_email

            db.add(
                ManagedActivationSession(
                    jti_hash=_hash_jti(jti),
                    invitation_id=invitation_id,
                    external_subject=otp.external_subject,
                    email=invited_email,
                    provider=SUPABASE_PROVIDER,
                    issuer=issuer,
                    encrypted_token=encrypted_tok,
                    password_attempted_at=None,
                    password_set=False,
                    created_at=now,
                    expires_at=now + timedelta(seconds=ACTIVATION_TTL_SECONDS),
                )
            )

        token = jwt.encode(
            {
                "jti": jti,
                "iid": str(invitation_id),
                "sub": otp.external_subject,
                "iss": self.settings.issuer,
                "aud": ACTIVATION_AUDIENCE,
                "iat": now,
                "exp": now + timedelta(seconds=ACTIVATION_TTL_SECONDS),
            },
            self.settings.signing_key.get_secret_value(),
            algorithm="HS256",
        )
        return ActivationVerifyResponse(
            activation_token=token, expires_in=ACTIVATION_TTL_SECONDS
        )

    def complete_activation(
        self, activation_token: str, new_password: SecretStr
    ) -> UUID:
        admin_client, _, _, verifier_sessions = self._require_activation_runtime()
        raw_pw = new_password.get_secret_value()
        if not MIN_PASSWORD_LENGTH <= len(raw_pw) <= MAX_PASSWORD_LENGTH:
            raise AccessError(
                422,
                "invalid_password",
                f"Password must contain {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters",
            )

        try:
            claims = cast(
                dict[str, object],
                jwt.decode(
                    activation_token,
                    self.settings.signing_key.get_secret_value(),
                    algorithms=["HS256"],
                    issuer=self.settings.issuer,
                    audience=ACTIVATION_AUDIENCE,
                    options={
                        "require": ["jti", "iid", "sub", "iss", "aud", "iat", "exp"],
                        "strict_aud": True,
                    },
                ),
            )
            jti = claims["jti"]
            iid_raw = claims["iid"]
            sub = claims["sub"]
            if (
                not isinstance(jti, str)
                or not isinstance(iid_raw, str)
                or not isinstance(sub, str)
            ):
                raise TypeError("Invalid claim types")
            iid = UUID(iid_raw)
        except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
            raise AccessError(
                401,
                "invalid_activation_token",
                "Invalid or expired activation token",
            ) from None

        jti_digest = _hash_jti(jti)
        now = datetime.now(UTC)
        fernet = _activation_fernet(self.settings.signing_key)

        # Phase 1: check and mark password_attempted_at BEFORE calling Supabase PUT /user,
        # without holding DB locks across the HTTP call.
        with verifier_sessions.begin() as db:
            self._cleanup_expired_activation_sessions(db, now)
            session_row = db.scalar(
                select(ManagedActivationSession)
                .where(ManagedActivationSession.jti_hash == jti_digest)
                .with_for_update()
            )
            if (
                session_row is None
                or session_row.consumed_at is not None
                or session_row.expires_at <= now
                or session_row.invitation_id != iid
                or session_row.external_subject != sub
            ):
                raise AccessError(
                    401,
                    "invalid_activation_token",
                    "Invalid or expired activation token",
                )
            already_set = session_row.password_set
            encrypted_tok = session_row.encrypted_token
            had_password_attempt = session_row.password_attempted_at is not None
            session_email = session_row.email
            if not already_set:
                if not encrypted_tok:
                    raise AccessError(
                        401,
                        "invalid_activation_token",
                        "Invalid or expired activation token",
                    )
                session_row.password_attempted_at = now

        if not already_set:
            assert encrypted_tok is not None
            try:
                raw_access_token = fernet.decrypt(encrypted_tok.encode("ascii")).decode(
                    "utf-8"
                )
            except InvalidToken:
                raise AccessError(
                    401,
                    "invalid_activation_token",
                    "Invalid or expired activation token",
                ) from None

            try:
                admin_client.set_user_password(
                    access_token=SecretStr(raw_access_token), password=new_password
                )
            except SupabaseSamePasswordError as exc:
                # Crash recovery guard: only treat 422 same_password as idempotent completion
                # if THIS activation session already recorded password_attempted_at AND provider confirms user.
                recovered = False
                if had_password_attempt:
                    try:
                        ext_user = admin_client.get_user_by_id(sub)
                        recovered = (
                            ext_user is not None and ext_user.email == session_email
                        )
                    except (
                        SupabaseAdminTimeoutError,
                        SupabaseAdminUnavailableError,
                        SupabaseAdminRateLimitError,
                        SupabaseAdminCredentialError,
                    ):
                        raise AccessError(
                            503,
                            "auth_unavailable",
                            "Authentication provider unavailable",
                        ) from None
                if not recovered:
                    raise AccessError(422, "invalid_password", str(exc)) from None
            except SupabaseTokenRejectedError as exc:
                if not had_password_attempt:
                    with verifier_sessions.begin() as db:
                        locked = db.scalar(
                            select(ManagedActivationSession)
                            .where(ManagedActivationSession.jti_hash == jti_digest)
                            .with_for_update()
                        )
                        if locked is not None and not locked.password_set:
                            locked.password_attempted_at = None
                raise AccessError(422, "invalid_password", str(exc)) from None
            except SupabaseAdminRateLimitError:
                raise AccessError(
                    429, "rate_limited", "Too many password setup attempts"
                ) from None
            except (SupabaseAdminTimeoutError, SupabaseAdminUnavailableError):
                raise AccessError(
                    503, "auth_unavailable", "Authentication provider unavailable"
                ) from None

            # Wipe encrypted Supabase token immediately after password establishment;
            # password_set=True allows safe crash recovery on any worker without re-calling Supabase.
            with verifier_sessions.begin() as db:
                locked = db.scalar(
                    select(ManagedActivationSession)
                    .where(ManagedActivationSession.jti_hash == jti_digest)
                    .with_for_update()
                )
                if (
                    locked is None
                    or locked.consumed_at is not None
                    or locked.expires_at <= datetime.now(UTC)
                ):
                    raise AccessError(
                        401,
                        "invalid_activation_token",
                        "Invalid or expired activation token",
                    )
                locked.password_set = True
                locked.encrypted_token = None

        # Phase 2: serialize concurrent completion via FOR UPDATE on managed_activation_sessions,
        # then execute the tightly-scoped finalization function as the dedicated verifier role.
        with verifier_sessions.begin() as db:
            locked = db.scalar(
                select(ManagedActivationSession)
                .where(ManagedActivationSession.jti_hash == jti_digest)
                .with_for_update()
            )
            if (
                locked is None
                or locked.consumed_at is not None
                or locked.expires_at <= datetime.now(UTC)
                or locked.invitation_id != iid
                or locked.external_subject != sub
            ):
                raise AccessError(
                    401,
                    "invalid_activation_token",
                    "Invalid or expired activation token",
                )
            try:
                user_id = db.scalar(
                    text(
                        "SELECT finalize_managed_invitation_activation(:iid, :provider, :issuer, :sub, :email)"
                    ),
                    {
                        "iid": locked.invitation_id,
                        "provider": locked.provider,
                        "issuer": locked.issuer,
                        "sub": locked.external_subject,
                        "email": locked.email,
                    },
                )
            except IntegrityError:
                raise AccessError(
                    409,
                    "identity_conflict",
                    "External identity conflicts with an existing account",
                ) from None
            except DBAPIError as exc:
                if (
                    "P0001" in str(exc)
                    or "Invitation" in str(exc)
                    or "Membership" in str(exc)
                    or "Target user" in str(exc)
                ):
                    raise AccessError(
                        409,
                        "invalid_invitation_state",
                        "Invitation is no longer eligible for activation",
                    ) from None
                raise

            if user_id is None:
                raise AccessError(
                    409,
                    "invalid_invitation_state",
                    "Invitation is no longer eligible for activation",
                )
            locked.consumed_at = datetime.now(UTC)
            locked.encrypted_token = None

        return UUID(str(user_id))
