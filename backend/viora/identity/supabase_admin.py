"""Narrowly scoped administrative Supabase adapter for managed onboarding."""

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from ..config import SupabaseAdminSettings
from .models import EXTERNAL_SUBJECT_LENGTH
from .supabase import (
    ResponseTooLargeError,
    SupabaseJwtVerifier,
    read_bounded_response,
)

MAX_ADMIN_RESPONSE_BYTES = 64 * 1024
MAX_REDIRECT_URL_LENGTH = 512


def _is_same_password_response(raw_body: bytes) -> bool:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    for key in ("error_code", "code"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip().lower() == "same_password":
            return True
    return False


class SupabaseAdminError(Exception):
    """Base error for administrative Supabase operations; never carries secrets."""


class SupabaseAdminCredentialError(SupabaseAdminError):
    """Raised when administrative Supabase credentials are missing or rejected."""


class SupabaseAdminRateLimitError(SupabaseAdminError):
    """Raised when Supabase rate-limits an administrative or verification request."""


class SupabaseAdminConflictError(SupabaseAdminError):
    """Raised when Supabase reports an existing conflicting external account."""


class SupabaseAdminTimeoutError(SupabaseAdminError):
    """Raised when a provisioning request times out with an unknown outcome."""


class SupabaseAdminUnavailableError(SupabaseAdminError):
    """Raised when Supabase cannot be reached or returns a malformed/5xx response."""


class SupabaseTokenRejectedError(SupabaseAdminError):
    """Raised when an invitation token_hash, activation session, or password is rejected."""


class SupabaseSamePasswordError(SupabaseTokenRejectedError):
    """Raised when Supabase reports 422 same_password on password update."""


@dataclass(frozen=True)
class SupabaseAdminUser:
    external_user_id: str
    email: str | None = None
    invited_at: str | None = None
    email_confirmed_at: str | None = None


@dataclass(frozen=True)
class SupabaseOtpSession:
    external_subject: str
    email: str | None
    access_token: SecretStr = field(repr=False)


def _validate_redirect_destination(
    redirect_to: str | None, allowed_urls: tuple[str, ...]
) -> str | None:
    if redirect_to is None:
        return None
    cleaned = redirect_to.strip()
    if not cleaned or len(cleaned) > MAX_REDIRECT_URL_LENGTH:
        raise ValueError("Invalid redirect destination")
    parts = urlsplit(cleaned)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.fragment
    ):
        raise ValueError("Invalid redirect destination")
    if not allowed_urls:
        raise ValueError("No trusted redirect destinations are configured")
    for allowed in allowed_urls:
        allowed_parts = urlsplit(allowed)
        if (
            parts.scheme == allowed_parts.scheme
            and parts.netloc == allowed_parts.netloc
            and (
                allowed_parts.path in {"", "/"}
                or parts.path == allowed_parts.path
                or parts.path.startswith(allowed_parts.path.rstrip("/") + "/")
            )
        ):
            return cleaned
    raise ValueError("Redirect destination is not in the trusted allowlist")


@dataclass(frozen=True)
class SupabaseAdminClient:
    """Server-only Supabase Auth admin client using the privileged secret key."""

    settings: SupabaseAdminSettings
    anon_key: SecretStr = field(repr=False)
    http_client: httpx.Client = field(repr=False)

    @classmethod
    def from_settings(
        cls,
        settings: SupabaseAdminSettings,
        *,
        anon_key: SecretStr,
        http_client: httpx.Client | None = None,
    ) -> "SupabaseAdminClient":
        client = http_client or httpx.Client(
            timeout=settings.request_timeout_seconds, follow_redirects=False
        )
        return cls(settings=settings, anon_key=anon_key, http_client=client)

    def _admin_headers(self, *, idempotency_key: str | None = None) -> dict[str, str]:
        secret = self.settings.secret_key.get_secret_value().strip()
        headers = {
            "apikey": secret,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        # Modern sb_secret_ keys are opaque API keys, never JWTs; only send
        # Authorization: Bearer for legacy service_role JWTs.
        if not secret.startswith("sb_secret_") and secret.count(".") == 2:
            headers["Authorization"] = f"Bearer {secret}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _parse_user_payload(self, data: Any) -> SupabaseAdminUser:
        if not isinstance(data, dict):
            raise SupabaseAdminUnavailableError("Malformed Supabase user payload")
        raw_id = data.get("id")
        if (
            not isinstance(raw_id, str)
            or not raw_id.strip()
            or len(raw_id) > EXTERNAL_SUBJECT_LENGTH
        ):
            raise SupabaseAdminUnavailableError("Malformed Supabase user identifier")
        try:
            UUID(raw_id)
        except ValueError:
            raise SupabaseAdminUnavailableError(
                "Malformed Supabase user identifier"
            ) from None
        email = data.get("email")
        invited_at = data.get("invited_at")
        confirmed_at = data.get("email_confirmed_at")
        return SupabaseAdminUser(
            external_user_id=raw_id,
            email=(
                email.strip().lower()
                if isinstance(email, str) and email.strip()
                else None
            ),
            invited_at=invited_at if isinstance(invited_at, str) else None,
            email_confirmed_at=confirmed_at if isinstance(confirmed_at, str) else None,
        )

    def invite_user(
        self,
        *,
        email: str,
        redirect_to: str | None = None,
        idempotency_key: str | None = None,
    ) -> SupabaseAdminUser:
        validated_redirect = _validate_redirect_destination(
            redirect_to, self.settings.redirect_urls
        )
        payload: dict[str, Any] = {"email": email.strip().lower()}
        params: dict[str, str] | None = (
            {"redirect_to": validated_redirect}
            if validated_redirect is not None
            else None
        )

        try:
            status_code, raw_body = read_bounded_response(
                self.http_client,
                "POST",
                f"{self.settings.url}/auth/v1/invite",
                max_bytes=MAX_ADMIN_RESPONSE_BYTES,
                headers=self._admin_headers(idempotency_key=idempotency_key),
                json_body=payload,
                params=params,
                timeout=self.settings.request_timeout_seconds,
            )
        except ResponseTooLargeError:
            raise SupabaseAdminUnavailableError(
                "Supabase invitation response exceeded size limit"
            ) from None
        except httpx.TimeoutException:
            raise SupabaseAdminTimeoutError(
                "Supabase invitation request timed out with unknown outcome"
            ) from None
        except httpx.HTTPError:
            raise SupabaseAdminUnavailableError(
                "Supabase invitation request failed"
            ) from None

        if status_code in {401, 403}:
            raise SupabaseAdminCredentialError(
                "Supabase administrative credentials were rejected"
            )
        if status_code in {409, 422}:
            raise SupabaseAdminConflictError(
                "External provider reported an existing or conflicting account"
            )
        if status_code == 429:
            raise SupabaseAdminRateLimitError(
                "Supabase invitation endpoint rate-limited the request"
            )
        if status_code not in {200, 201}:
            raise SupabaseAdminUnavailableError(
                "Supabase invitation endpoint returned an error"
            )

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SupabaseAdminUnavailableError(
                "Supabase invitation response was malformed"
            ) from None
        return self._parse_user_payload(data)

    def get_user_by_id(self, external_user_id: str) -> SupabaseAdminUser | None:
        try:
            UUID(external_user_id)
        except ValueError:
            return None

        try:
            status_code, raw_body = read_bounded_response(
                self.http_client,
                "GET",
                f"{self.settings.url}/auth/v1/admin/users/{external_user_id}",
                max_bytes=MAX_ADMIN_RESPONSE_BYTES,
                headers=self._admin_headers(),
                timeout=self.settings.request_timeout_seconds,
            )
        except ResponseTooLargeError:
            raise SupabaseAdminUnavailableError(
                "Supabase user lookup response exceeded size limit"
            ) from None
        except httpx.TimeoutException:
            raise SupabaseAdminTimeoutError("Supabase user lookup timed out") from None
        except httpx.HTTPError:
            raise SupabaseAdminUnavailableError("Supabase user lookup failed") from None

        if status_code == 404:
            return None
        if status_code in {401, 403}:
            raise SupabaseAdminCredentialError(
                "Supabase administrative credentials were rejected"
            )
        if status_code == 429:
            raise SupabaseAdminRateLimitError("Supabase user lookup was rate-limited")
        if status_code != 200:
            raise SupabaseAdminUnavailableError(
                "Supabase user lookup returned an error"
            )

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SupabaseAdminUnavailableError(
                "Supabase user lookup response was malformed"
            ) from None
        return self._parse_user_payload(data)

    def verify_invitation_token_hash(
        self,
        *,
        token_hash: str,
        jwt_verifier: SupabaseJwtVerifier,
    ) -> SupabaseOtpSession:
        cleaned = token_hash.strip()
        if not cleaned or len(cleaned) > 512:
            raise SupabaseTokenRejectedError("Invalid invitation verification token")

        try:
            status_code, raw_body = read_bounded_response(
                self.http_client,
                "POST",
                f"{self.settings.url}/auth/v1/verify",
                max_bytes=MAX_ADMIN_RESPONSE_BYTES,
                headers={
                    "apikey": self.anon_key.get_secret_value(),
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json_body={"token_hash": cleaned, "type": "invite"},
                timeout=self.settings.request_timeout_seconds,
            )
        except ResponseTooLargeError:
            raise SupabaseAdminUnavailableError(
                "Supabase verification response exceeded size limit"
            ) from None
        except httpx.TimeoutException:
            raise SupabaseAdminTimeoutError(
                "Supabase token verification timed out"
            ) from None
        except httpx.HTTPError:
            raise SupabaseAdminUnavailableError(
                "Supabase token verification failed"
            ) from None

        if status_code in {400, 401, 403, 422}:
            raise SupabaseTokenRejectedError(
                "Invalid or expired invitation verification token"
            )
        if status_code == 429:
            raise SupabaseAdminRateLimitError(
                "Supabase verification endpoint rate-limited the request"
            )
        if status_code != 200:
            raise SupabaseAdminUnavailableError(
                "Supabase verification endpoint returned an error"
            )

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SupabaseAdminUnavailableError(
                "Supabase verification response was malformed"
            ) from None

        if not isinstance(data, dict):
            raise SupabaseAdminUnavailableError(
                "Supabase verification response was malformed"
            )

        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise SupabaseTokenRejectedError(
                "Invitation verification did not produce a valid session"
            )

        identity = jwt_verifier.verify(access_token)
        if identity is None:
            raise SupabaseTokenRejectedError(
                "Invitation verification token failed signature or claim checks"
            )

        user_obj = data.get("user")
        email: str | None = None
        if isinstance(user_obj, dict):
            raw_email = user_obj.get("email")
            if isinstance(raw_email, str) and raw_email.strip():
                email = raw_email.strip().lower()

        return SupabaseOtpSession(
            external_subject=identity.subject,
            email=email,
            access_token=SecretStr(access_token),
        )

    def set_user_password(
        self, *, access_token: SecretStr, password: SecretStr
    ) -> None:
        raw_pw = password.get_secret_value()
        if not raw_pw:
            raise SupabaseTokenRejectedError("Password must not be empty")

        try:
            status_code, raw_body = read_bounded_response(
                self.http_client,
                "PUT",
                f"{self.settings.url}/auth/v1/user",
                max_bytes=MAX_ADMIN_RESPONSE_BYTES,
                headers={
                    "apikey": self.anon_key.get_secret_value(),
                    "Authorization": f"Bearer {access_token.get_secret_value()}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json_body={"password": raw_pw},
                timeout=self.settings.request_timeout_seconds,
            )
        except ResponseTooLargeError:
            raise SupabaseAdminUnavailableError(
                "Supabase password update response exceeded size limit"
            ) from None
        except httpx.TimeoutException:
            raise SupabaseAdminTimeoutError(
                "Supabase password update timed out"
            ) from None
        except httpx.HTTPError:
            raise SupabaseAdminUnavailableError(
                "Supabase password update failed"
            ) from None

        if status_code in {400, 422}:
            if _is_same_password_response(raw_body):
                raise SupabaseSamePasswordError(
                    "New password matches the current provider password"
                )
            raise SupabaseTokenRejectedError("Password does not meet provider policy")
        if status_code in {401, 403}:
            raise SupabaseTokenRejectedError("Activation session is invalid or expired")
        if status_code == 429:
            raise SupabaseAdminRateLimitError(
                "Supabase password update was rate-limited"
            )
        if status_code != 200:
            raise SupabaseAdminUnavailableError(
                "Supabase password update returned an error"
            )
