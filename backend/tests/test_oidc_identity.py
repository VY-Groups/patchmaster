"""OIDC signed identity regression tests (no live identity provider)."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from api import oidc_auth as oidc


def test_oidc_rejects_unverified_or_mismatched_identity(monkeypatch):
    monkeypatch.setattr(oidc, "OIDC_CLIENT_ID", "test-client")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid="test-key", alg="RS256", use="sig")
    jwks = {"keys": [public]}
    issuer = "https://id.example.test"
    now = int(time.time())
    claims = {"iss": issuer, "aud": "test-client", "sub": "subject",
              "nonce": "test-nonce", "iat": now, "exp": now + 60}

    def sign(payload, private=key):
        return jwt.encode(payload, private, algorithm="RS256", headers={"kid": "test-key"})

    assert oidc._verified_id_claims(sign(claims), jwks, issuer, "test-nonce")["sub"] == "subject"
    invalid = [
        sign({**claims, "aud": "wrong"}),
        sign({**claims, "iss": "https://other.example.test"}),
        sign({**claims, "nonce": "wrong"}),
        sign({**claims, "exp": now - 1}),
        sign({**claims, "aud": ["test-client", "other"]}),
        sign(claims, rsa.generate_private_key(public_exponent=65537, key_size=2048)),
        jwt.encode(claims, key="", algorithm="none", headers={"kid": "test-key"}),
    ]
    for token in invalid:
        with pytest.raises(HTTPException) as err:
            oidc._verified_id_claims(token, jwks, issuer, "test-nonce")
        assert err.value.status_code == 401


def test_oidc_rejects_insecure_provider_url():
    with pytest.raises(HTTPException):
        oidc._https_url("http://id.example.test")


def test_oidc_existing_local_account_cannot_be_auto_linked(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    monkeypatch.setattr(oidc, "OIDC_ROLE_MAP", {})
    monkeypatch.setattr(oidc, "OIDC_DEFAULT_ROLE", "viewer")
    db = AsyncMock()
    db.add = MagicMock()
    missing, existing = MagicMock(), MagicMock()
    missing.scalar_one_or_none.return_value = None
    local = SimpleNamespace(email="admin@example.test", role=oidc.UserRole.admin, is_active=True)
    existing.scalar_one_or_none.return_value = local
    db.execute.side_effect = [missing, existing]
    with pytest.raises(HTTPException) as err:
        asyncio.run(oidc._resolve_user(db, {"sub": "other", "email": local.email}, "https://id.example.test"))
    assert err.value.status_code == 409
    assert local.role == oidc.UserRole.admin
    db.add.assert_not_called()
    db.flush.assert_not_awaited()


def test_oidc_new_identity_bound_and_repeat_login(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    monkeypatch.setattr(oidc, "OIDC_ROLE_MAP", {})
    monkeypatch.setattr(oidc, "OIDC_DEFAULT_ROLE", "viewer")
    monkeypatch.setattr(oidc, "hash_password", lambda value: "test-hash")
    db = AsyncMock()
    db.add = MagicMock()
    missing = MagicMock()
    missing.scalar_one_or_none.return_value = None
    db.execute.side_effect = [missing, missing]
    claims = {"sub": "subject", "email": "user@example.test"}
    issuer = "https://id.example.test"
    user = asyncio.run(oidc._resolve_user(db, claims, issuer))
    assert user.oidc_identity == oidc._identity_digest(issuer, "subject")
    assert user.oidc_identity != oidc._identity_digest("https://other.example.test", "subject")
    assert user.oidc_identity != oidc._identity_digest(issuer, "other")
    db.add.assert_called_once_with(user)
    bound = MagicMock()
    bound.scalar_one_or_none.return_value = user
    db.execute.side_effect = None
    db.execute.return_value = bound
    assert asyncio.run(oidc._resolve_user(db, claims, issuer)) is user
    with pytest.raises(HTTPException) as err:
        asyncio.run(oidc._resolve_user(db, {**claims, "email": "changed@example.test"}, issuer))
    assert err.value.status_code == 409
    user.is_active = False
    with pytest.raises(HTTPException) as err:
        asyncio.run(oidc._resolve_user(db, claims, issuer))
    assert err.value.status_code == 403


def test_oidc_role_mapping_does_not_accept_object_or_partial_group(monkeypatch):
    monkeypatch.setattr(oidc, "OIDC_DEFAULT_ROLE", "viewer")
    monkeypatch.setattr(oidc, "OIDC_ROLE_CLAIM", "groups")
    monkeypatch.setattr(oidc, "OIDC_ROLE_MAP", {"admin": ["pm-admins"]})
    assert oidc._map_role({"groups": ["pm-admins"]}) == "admin"
    assert oidc._map_role({"groups": ["not-pm-admins"]}) == "viewer"
    for groups in ({"pm-admins": True}, [1], None):
        with pytest.raises(HTTPException) as err:
            oidc._map_role({"groups": groups})
        assert err.value.status_code == 401
    monkeypatch.setattr(oidc, "OIDC_ROLE_MAP", {"admin": None})
    with pytest.raises(HTTPException) as err:
        oidc._map_role({"groups": ["pm-admins"]})
    assert err.value.status_code == 503


def test_oidc_frontend_redirect_refuses_cross_origin(monkeypatch):
    monkeypatch.setattr(oidc, "OIDC_REDIRECT_URI", "https://pm.example.test/api/auth/oidc/callback")
    for valid in ("/", "/dashboard?view=all", "https://pm.example.test/dashboard"):
        monkeypatch.setattr(oidc, "OIDC_FRONTEND_REDIRECT", valid)
        assert oidc._frontend_redirect() == valid
    for invalid in ("//other.example.test/", "https://other.example.test/", "http://pm.example.test/",
                    "https://pm.example.test:8443/", "/#existing", "/\\other.example.test"):
        monkeypatch.setattr(oidc, "OIDC_FRONTEND_REDIRECT", invalid)
        with pytest.raises(HTTPException) as err:
            oidc._frontend_redirect()
        assert err.value.status_code == 503


def test_oidc_provider_rejects_unavailable_or_malformed_json():
    import asyncio
    import httpx

    async def exercise():
        for response in (httpx.Response(503), httpx.Response(200, json=[]),
                         httpx.Response(200, text="not json")):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: response)) as http:
                with pytest.raises(HTTPException) as err:
                    await oidc._provider_json(http, "https://id.example.test/discovery")
                assert err.value.status_code == 502
    asyncio.run(exercise())
