"""OIDC / OAuth2 SSO integration for Patch-SecOps Solution.

Supports any standards-compliant identity provider:
  - Okta:         OIDC_DISCOVERY_URL=https://{domain}/.well-known/openid-configuration
  - Azure AD:     OIDC_DISCOVERY_URL=https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration
  - Google:       OIDC_DISCOVERY_URL=https://accounts.google.com/.well-known/openid-configuration
  - Keycloak:     OIDC_DISCOVERY_URL=https://{host}/realms/{realm}/.well-known/openid-configuration

Required environment variables:
  OIDC_ENABLED=true
  OIDC_CLIENT_ID=<your-client-id>
  OIDC_CLIENT_SECRET=<your-client-secret>
  OIDC_DISCOVERY_URL=<discovery-url>
  OIDC_REDIRECT_URI=https://your-server/api/auth/oidc/callback
  OIDC_ROLE_CLAIM=groups   (optional: OIDC claim to map to Patch-SecOps Solution roles)
  OIDC_ROLE_MAP={"admin":["pm-admins"],"operator":["pm-ops"]}   (optional JSON mapping)
"""
import os
import json
import secrets
import logging
import time
from urllib.parse import urlsplit

import jwt as pyjwt
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import async_session
from models.db_models import User, UserRole
from auth import create_access_token, create_refresh_token

logger = logging.getLogger("patchmaster.oidc")

OIDC_ENABLED = os.getenv("OIDC_ENABLED", "false").lower() == "true"
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "")
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "")
OIDC_DISCOVERY_URL = os.getenv("OIDC_DISCOVERY_URL", "")
OIDC_REDIRECT_URI = os.getenv("OIDC_REDIRECT_URI", "")
OIDC_SCOPE = os.getenv("OIDC_SCOPE", "openid email profile")
OIDC_ROLE_CLAIM = os.getenv("OIDC_ROLE_CLAIM", "groups")
OIDC_DEFAULT_ROLE = os.getenv("OIDC_DEFAULT_ROLE", "viewer")
OIDC_FRONTEND_REDIRECT = os.getenv("OIDC_FRONTEND_REDIRECT", "/")

# Parse role map: e.g. {"admin": ["pm-admins","Administrators"], "operator": ["pm-ops"]}
try:
    _raw_role_map = os.getenv("OIDC_ROLE_MAP", "{}")
    OIDC_ROLE_MAP: dict = json.loads(_raw_role_map)
except Exception:
    OIDC_ROLE_MAP = {}

router = APIRouter(prefix="/api/auth/oidc", tags=["oidc-sso"])

# In-memory state store (use Redis in HA deployments)
_STATE_STORE: dict[str, tuple[str, float]] = {}
_STATE_TTL = 300
_STATE_LIMIT = 4096
_STATE_COOKIE = "pm_oidc_state"


def _https_url(value: str) -> str:
    parsed = urlsplit(value or "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(503, "OIDC requires HTTPS provider endpoints")
    return value


def _verified_id_claims(id_token: str, jwks: dict, issuer: str, nonce: str) -> dict:
    """Validate provider identity before any database access or role mapping."""
    try:
        header = pyjwt.get_unverified_header(id_token)
        # RS256 is the supported initial profile; never accept the token's
        # arbitrary algorithm choice or a key supplied by the token itself.
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise ValueError("unsupported ID token header")
        matches = [key for key in jwks.get("keys", [])
                   if key.get("kid") == header["kid"] and key.get("kty") == "RSA"
                   and key.get("use", "sig") == "sig"
                   and key.get("alg", "RS256") == "RS256"]
        if len(matches) != 1:
            raise ValueError("untrusted ID token key")
        key = pyjwt.PyJWK.from_dict(matches[0], algorithm="RS256").key
        claims = pyjwt.decode(id_token, key, algorithms=["RS256"],
                              audience=OIDC_CLIENT_ID, issuer=issuer,
                              options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]})
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise ValueError("invalid subject")
        if claims.get("nonce") != nonce:
            raise ValueError("invalid nonce")
        aud = claims["aud"]
        if (isinstance(aud, list) and len(aud) > 1) or "azp" in claims:
            if claims.get("azp") != OIDC_CLIENT_ID:
                raise ValueError("invalid authorized party")
        return claims
    except (pyjwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(401, "OIDC identity verification failed") from None



def _get_oauth_client():
    """Create authlib OAuth2 client with OIDC discovery."""
    try:
        from authlib.integrations.httpx_client import AsyncOAuth2Client
    except ImportError:
        raise HTTPException(503, "authlib not installed. Run: pip install authlib")

    client = AsyncOAuth2Client(
        client_id=OIDC_CLIENT_ID,
        client_secret=OIDC_CLIENT_SECRET,
        scope=OIDC_SCOPE,
        redirect_uri=OIDC_REDIRECT_URI,
    )
    return client


def _map_role(claims: dict) -> str:
    """Map OIDC claims to a Patch-SecOps Solution role using OIDC_ROLE_MAP."""
    if not OIDC_ROLE_MAP:
        return OIDC_DEFAULT_ROLE

    user_groups = claims.get(OIDC_ROLE_CLAIM, [])
    if isinstance(user_groups, str):
        user_groups = [user_groups]

    # Check roles in priority order (admin > operator > viewer)
    for pm_role in ("admin", "operator", "auditor", "viewer"):
        allowed_groups = OIDC_ROLE_MAP.get(pm_role, [])
        if isinstance(allowed_groups, str):
            allowed_groups = [allowed_groups]
        if any(g in user_groups for g in allowed_groups):
            return pm_role

    return OIDC_DEFAULT_ROLE


@router.get("/login")
async def oidc_login(request: Request):
    """Redirect the browser to the IdP login page."""
    if not OIDC_ENABLED:
        raise HTTPException(404, "OIDC SSO is not enabled on this server.")
    if not all([OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_DISCOVERY_URL, OIDC_REDIRECT_URI]):
        raise HTTPException(503, "OIDC is not fully configured. Check server environment variables.")

    # Fetch OIDC discovery document to get authorization_endpoint
    import httpx
    async with httpx.AsyncClient(timeout=10) as http:
        disc = await http.get(_https_url(OIDC_DISCOVERY_URL))
        disc.raise_for_status()
        disc_data = disc.json()

    auth_endpoint = _https_url(disc_data.get("authorization_endpoint", ""))
    _https_url(disc_data.get("issuer", ""))
    _https_url(OIDC_REDIRECT_URI)

    now = time.monotonic()
    for old_state, (_, expiry) in list(_STATE_STORE.items()):
        if expiry <= now:
            del _STATE_STORE[old_state]
    if len(_STATE_STORE) >= _STATE_LIMIT:
        raise HTTPException(503, "OIDC login capacity exceeded")
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    async with _get_oauth_client() as client:
        uri, _ = client.create_authorization_url(auth_endpoint, state=state, nonce=nonce)
    _STATE_STORE[state] = (nonce, now + _STATE_TTL)
    response = RedirectResponse(uri)
    response.set_cookie(_STATE_COOKIE, state, max_age=_STATE_TTL,
                        secure=True, httponly=True, samesite="lax",
                        path="/api/auth/oidc")
    return response


@router.get("/callback")
async def oidc_callback(request: Request, code: str, state: str):
    """Handle the IdP callback, exchange code for tokens, and log in the user."""
    if not OIDC_ENABLED:
        raise HTTPException(404, "OIDC SSO is not enabled on this server.")

    browser_state = request.cookies.get(_STATE_COOKIE, "")
    if not browser_state or not secrets.compare_digest(browser_state, state):
        raise HTTPException(400, "Invalid OIDC browser state")
    pending = _STATE_STORE.pop(state, None)
    if pending is None or pending[1] <= time.monotonic():
        raise HTTPException(400, "Invalid or expired OIDC state")
    nonce = pending[0]

    import httpx
    async with httpx.AsyncClient(timeout=15) as http:
        disc = await http.get(_https_url(OIDC_DISCOVERY_URL))
        disc.raise_for_status()
        disc_data = disc.json()
        issuer = _https_url(disc_data.get("issuer", ""))
        token_endpoint = _https_url(disc_data.get("token_endpoint", ""))
        jwks_uri = _https_url(disc_data.get("jwks_uri", ""))
        try:
            async with _get_oauth_client() as client:
                token_resp = await client.fetch_token(token_endpoint, code=code,
                                                      redirect_uri=_https_url(OIDC_REDIRECT_URI))
            keys = await http.get(jwks_uri)
            keys.raise_for_status()
        except Exception:
            logger.warning("OIDC token exchange or key retrieval failed")
            raise HTTPException(502, "OIDC provider request failed") from None

        claims = _verified_id_claims(token_resp.get("id_token", ""), keys.json(),
                                     issuer, nonce)
        # A userinfo response may supply profile fields missing from the
        # signed ID token, but must identify the same authenticated subject.
        if not claims.get("email") or claims.get("email_verified") is not True:
            endpoint = disc_data.get("userinfo_endpoint")
            access = token_resp.get("access_token")
            if endpoint and access:
                try:
                    ur = await http.get(_https_url(endpoint),
                                       headers={"Authorization": f"Bearer {access}"})
                    ur.raise_for_status()
                    profile = ur.json()
                    if profile.get("sub") != claims["sub"]:
                        raise HTTPException(401, "OIDC userinfo subject mismatch")
                    if profile.get("email_verified") is True:
                        claims["email"] = profile.get("email")
                        claims["email_verified"] = True
                except HTTPException:
                    raise
                except Exception:
                    logger.warning("OIDC profile lookup failed")

    email = claims.get("email")
    if not isinstance(email, str) or not email.strip() or claims.get("email_verified") is not True:
        raise HTTPException(401, "OIDC verified email required")
    given_name = claims.get("given_name") or claims.get("name") or ""
    sub = claims["sub"]

    # Map to Patch-SecOps Solution role
    pm_role = _map_role(claims)

    # Upsert user in DB
    async with async_session() as db:
        result = await db.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()

        if not user:
            # Auto-provision on first SSO login
            import re
            username_base = re.sub(r"[^a-z0-9_]", "", email.split("@")[0].lower()) or f"sso_{sub[:12]}"
            # Ensure unique username
            existing = await db.execute(select(User).where(User.username == username_base))
            if existing.scalar_one_or_none():
                username_base = f"{username_base}_{secrets.token_hex(3)}"

            import hashlib
            dummy_pw = hashlib.sha256(os.urandom(32)).hexdigest()  # unusable password

            user = User(
                username=username_base,
                email=email or f"{sub}@sso.local",
                hashed_password=dummy_pw,
                full_name=given_name,
                role=UserRole(pm_role),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            logger.info("OIDC: Auto-provisioned user '%s' with role '%s'", user.username, pm_role)
        else:
            # Update role on each login (tracks IdP group changes)
            user.role = UserRole(pm_role)
            if given_name:
                user.full_name = given_name

        if not user.is_active:
            raise HTTPException(403, "Your account has been disabled. Contact your administrator.")

        access_token = create_access_token({"sub": user.username, "role": user.role.value})
        client_ip = request.client.host if request.client else ""
        ua = request.headers.get("User-Agent", "")[:512]
        raw_refresh = await create_refresh_token(user.id, db, ip_address=client_ip, user_agent=ua)
        await db.commit()

    # Redirect to frontend with token in URL fragment (client reads it then clears URL)
    frontend_url = OIDC_FRONTEND_REDIRECT or "/"
    redirect_url = f"{frontend_url}#sso_token={access_token}&refresh={raw_refresh}"
    response = RedirectResponse(redirect_url)
    response.delete_cookie(_STATE_COOKIE, path="/api/auth/oidc", secure=True, httponly=True, samesite="lax")
    return response


@router.get("/config")
async def oidc_config():
    """Return OIDC config for the frontend (public, no secrets)."""
    return {
        "enabled": OIDC_ENABLED,
        "provider_name": os.getenv("OIDC_PROVIDER_NAME", "SSO"),
        "login_url": "/api/auth/oidc/login" if OIDC_ENABLED else None,
    }
