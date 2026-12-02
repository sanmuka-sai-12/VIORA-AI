"""Credential-provider boundary; external claims never provision or link accounts.

Only trusted server composition supplies a provider/verifier. HTTP clients cannot
select one. External verifiers must authenticate credentials and validate their
issuer before returning an identity; this module does not parse untrusted tokens.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    ExternalIdentityMapping,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from .schemas import AccountStatus, IdentityAttributeKind


class AuthProviderUnavailable(Exception):
    """Raised when an external authentication provider cannot be reached or is malformed."""

    def __init__(self, message: str = "Authentication provider unavailable") -> None:
        super().__init__(message)


class AuthProvider(Protocol):
    def authenticate(
        self,
        db: Session,
        kind: IdentityAttributeKind,
        identifier: str,
        password: SecretStr,
    ) -> UUID | None:
        """Resolve an authenticated internal user; rejection never selects another provider."""
        ...


class PasswordVerifier(Protocol):
    def verify(self, password: SecretStr, encoded: str | None) -> bool: ...
    def rehash(self, password: SecretStr, encoded: str) -> str | None: ...


@dataclass(frozen=True)
class LocalAuthProvider:
    passwords: PasswordVerifier

    def authenticate(
        self,
        db: Session,
        kind: IdentityAttributeKind,
        identifier: str,
        password: SecretStr,
    ) -> UUID | None:
        """Preserve local normalization, dummy verification, locking and rehash behavior."""
        normalized = (
            identifier.strip().lower()
            if kind == IdentityAttributeKind.email
            else identifier.strip()
        )
        actor_id = db.scalar(
            select(VerifiedIdentityAttribute.user_id).where(
                VerifiedIdentityAttribute.kind == kind.value,
                VerifiedIdentityAttribute.normalized_value == normalized,
            )
        )
        user = (
            db.scalar(select(User).where(User.user_id == actor_id).with_for_update())
            if actor_id
            else None
        )
        credential = db.get(PasswordCredential, actor_id) if user else None
        matched = self.passwords.verify(
            password, credential.password_hash if credential else None
        )
        if not matched or user is None or user.status != AccountStatus.active:
            return None
        if credential is not None:
            upgraded = self.passwords.rehash(password, credential.password_hash)
            if upgraded is not None:
                credential.password_hash = upgraded
        return user.user_id


@dataclass(frozen=True)
class ExternalIdentity:
    """Verified opaque subject; deliberately carries no email, tenant or role claims."""

    provider: str
    issuer: str
    subject: str


class ExternalIdentityVerifier(Protocol):
    def authenticate(
        self, kind: IdentityAttributeKind, identifier: str, password: SecretStr
    ) -> ExternalIdentity | None:
        """Authenticate externally; return None on rejection, propagate operational errors."""
        ...


@dataclass(frozen=True)
class ExternalAuthProvider:
    """Resolve only preapproved mappings for one exact, server-pinned authority."""

    provider: str
    issuer: str
    verifier: ExternalIdentityVerifier

    def __post_init__(self) -> None:
        if not self.provider.strip() or not self.issuer.strip():
            raise ValueError("External provider and issuer must be explicit")

    def authenticate(
        self,
        db: Session,
        kind: IdentityAttributeKind,
        identifier: str,
        password: SecretStr,
    ) -> UUID | None:
        identity = self.verifier.authenticate(kind, identifier, password)
        if (
            identity is None
            or identity.provider != self.provider
            or identity.issuer != self.issuer
            or not identity.subject.strip()
        ):
            return None
        return db.scalar(
            select(ExternalIdentityMapping.user_id).where(
                ExternalIdentityMapping.provider == self.provider,
                ExternalIdentityMapping.issuer == self.issuer,
                ExternalIdentityMapping.external_subject == identity.subject,
            )
        )
