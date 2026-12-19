"""Authentication + authorization (layer 5).

Two roles in one file, so you can read the whole flow top to bottom:

1. A MINIMAL AUTHORIZATION SERVER (simulated identity provider)
   - OAuth 2.1-style Authorization Code flow with PKCE (S256), RFC 7636
   - exact redirect-URI matching, single-use short-lived codes, `state` echo
   - issues signed JWT access tokens (RFC 7519 / RFC 9068 claim names)
   ⚠️ Learning only. In production use a real IdP (Keycloak, Auth0, Okta,
   Entra ID...) and validate its RS256 tokens via its JWKS endpoint.

2. RESOURCE-SERVER HELPERS
   - `verify_token`: signature with an algorithm allow-list, then iss, aud, exp
   - RBAC: user → role → permissions, intersected with the token's scopes
   - helpers that turn permissions into: which doc scopes RAG may search,
     and which tools the agent may offer/call
"""
import base64
import hashlib
import hmac
import os
import secrets
import sys
import time
from dataclasses import dataclass, field

import jwt

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────
ISSUER = "http://127.0.0.1:8000"          # who signs tokens         (iss)
AUDIENCE = "helpdesk-api"                  # who tokens are FOR       (aud)
ALGORITHMS = ["HS256"]                     # allow-list: never trust the token's own "alg"
ACCESS_TOKEN_TTL_S = 15 * 60               # short-lived access tokens
CODE_TTL_S = 60                            # authorization codes live 60 s, single use

_DEV_SECRET = "dev-only-secret-change-me-0123456789abcdef"
SECRET = os.getenv("AUTH_SECRET", _DEV_SECRET)
if SECRET == _DEV_SECRET:
    print("⚠️  auth: using the built-in DEV signing secret (set AUTH_SECRET for anything real)",
          file=sys.stderr)


# ─────────────────────────────────────────────────────────────────────────────
# Directory: users, roles, permissions, clients  (fictional demo data)
# ─────────────────────────────────────────────────────────────────────────────
def _hash_pw(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000)


_SALT = b"demo-salt"   # demo only; real systems use a random salt per user
USERS = {   # username → profile.  Passwords are "<username>-pass" (demo only).
    "priya": {"sub": "E42", "name": "Priya", "role": "employee"},
    "alex":  {"sub": "E13", "name": "Alex",  "role": "employee"},
    "sam":   {"sub": "E07", "name": "Sam",   "role": "hr_admin"},
    "casey": {"sub": "C01", "name": "Casey", "role": "contractor"},
}
_PASSWORDS = {u: _hash_pw(f"{u}-pass", _SALT) for u in USERS}

# RBAC: role → permissions. Hierarchy written out explicitly (hr_admin ⊇ employee ⊇ contractor).
_CONTRACTOR = {"docs:read:general"}
_EMPLOYEE = _CONTRACTOR | {"tool:get_leave_balance", "tool:list_my_tickets", "tool:create_ticket",
                           "leave:read:self"}
ROLE_PERMS = {
    "contractor": _CONTRACTOR,
    "employee": _EMPLOYEE,
    "hr_admin": _EMPLOYEE | {"docs:read:hr-confidential", "leave:read:any",
                             "ops:read"},   # final app: metrics + traces (observability is sensitive too)
}

# Scopes = what the CLIENT APP was allowed to do on the user's behalf (consent).
# A permission is usable only if the token also carries the scope it needs.
SCOPE_FOR_PERMISSION_PREFIX = {
    "tool:create_ticket": "tickets:write",       # write action needs an explicit write scope
}
DEFAULT_SCOPE = "helpdesk:ask"                  # everything else just needs this

# Registered OAuth clients. Redirect URIs must match EXACTLY (OAuth 2.1).
CLIENTS = {
    "helpdesk-cli": {"redirect_uris": {"http://127.0.0.1:8765/callback"},
                     "allowed_scopes": {"helpdesk:ask", "tickets:write"}},
    # final app: browser single-page app = PUBLIC client (no secret), so PKCE is what protects the code
    "helpdesk-web": {"redirect_uris": {"http://127.0.0.1:8000/"},
                     "allowed_scopes": {"helpdesk:ask", "tickets:write"}},
}


# ─────────────────────────────────────────────────────────────────────────────
# Authorization server: code + PKCE
# ─────────────────────────────────────────────────────────────────────────────
class OAuthError(Exception):
    """RFC 6749 §5.2 error: `error` is the machine code, `description` for humans."""
    def __init__(self, error: str, description: str, status: int = 400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


def pkce_challenge(verifier: str) -> str:
    """S256: BASE64URL(SHA256(verifier)) without padding (RFC 7636 §4.2)."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def new_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)        # 64 chars, within RFC 7636's 43-128
    return verifier, pkce_challenge(verifier)


_codes: dict[str, dict] = {}                    # in-memory: code → pending grant


def check_client(client_id: str, redirect_uri: str, scope: str) -> set[str]:
    client = CLIENTS.get(client_id)
    if not client:
        raise OAuthError("invalid_client", "unknown client_id", 401)
    if redirect_uri not in client["redirect_uris"]:          # exact match, no prefixes
        raise OAuthError("invalid_request", "redirect_uri not registered for this client")
    scopes = set(scope.split())
    if not scopes or not scopes <= client["allowed_scopes"]:
        raise OAuthError("invalid_scope", f"allowed scopes: {sorted(client['allowed_scopes'])}")
    return scopes


def authorize(username: str, password: str, client_id: str, redirect_uri: str, scope: str,
              code_challenge: str, code_challenge_method: str) -> str:
    """User authenticated at the authorization server → issue a one-time code."""
    scopes = check_client(client_id, redirect_uri, scope)
    if code_challenge_method != "S256" or len(code_challenge) < 43:
        raise OAuthError("invalid_request", "PKCE with code_challenge_method=S256 is required")
    expected = _PASSWORDS.get(username)
    if expected is None or not hmac.compare_digest(expected, _hash_pw(password, _SALT)):
        raise OAuthError("access_denied", "invalid username or password", 401)
    code = secrets.token_urlsafe(32)
    _codes[code] = {"username": username, "client_id": client_id, "redirect_uri": redirect_uri,
                    "scopes": scopes, "challenge": code_challenge, "expires": time.time() + CODE_TTL_S}
    return code


def exchange_code(code: str, client_id: str, redirect_uri: str, code_verifier: str) -> dict:
    """Token endpoint, grant_type=authorization_code."""
    grant = _codes.pop(code, None)               # pop = single use, even if it then fails
    if grant is None or grant["expires"] < time.time():
        raise OAuthError("invalid_grant", "code is invalid, expired or already used")
    if grant["client_id"] != client_id or grant["redirect_uri"] != redirect_uri:
        raise OAuthError("invalid_grant", "client_id/redirect_uri do not match the authorization request")
    if not hmac.compare_digest(pkce_challenge(code_verifier), grant["challenge"]):
        raise OAuthError("invalid_grant", "PKCE verification failed (wrong code_verifier)")
    return issue_access_token(grant["username"], grant["scopes"], client_id)


def issue_access_token(username: str, scopes: set[str], client_id: str,
                       ttl_s: int = ACCESS_TOKEN_TTL_S) -> dict:
    u, now = USERS[username], int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": u["sub"], "client_id": client_id,
              "iat": now, "nbf": now, "exp": now + ttl_s, "jti": secrets.token_hex(8),
              "scope": " ".join(sorted(scopes)), "name": u["name"], "roles": [u["role"]]}
    token = jwt.encode(claims, SECRET, algorithm="HS256", headers={"typ": "at+jwt"})
    return {"access_token": token, "token_type": "Bearer", "expires_in": ttl_s,
            "scope": claims["scope"]}


# ─────────────────────────────────────────────────────────────────────────────
# Resource server: verify + RBAC
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class Principal:
    """The authenticated caller, built ONLY from a verified token."""
    id: str
    name: str
    role: str
    scopes: set[str]
    permissions: set[str] = field(default_factory=set)

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def doc_scopes(self) -> set[str]:
        """RAG scopes this caller may search, e.g. {"general", "hr-confidential"}."""
        return {p.removeprefix("docs:read:") for p in self.permissions if p.startswith("docs:read:")}

    @property
    def allowed_tools(self) -> set[str]:
        return {p.removeprefix("tool:") for p in self.permissions if p.startswith("tool:")}


class AuthError(Exception):
    def __init__(self, status: int, error: str, description: str):
        super().__init__(description)
        self.status, self.error, self.description = status, error, description


def verify_token(token: str) -> Principal:
    try:
        claims = jwt.decode(token, SECRET, algorithms=ALGORITHMS, audience=AUDIENCE, issuer=ISSUER,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.ExpiredSignatureError:
        raise AuthError(401, "invalid_token", "token expired")
    except jwt.InvalidTokenError as e:            # bad signature, alg, aud, iss, format...
        raise AuthError(401, "invalid_token", f"token rejected: {e}")

    role = (claims.get("roles") or ["none"])[0]
    scopes = set(claims.get("scope", "").split())
    granted = ROLE_PERMS.get(role, set())          # deny by default for unknown roles
    # effective = what the ROLE allows ∩ what the token's SCOPES allow
    effective = {p for p in granted
                 if SCOPE_FOR_PERMISSION_PREFIX.get(p, DEFAULT_SCOPE) in scopes}
    return Principal(id=claims["sub"], name=claims.get("name", claims["sub"]), role=role,
                     scopes=scopes, permissions=effective)
