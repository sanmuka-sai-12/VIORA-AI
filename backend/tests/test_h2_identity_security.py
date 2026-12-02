"""Security regressions that require no application database or external service."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session
from viora.http import Correlation, configure_errors
from viora.identity.auth import AuthFailure, AuthService, Passwords
from viora.identity.models import (
    AccountInvitation,
    MembershipRecord,
    PasswordCredential,
    User,
    VerifiedIdentityAttribute,
)
from viora.identity.repository import SqlMembershipRepository
from viora.identity.schemas import AccountStatus, MembershipStatus, MemberSummary


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("password", [None, SecretStr("administrator-password")])
def test_onboarding_never_confers_consent_or_email_ownership(
    existing: bool, password: SecretStr | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, uid = uuid4(), uuid4()
    db = MagicMock(spec=Session)
    user = User(user_id=uid, display_name="Existing", status=AccountStatus.active)
    db.scalar.side_effect = [uid, user, None] if existing else [None]
    repo = SqlMembershipRepository(db)
    monkeypatch.setattr(
        repo,
        "_member_summary",
        lambda *_: MemberSummary(
            tenant_id=tenant,
            user_id=uid,
            display_name="Member",
            account_status=AccountStatus.active,
            status=MembershipStatus.invited,
            roles=(),
        ),
    )
    result = repo.onboard_member(
        tenant,
        email="person@example.test",
        display_name="Member",
        initial_password=password,
    )
    added = [call.args[0] for call in db.add.call_args_list]
    membership = next(row for row in added if isinstance(row, MembershipRecord))
    assert membership.status == MembershipStatus.invited
    assert not any(
        isinstance(row, (VerifiedIdentityAttribute, PasswordCredential))
        for row in added
    )
    assert result.invite_token


def test_activation_cannot_overwrite_existing_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uid = uuid4()
    db = MagicMock(spec=Session)
    invite = AccountInvitation(
        user_id=uid,
        invited_tenant_id=None,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.scalar.return_value = invite
    credential = PasswordCredential(user_id=uid, password_hash="original-hash")
    db.get.return_value = credential
    service = object.__new__(AuthService)
    service.sessions = MagicMock()
    service.sessions.begin.return_value.__enter__.return_value = db
    service.passwords = Passwords()
    from viora.identity.providers import LocalAuthProvider

    service.provider = LocalAuthProvider(service.passwords)
    monkeypatch.setattr(
        service, "_lock_user", lambda *_: User(user_id=uid, status=AccountStatus.active)
    )
    with pytest.raises(AuthFailure):
        service.accept_invite("x" * 43, SecretStr("replacement-password"))
    assert credential.password_hash == "original-hash"


def test_onboarding_responses_are_no_store_and_exception_logs_exclude_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = FastAPI()
    configure_errors(app)
    app.add_middleware(Correlation)
    token = "invitation-secret-not-for-logs"

    @app.post("/api/v1/tenants/test/memberships/onboard")
    def onboard() -> dict[str, str]:
        return {"invite_token": token}

    @app.post("/api/v1/auth/accept-invite")
    def redeem() -> None:
        raise RuntimeError(token)

    with TestClient(app) as client:
        response = client.post("/api/v1/tenants/test/memberships/onboard")
        assert response.headers.get("cache-control") == "no-store"
        response = client.post("/api/v1/auth/accept-invite", json={"token": token})
        assert response.status_code == 500
        assert response.headers.get("cache-control") == "no-store"
    assert token not in caplog.text
