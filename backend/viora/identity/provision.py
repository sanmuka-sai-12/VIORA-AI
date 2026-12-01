"""Controlled development and test account provisioning (no public signup)."""

import argparse
import getpass
import hashlib
import os
import secrets
import sys
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings
from ..db import Database
from .auth import Passwords
from .models import (
    AccountInvitation,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from .schemas import AccountStatus, IdentityAttributeKind, UserSummary


def provision_account(
    sessions: sessionmaker[Session],
    *,
    email: str,
    display_name: str,
    password: SecretStr,
    status: AccountStatus = AccountStatus.active,
    user_id: UUID | None = None,
) -> UserSummary:
    """Create a user, verified email identifier, and Argon2id password credential."""
    normalized_email = email.strip().lower()
    cleaned_name = display_name.strip()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("A valid email address is required")
    if not cleaned_name:
        raise ValueError("A non-empty display name is required")
    encoded_password = Passwords().hash(password)
    uid = user_id or uuid4()
    now = datetime.now(UTC)
    with sessions.begin() as db:
        db.add(User(user_id=uid, display_name=cleaned_name, status=status))
        db.flush()
        db.add(
            VerifiedIdentityAttribute(
                user_id=uid,
                kind=IdentityAttributeKind.email.value,
                normalized_value=normalized_email,
                verified_at=now,
            )
        )
        db.add(PasswordCredential(user_id=uid, password_hash=encoded_password))
    return UserSummary(user_id=uid, display_name=cleaned_name, status=status)


def verify_invited_email(
    sessions: sessionmaker[Session],
    *,
    tenant_id: UUID,
    user_id: UUID,
    email: str,
) -> SecretStr:
    """Trusted operator boundary AFTER independent mailbox ownership verification.

    Never expose via institution-admin HTTP APIs or call on possession of an
    invitation token alone. Requires owner credentials: the runtime role cannot
    insert verified identities or update account status. No password is issued.
    """
    normalized = email.strip().lower()
    activation_token = secrets.token_urlsafe(32)
    with sessions.begin() as db:
        db.execute(
            text("SELECT set_config('viora.tenant_id', :tenant, true)"),
            {"tenant": str(tenant_id)},
        )
        user = db.scalar(select(User).where(User.user_id == user_id).with_for_update())
        if user is None or db.get(PasswordCredential, user_id) is not None:
            raise ValueError("Only an unactivated invited account can be verified")
        current_digest = db.scalar(
            select(AccountInvitation.token_hash).where(
                AccountInvitation.user_id == user_id,
                AccountInvitation.invited_tenant_id == tenant_id,
                AccountInvitation.accepted_at.is_(None),
            )
        )
        if current_digest is None:
            raise ValueError("No live activation invitation matches this email claim")
        db.execute(
            text("SELECT set_config('viora.invitation_hash', :digest, true)"),
            {"digest": current_digest},
        )
        invite = db.scalar(
            select(AccountInvitation)
            .where(
                AccountInvitation.user_id == user_id,
                AccountInvitation.invited_tenant_id == tenant_id,
                or_(
                    AccountInvitation.purpose == "activation",
                    AccountInvitation.purpose.is_(None),
                ),
                AccountInvitation.accepted_at.is_(None),
                AccountInvitation.expires_at > datetime.now(UTC),
            )
            .with_for_update()
        )
        if invite is None or (
            invite.invited_email is not None and invite.invited_email != normalized
        ):
            raise ValueError("No live activation invitation matches this email claim")
        existing_email = db.scalar(
            select(VerifiedIdentityAttribute)
            .where(
                VerifiedIdentityAttribute.user_id == user_id,
                VerifiedIdentityAttribute.kind == IdentityAttributeKind.email.value,
            )
            .with_for_update()
        )
        now = datetime.now(UTC)
        if existing_email is not None:
            if existing_email.normalized_value != normalized:
                raise ValueError("Verified mailbox does not match the invited account")
            existing_email.verified_at = now
        else:
            db.add(
                VerifiedIdentityAttribute(
                    user_id=user_id,
                    kind=IdentityAttributeKind.email.value,
                    normalized_value=normalized,
                    verified_at=now,
                )
            )
        invite.purpose = "activation"
        invite.invited_email = normalized
        invite.token_hash = hashlib.sha256(activation_token.encode("utf-8")).hexdigest()
        user.status = AccountStatus.active
    return SecretStr(activation_token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision a local development or test VIORA-AI user account."
    )
    parser.add_argument("--email", required=True, help="Verified login email")
    parser.add_argument("--display-name", required=True, help="Account display name")
    parser.add_argument(
        "--status",
        choices=[s.value for s in AccountStatus],
        default=AccountStatus.active.value,
        help="Initial account status (default: active)",
    )
    parser.add_argument(
        "--password-env",
        default="VIORA_PROVISION_PASSWORD",
        help="Environment variable holding the initial password (prompts if unset)",
    )
    args = parser.parse_args(argv)

    settings = Settings.load()
    if settings.environment == "production":
        print(
            "Refusing to run development provisioning CLI in production.",
            file=sys.stderr,
        )
        return 1

    raw_password = os.environ.get(args.password_env)
    if not raw_password:
        raw_password = getpass.getpass("Password (12-1024 chars): ")

    admin_url = os.environ.get("MIGRATION_DATABASE_URL")
    db_settings = (
        settings.model_copy(update={"database_url": SecretStr(admin_url)})
        if admin_url
        else settings
    )
    db = Database(db_settings)
    try:
        summary = provision_account(
            db.sessions,
            email=args.email,
            display_name=args.display_name,
            password=SecretStr(raw_password),
            status=AccountStatus(args.status),
        )
        print(
            f"Provisioned {summary.status.value} user {summary.user_id} ({summary.display_name})"
        )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
