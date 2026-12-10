"""Supabase Auth credential verification and strict asymmetric JWKS validation."""

import json
import math
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
import jwt
from pydantic import SecretStr

from ..config import SupabaseAuthSettings
from .models import EXTERNAL_SUBJECT_LENGTH
from .providers import AuthProviderUnavailable, ExternalAuthProvider, ExternalIdentity
from .schemas import IdentityAttributeKind

SUPABASE_PROVIDER = "supabase"
ALLOWED_ALGORITHMS = frozenset({"ES256", "RS256"})
MAX_ACCESS_TOKEN_LENGTH = 4096
MAX_IDENTIFIER_LENGTH = 320
MAX_PASSWORD_LENGTH = 1024
MAX_KID_LENGTH = 256
MAX_JWKS_BYTES = 64 * 1024
MAX_TOKEN_RESPONSE_BYTES = 64 * 1024
JWT_CLOCK_SKEW_LEEWAY_SECONDS = 5


class ResponseTooLargeError(Exception):
    """Raised while streaming an HTTP response whose payload exceeds the byte bound."""


def read_bounded_response(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    max_bytes: int,
    headers: Mapping[str, str] | None = None,
    json_body: Any = None,
    params: Mapping[str, str] | None = None,
    timeout: float = 5.0,
) -> tuple[int, bytes]:
    """Enforce response byte bounds during network streaming before full buffering."""
    with client.stream(
        method,
        url,
        headers=headers,
        json=json_body,
        params=params,
        timeout=timeout,
        follow_redirects=False,
    ) as response:
        content_length = response.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > max_bytes:
                    raise ResponseTooLargeError()
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ResponseTooLargeError()
            chunks.append(chunk)
        return response.status_code, b"".join(chunks)


@dataclass(frozen=True)
class _CachedJwk:
    key: Any
    kty: str
    alg: str | None


class BoundedJwksCache:
    """Thread-safe, size- and TTL-bounded JWKS cache with cooldown-guarded rotation."""

    def __init__(
        self,
        jwks_url: str,
        *,
        ttl_seconds: int = 300,
        max_keys: int = 16,
        rotation_cooldown_seconds: int = 30,
        timeout_seconds: float = 5.0,
        max_jwks_bytes: int = MAX_JWKS_BYTES,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.jwks_url = jwks_url
        self.ttl_seconds = ttl_seconds
        self.max_keys = max_keys
        self.rotation_cooldown_seconds = rotation_cooldown_seconds
        self.timeout_seconds = timeout_seconds
        self.max_jwks_bytes = max_jwks_bytes
        self._client = http_client or httpx.Client(
            timeout=timeout_seconds, follow_redirects=False
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, _CachedJwk] = {}
        self._expires_at = -math.inf
        self._last_refresh_at = -math.inf

    def get_signing_key(self, kid: str, alg: str) -> _CachedJwk | None:
        with self._lock:
            now = self._clock()
            if now >= self._expires_at:
                self._refresh(now)
            entry = self._keys.get(kid)
            if (
                entry is None
                and (now - self._last_refresh_at) >= self.rotation_cooldown_seconds
            ):
                self._refresh(now)
                entry = self._keys.get(kid)
            if entry is None:
                return None
            if entry.alg is not None and entry.alg != alg:
                return None
            if alg == "ES256" and entry.kty != "EC":
                return None
            if alg == "RS256" and entry.kty != "RSA":
                return None
            return entry

    def _refresh(self, now: float) -> None:
        try:
            status_code, raw_body = read_bounded_response(
                self._client,
                "GET",
                self.jwks_url,
                max_bytes=self.max_jwks_bytes,
                headers={"Accept": "application/json"},
                timeout=self.timeout_seconds,
            )
        except ResponseTooLargeError:
            raise AuthProviderUnavailable("JWKS response exceeded size limit") from None
        except httpx.HTTPError:
            raise AuthProviderUnavailable("Failed to fetch JWKS") from None

        if status_code != 200:
            raise AuthProviderUnavailable("JWKS endpoint returned an error")

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise AuthProviderUnavailable("Malformed JWKS payload") from None

        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise AuthProviderUnavailable("Malformed JWKS payload")

        raw_keys = payload["keys"]
        if len(raw_keys) > self.max_keys:
            raise AuthProviderUnavailable("JWKS key count exceeded configured limit")

        parsed_keys: dict[str, _CachedJwk] = {}
        for item in raw_keys:
            if not isinstance(item, dict):
                continue
            use = item.get("use")
            if use is not None and use != "sig":
                continue
            kid = item.get("kid")
            if not isinstance(kid, str) or not kid.strip() or len(kid) > MAX_KID_LENGTH:
                continue
            kty = item.get("kty")
            if kty not in {"EC", "RSA"}:
                continue
            alg = item.get("alg")
            if alg is not None and (
                not isinstance(alg, str) or alg not in ALLOWED_ALGORITHMS
            ):
                continue
            try:
                jwk = jwt.PyJWK.from_dict(item)
            except (jwt.InvalidKeyError, ValueError, TypeError):
                continue
            parsed_keys[kid] = _CachedJwk(key=jwk.key, kty=kty, alg=alg)

        if not parsed_keys:
            raise AuthProviderUnavailable(
                "JWKS contained no usable asymmetric signing keys"
            )

        self._keys = parsed_keys
        self._expires_at = now + self.ttl_seconds
        self._last_refresh_at = now


@dataclass(frozen=True)
class SupabaseJwtVerifier:
    """Strict asymmetric JWT validator pinned to exact Supabase issuer and audience."""

    issuer: str
    audience: str
    jwks_cache: BoundedJwksCache

    def verify(self, token: str) -> ExternalIdentity | None:
        if (
            not isinstance(token, str)
            or not token
            or len(token) > MAX_ACCESS_TOKEN_LENGTH
        ):
            return None
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            return None

        alg = header.get("alg")
        kid = header.get("kid")
        if (
            not isinstance(alg, str)
            or alg not in ALLOWED_ALGORITHMS
            or not isinstance(kid, str)
            or not kid.strip()
            or len(kid) > MAX_KID_LENGTH
        ):
            return None

        signing_key = self.jwks_cache.get_signing_key(kid, alg)
        if signing_key is None:
            return None

        try:
            claims = cast(
                Mapping[str, object],
                jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=[alg],
                    issuer=self.issuer,
                    audience=self.audience,
                    leeway=JWT_CLOCK_SKEW_LEEWAY_SECONDS,
                    options={
                        "require": ["sub", "iss", "aud", "iat", "exp"],
                        "strict_aud": True,
                        "verify_signature": True,
                        "verify_exp": True,
                        "verify_iat": True,
                        "verify_iss": True,
                        "verify_aud": True,
                    },
                ),
            )
        except jwt.InvalidTokenError:
            return None

        issued = claims.get("iat")
        expires = claims.get("exp")
        subject = claims.get("sub")
        if (
            type(issued) is not int
            or type(expires) is not int
            or expires <= issued
            or not isinstance(subject, str)
            or not subject.strip()
            or subject != subject.strip()
            or len(subject) > EXTERNAL_SUBJECT_LENGTH
        ):
            return None

        return ExternalIdentity(
            provider=SUPABASE_PROVIDER, issuer=self.issuer, subject=subject
        )


@dataclass(frozen=True)
class SupabaseIdentityVerifier:
    """Verify user credentials via Supabase Auth and validate the returned JWT via JWKS."""

    settings: SupabaseAuthSettings
    jwt_verifier: SupabaseJwtVerifier
    http_client: httpx.Client = field(repr=False)

    @classmethod
    def from_settings(
        cls,
        settings: SupabaseAuthSettings,
        *,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> "SupabaseIdentityVerifier":
        client = http_client or httpx.Client(
            timeout=settings.request_timeout_seconds, follow_redirects=False
        )
        jwks_cache = BoundedJwksCache(
            settings.effective_jwks_url,
            ttl_seconds=settings.jwks_cache_ttl_seconds,
            max_keys=settings.jwks_cache_max_keys,
            rotation_cooldown_seconds=settings.jwks_rotation_cooldown_seconds,
            timeout_seconds=settings.request_timeout_seconds,
            http_client=client,
            clock=clock,
        )
        jwt_verifier = SupabaseJwtVerifier(
            issuer=settings.effective_issuer,
            audience=settings.audience,
            jwks_cache=jwks_cache,
        )
        return cls(settings=settings, jwt_verifier=jwt_verifier, http_client=client)

    def authenticate(
        self, kind: IdentityAttributeKind, identifier: str, password: SecretStr
    ) -> ExternalIdentity | None:
        cleaned = identifier.strip()
        raw_password = password.get_secret_value()
        if (
            not cleaned
            or len(cleaned) > MAX_IDENTIFIER_LENGTH
            or not raw_password
            or len(raw_password) > MAX_PASSWORD_LENGTH
        ):
            return None

        if kind == IdentityAttributeKind.email:
            payload = {"email": cleaned, "password": raw_password}
        elif kind == IdentityAttributeKind.phone:
            payload = {"phone": cleaned, "password": raw_password}
        else:
            return None

        try:
            status_code, raw_body = read_bounded_response(
                self.http_client,
                "POST",
                f"{self.settings.url}/auth/v1/token?grant_type=password",
                max_bytes=MAX_TOKEN_RESPONSE_BYTES,
                headers={
                    "apikey": self.settings.anon_key.get_secret_value(),
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json_body=payload,
                timeout=self.settings.request_timeout_seconds,
            )
        except ResponseTooLargeError:
            raise AuthProviderUnavailable(
                "Supabase authentication response exceeded size limit"
            ) from None
        except httpx.HTTPError:
            raise AuthProviderUnavailable(
                "Supabase authentication request failed"
            ) from None

        if status_code in {400, 401, 403, 422}:
            return None
        if status_code != 200:
            raise AuthProviderUnavailable("Supabase authentication service unavailable")

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise AuthProviderUnavailable(
                "Supabase authentication response was malformed"
            ) from None

        if not isinstance(data, dict):
            raise AuthProviderUnavailable(
                "Supabase authentication response was malformed"
            )

        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            return None

        return self.jwt_verifier.verify(access_token)


def build_supabase_provider(
    settings: SupabaseAuthSettings,
    *,
    http_client: httpx.Client | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ExternalAuthProvider:
    verifier = SupabaseIdentityVerifier.from_settings(
        settings, http_client=http_client, clock=clock
    )
    return ExternalAuthProvider(
        provider=SUPABASE_PROVIDER,
        issuer=settings.effective_issuer,
        verifier=verifier,
    )
