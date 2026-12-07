"""Tests for JWT helpers, including HS256 skipping the JWKS endpoint."""

from __future__ import annotations

import base64
import json
import time

import jwt as pyjwt
import pytest

from ess_auth import AuthenticationError, JWKSVerifier, generate_jwt
from ess_auth.jwt import _PyJWKClient, _unverified_alg_and_kid

_SECRET = "unit-test-secret-do-not-use-in-prod"
_ISSUER = "https://idp.example.com/oauth2/default"
_AUDIENCE = "api://default"
_JWKS_URI = "https://idp.example.com/oauth2/default/v1/keys"


class _RecordingJwkClient:
    """Count JWKS lookups so tests can prove HS256 never touches the network."""

    def __init__(self) -> None:
        self.calls = 0

    def get_signing_key_from_jwt(self, token: str):
        self.calls += 1
        raise pyjwt.PyJWKClientError(f"unexpected JWKS lookup for {token[:12]}")


def _verifier() -> tuple[JWKSVerifier, _RecordingJwkClient]:
    if _PyJWKClient is None:
        pytest.skip("PyJWKClient (cryptography) is not installed")
    verifier = JWKSVerifier(
        _JWKS_URI,
        _ISSUER,
        _AUDIENCE,
        hs256_secret=_SECRET,
    )
    client = _RecordingJwkClient()
    verifier._jwks_client = client  # noqa: SLF001
    return verifier, client


def _b64url(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unsigned(alg: str | None, *, kid: str | None = None) -> str:
    header: dict[str, str] = {} if alg is None else {"alg": alg}
    if kid is not None:
        header["kid"] = kid
    payload = {"sub": "alice", "exp": int(time.time()) + 60}
    return f"{_b64url(header)}.{_b64url(payload)}.sig"


def test_unverified_header_reads_hs256_without_kid() -> None:
    token = generate_jwt("alice", _SECRET, expires_days=1)
    alg, kid = _unverified_alg_and_kid(token)
    assert alg == "HS256"
    assert kid is None


def test_hs256_token_skips_jwks() -> None:
    verifier, client = _verifier()
    token = generate_jwt("alice", _SECRET, expires_days=1)
    payload = verifier.verify(token)
    assert payload["sub"] == "alice"
    assert client.calls == 0


def test_hs256_token_with_kid_still_skips_jwks() -> None:
    verifier, client = _verifier()
    now = int(time.time())
    token = pyjwt.encode(
        {"sub": "alice", "iat": now, "exp": now + 60},
        _SECRET,
        algorithm="HS256",
        headers={"kid": "not-an-okta-key"},
    )
    payload = verifier.verify(token)
    assert payload["sub"] == "alice"
    assert client.calls == 0


def test_wrong_hs256_secret_does_not_hit_jwks() -> None:
    verifier, client = _verifier()
    token = generate_jwt("alice", "other-secret-do-not-use-in-prod", expires_days=1)
    with pytest.raises(AuthenticationError, match="Invalid token"):
        verifier.verify(token)
    assert client.calls == 0


def test_rs256_token_with_kid_uses_jwks() -> None:
    verifier, client = _verifier()
    token = _unsigned("RS256", kid="okta-key-1")
    with pytest.raises(AuthenticationError, match="Invalid token"):
        verifier.verify(token)
    assert client.calls == 1


def test_rs256_token_without_kid_rejected_without_jwks() -> None:
    verifier, client = _verifier()
    token = _unsigned("RS256")
    with pytest.raises(AuthenticationError, match="Invalid token"):
        verifier.verify(token)
    assert client.calls == 0


@pytest.mark.parametrize("alg", [None, "none", "ES256"])
def test_non_rs256_non_hs256_rejected_without_jwks(alg: str | None) -> None:
    verifier, client = _verifier()
    token = _unsigned(alg, kid="some-kid")
    with pytest.raises(AuthenticationError, match="Invalid token"):
        verifier.verify(token)
    assert client.calls == 0


def test_malformed_token_raises_without_jwks() -> None:
    verifier, client = _verifier()
    with pytest.raises(AuthenticationError, match="Invalid token"):
        verifier.verify("not-a-jwt")
    assert client.calls == 0
