"""Test-only bootstrap for pre-H2 integration scenarios that need active fixtures."""

from datetime import UTC, datetime

from pydantic import SecretStr
from sqlalchemy import select
from viora.identity.auth import AuthService
from viora.identity.models import (
    AccountInvitation,
    MembershipRecord,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.schemas import AccountStatus, MembershipStatus


def activate_onboarded_fixture(
    auth: AuthService, email: str, password: SecretStr
) -> None:
    """Activate only a test-created pending account using owner-backed sessions."""
    normalized = email.strip().lower()
    with auth.sessions.begin() as db:
        invite = db.scalar(
            select(AccountInvitation)
            .where(
                AccountInvitation.invited_email == normalized,
                AccountInvitation.purpose == "activation",
                AccountInvitation.accepted_at.is_(None),
            )
            .with_for_update()
        )
        if invite is None:
            raise AssertionError(f"No pending activation fixture for {normalized}")
        user = db.scalar(
            select(User).where(User.user_id == invite.user_id).with_for_update()
        )
        membership = db.scalar(
            select(MembershipRecord)
            .where(
                MembershipRecord.tenant_id == invite.invited_tenant_id,
                MembershipRecord.user_id == invite.user_id,
            )
            .with_for_update()
        )
        if user is None or membership is None:
            raise AssertionError("Incomplete pending-account fixture")
        db.add(
            VerifiedIdentityAttribute(
                user_id=user.user_id,
                kind="email",
                normalized_value=normalized,
                verified_at=datetime.now(UTC),
            )
        )
        db.add(
            PasswordCredential(
                user_id=user.user_id,
                password_hash=auth.passwords.hash(password),
            )
        )
        user.status = AccountStatus.active
        membership.status = MembershipStatus.active
        membership.consent_required = False
        invite.accepted_at = datetime.now(UTC)
