"""Mocked HTTP/JWKS security regressions for Supabase auth adapter and config."""

import json
import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from pydantic import SecretStr, ValidationError

from viora.config import AuthSettings, Settings, SupabaseAuthSettings
from viora.identity.providers import AuthProviderUnavailable, ExternalIdentity
from viora.identity.schemas import IdentityAttributeKind
from viora.identity.supabase import (
    BoundedJwksCache,
    SupabaseIdentityVerifier,
    SupabaseJwtVerifier,
)

SUPABASE_URL = "https://project-ref.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"
AUDIENCE = "authenticated"
ANON_KEY = SecretStr("sb-anon-secret-key-material")
SIGNING_KEY = SecretStr("a" * 64)
PASSWORD = SecretStr("Supa-Test-Password-123!")


def _ec_keypair(kid: str = "ec-1") -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return private_key, jwk


def _rsa_keypair(kid: str = "rsa-1") -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, jwk


def _sign_jwt(
    key: Any,
    *,
    alg: str = "ES256",
    kid: str | None = "ec-1",
    sub: str = "supa-sub-1",
    iss: str = ISSUER,
    aud: str | list[str] = AUDIENCE,
    iat: int | bool | None = None,
    exp: int | bool | None = None,
    omit: set[str] | None = None,
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": sub,
        "iss": iss,
        "aud": aud,
        "iat": now - 10 if iat is None else iat,
        "exp": now + 300 if exp is None else exp,
    }
    for missing in omit or ():
        claims.pop(missing, None)
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(claims, key, algorithm=alg, headers=headers)


class _ManualClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_explicit_provider_configuration_validation() -> None:
    with pytest.raises(ValidationError):
        AuthSettings(signing_key=SIGNING_KEY, provider="supabase", supabase=None)

    supa = SupabaseAuthSettings(url=f"{SUPABASE_URL}/", anon_key=ANON_KEY)
    assert supa.url == SUPABASE_URL
    assert supa.effective_issuer == ISSUER
    assert supa.effective_jwks_url == f"{ISSUER}/.well-known/jwks.json"

    with pytest.raises(ValidationError):
        AuthSettings(signing_key=SIGNING_KEY, provider="local", supabase=supa)

    for bad_url in [
        "http://project-ref.supabase.co",
        "https://user:pass@project-ref.supabase.co",
        "https://project-ref.supabase.co/extra",
        "https://project-ref.supabase.co?foo=bar",
    ]:
        with pytest.raises(ValidationError):
            SupabaseAuthSettings(url=bad_url, anon_key=ANON_KEY)

    with pytest.raises(ValidationError):
        SupabaseAuthSettings(url=SUPABASE_URL, anon_key=SecretStr("   "))

    with pytest.raises(ValidationError):
        SupabaseAuthSettings(
            url=SUPABASE_URL, anon_key=SecretStr("sb_secret_privileged_key_material")
        )

    with pytest.raises(ValidationError):
        Settings(
            database_url=SecretStr("postgresql+psycopg://u:p@localhost/viora"),
            environment="production",
            auth=AuthSettings(
                signing_key=SIGNING_KEY,
                provider="supabase",
                supabase=SupabaseAuthSettings(
                    url="http://127.0.0.1:54321", anon_key=ANON_KEY
                ),
            ),
        )


def test_settings_load_requires_explicit_supabase_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("viora.config.dotenv_values", lambda _: {})
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost/viora")
    monkeypatch.setenv("AUTH_SIGNING_KEY", "x" * 64)
    monkeypatch.setenv("AUTH_PROVIDER", "supabase")
    monkeypatch.delenv("AUTH_SUPABASE_URL", raising=False)
    monkeypatch.delenv("AUTH_SUPABASE_ANON_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings.load()

    monkeypatch.setenv("AUTH_SUPABASE_URL", SUPABASE_URL)
    monkeypatch.setenv("AUTH_SUPABASE_ANON_KEY", "anon-key-value")
    loaded = Settings.load()
    assert loaded.auth is not None
    assert loaded.auth.provider == "supabase"
    assert loaded.auth.supabase is not None
    assert loaded.auth.supabase.effective_issuer == ISSUER


def test_strict_asymmetric_jwt_validation() -> None:
    ec_priv, ec_jwk = _ec_keypair("ec-1")
    rsa_priv, rsa_jwk = _rsa_keypair("rsa-1")
    jwks_payload = {"keys": [ec_jwk, rsa_jwk]}

    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=jwks_payload)
        )
    )
    verifier = SupabaseJwtVerifier(
        issuer=ISSUER,
        audience=AUDIENCE,
        jwks_cache=BoundedJwksCache(
            f"{ISSUER}/.well-known/jwks.json", http_client=client
        ),
    )

    assert verifier.verify(
        _sign_jwt(ec_priv, alg="ES256", kid="ec-1")
    ) == ExternalIdentity(provider="supabase", issuer=ISSUER, subject="supa-sub-1")
    assert verifier.verify(
        _sign_jwt(rsa_priv, alg="RS256", kid="rsa-1", sub="supa-sub-2")
    ) == ExternalIdentity(provider="supabase", issuer=ISSUER, subject="supa-sub-2")

    # Reject symmetric, none, unlisted algorithms, and alg/kty mismatches.
    hs_token = jwt.encode(
        {
            "sub": "supa-sub-1",
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": int(time.time()) - 10,
            "exp": int(time.time()) + 300,
        },
        "shared-secret-value-at-least-32-bytes",
        algorithm="HS256",
        headers={"kid": "ec-1"},
    )
    assert verifier.verify(hs_token) is None
    assert verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid=None)) is None
    assert verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="unknown-kid")) is None
    assert verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="rsa-1")) is None
    assert (
        verifier.verify(
            _sign_jwt(ec_priv, alg="ES256", kid="ec-1", iss="https://evil.test/auth/v1")
        )
        is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", aud="other"))
        is None
    )
    assert (
        verifier.verify(
            _sign_jwt(ec_priv, alg="ES256", kid="ec-1", aud=["authenticated", "other"])
        )
        is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", omit={"exp"}))
        is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", omit={"iat"}))
        is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", omit={"sub"}))
        is None
    )
    assert (
        verifier.verify(
            _sign_jwt(ec_priv, alg="ES256", kid="ec-1", exp=int(time.time()) - 60)
        )
        is None
    )
    assert (
        verifier.verify(
            _sign_jwt(ec_priv, alg="ES256", kid="ec-1", iat=int(time.time()) + 2)
        )
        is not None
    )
    assert (
        verifier.verify(
            _sign_jwt(ec_priv, alg="ES256", kid="ec-1", iat=int(time.time()) + 60)
        )
        is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", iat=True)) is None
    )
    assert (
        verifier.verify(_sign_jwt(ec_priv, alg="ES256", kid="ec-1", sub=" padded "))
        is None
    )
    assert verifier.verify("a" * 4097) is None


def test_bounded_jwks_caching_and_key_rotation() -> None:
    key1, jwk1 = _ec_keypair("k1")
    key2, jwk2 = _ec_keypair("k2")
    active_keys: list[dict[str, Any]] = [jwk1]
    jwks_fetches = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal jwks_fetches
        jwks_fetches += 1
        return httpx.Response(200, json={"keys": active_keys})

    clock = _ManualClock(1000.0)
    cache = BoundedJwksCache(
        f"{ISSUER}/.well-known/jwks.json",
        ttl_seconds=300,
        max_keys=4,
        rotation_cooldown_seconds=30,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=clock,
    )
    verifier = SupabaseJwtVerifier(issuer=ISSUER, audience=AUDIENCE, jwks_cache=cache)

    # First verification populates cache; second hits cache.
    assert verifier.verify(_sign_jwt(key1, kid="k1")) is not None
    assert verifier.verify(_sign_jwt(key1, kid="k1")) is not None
    assert jwks_fetches == 1

    # Unknown kid within cooldown fails closed without hammering JWKS.
    clock.advance(5)
    assert verifier.verify(_sign_jwt(key2, kid="k2")) is None
    assert jwks_fetches == 1

    # Rotate keys after cooldown; unknown kid triggers a single refresh and succeeds.
    active_keys = [jwk1, jwk2]
    clock.advance(30)
    assert verifier.verify(_sign_jwt(key2, kid="k2")) is not None
    assert jwks_fetches == 2

    # TTL expiration triggers refresh.
    clock.advance(301)
    assert verifier.verify(_sign_jwt(key2, kid="k2")) is not None
    assert jwks_fetches == 3


def test_jwks_rejects_oversized_or_unusable_payloads() -> None:
    _, jwk1 = _ec_keypair("k1")
    too_many = [{**jwk1, "kid": f"k{i}"} for i in range(5)]
    cache_many = BoundedJwksCache(
        f"{ISSUER}/.well-known/jwks.json",
        max_keys=4,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"keys": too_many})
            )
        ),
    )
    with pytest.raises(AuthProviderUnavailable):
        cache_many.get_signing_key("k0", "ES256")

    cache_big = BoundedJwksCache(
        f"{ISSUER}/.well-known/jwks.json",
        max_jwks_bytes=64,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"keys": [jwk1]})
            )
        ),
    )
    with pytest.raises(AuthProviderUnavailable):
        cache_big.get_signing_key("k1", "ES256")

    cache_oct = BoundedJwksCache(
        f"{ISSUER}/.well-known/jwks.json",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, json={"keys": [{"kty": "oct", "kid": "sym", "k": "abc"}]}
                )
            )
        ),
    )
    with pytest.raises(AuthProviderUnavailable):
        cache_oct.get_signing_key("sym", "ES256")


def test_credential_verification_fail_closed_and_no_secret_leakage() -> None:
    ec_priv, ec_jwk = _ec_keypair("ec-1")
    token = _sign_jwt(ec_priv, kid="ec-1", sub="supa-user-42")
    supa_settings = SupabaseAuthSettings(url=SUPABASE_URL, anon_key=ANON_KEY)

    def make_verifier(handler: Any) -> SupabaseIdentityVerifier:
        return SupabaseIdentityVerifier.from_settings(
            supa_settings,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    # Success path checks apikey header and JSON body.
    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks.json"):
            return httpx.Response(200, json={"keys": [ec_jwk]})
        assert request.headers["apikey"] == ANON_KEY.get_secret_value()
        body = json.loads(request.content.decode("utf-8"))
        assert body == {
            "email": "user@example.test",
            "password": PASSWORD.get_secret_value(),
        }
        return httpx.Response(200, json={"access_token": token})

    verifier = make_verifier(ok_handler)
    assert ANON_KEY.get_secret_value() not in repr(verifier)
    assert verifier.authenticate(
        IdentityAttributeKind.email, " user@example.test ", PASSWORD
    ) == ExternalIdentity(provider="supabase", issuer=ISSUER, subject="supa-user-42")

    # Credential rejection (400/401) returns None.
    bad_creds = make_verifier(
        lambda r: httpx.Response(400, json={"error": "invalid_grant"})
    )
    assert (
        bad_creds.authenticate(
            IdentityAttributeKind.email, "user@example.test", PASSWORD
        )
        is None
    )

    # Outages (503 / network error) raise AuthProviderUnavailable without leaking secrets.
    outage = make_verifier(lambda r: httpx.Response(503, text="upstream down"))
    with pytest.raises(AuthProviderUnavailable) as exc_info:
        outage.authenticate(IdentityAttributeKind.email, "user@example.test", PASSWORD)
    assert PASSWORD.get_secret_value() not in str(exc_info.value)
    assert ANON_KEY.get_secret_value() not in str(exc_info.value)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timed_out = make_verifier(timeout_handler)
    with pytest.raises(AuthProviderUnavailable) as timeout_exc:
        timed_out.authenticate(
            IdentityAttributeKind.email, "user@example.test", PASSWORD
        )
    assert PASSWORD.get_secret_value() not in str(timeout_exc.value)
    assert ANON_KEY.get_secret_value() not in str(timeout_exc.value)


def test_streaming_response_size_aborts_before_full_buffering() -> None:
    chunks_read = 0

    class _AbortCheckStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal chunks_read
            for _ in range(20):
                chunks_read += 1
                if chunks_read > 3:
                    raise AssertionError("Stream was not aborted at byte bound")
                yield b"x" * 32

    cache = BoundedJwksCache(
        f"{ISSUER}/.well-known/jwks.json",
        max_jwks_bytes=64,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, stream=_AbortCheckStream())
            )
        ),
    )
    with pytest.raises(AuthProviderUnavailable):
        cache.get_signing_key("k1", "ES256")
    assert chunks_read == 3
