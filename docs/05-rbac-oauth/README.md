# 5. RBAC + OAuth: Who Is Asking, and What May They Do?

> **Layer 5 of 8.** Once your assistant can read documents (layer 3) and take
> actions (layer 4), you must control **who** can see **what** and do **what**.
> OAuth answers *"who is this, and what did they authorise?"*. RBAC answers
> *"what is this role allowed to do?"*.

---

## 1. What it is

| Term | Question it answers | Example |
|---|---|---|
| **Authentication (AuthN)** | *Who are you?* | Priya logs in via the company SSO |
| **Authorization (AuthZ)** | *What are you allowed to do?* | Priya (employee) may read the leave policy but not salary bands |
| **OAuth 2.0 / 2.1** | A standard way for an app to obtain an **access token** to call an API on a user's behalf | HelpDesk Buddy's frontend gets a token, then calls our API with it |
| **OpenID Connect (OIDC)** | An identity layer on top of OAuth 2.0 that adds an **ID token** saying who logged in | "This is priya@acme.example, sub=E42" |
| **JWT** | A signed, self-contained token format (RFC 7519) often used for access and ID tokens | `eyJhbGciOi...` |
| **RBAC** | Role-Based Access Control: users → **roles** → **permissions** | `hr_admin` → `docs:read:hr-confidential` |

**Analogy:** OAuth is the **front desk issuing a visitor badge**. The badge
proves who you are and which areas you may enter, and it expires at 6pm. RBAC
is the **rulebook at each door**: "Finance floor: finance and admin badges
only." The guard (your code) checks the badge at **every** door.

---

## 2. Why it matters for LLM apps specifically

LLM apps introduce new ways to leak data or misuse power:

- **RAG leaks:** an employee asks "what's the CEO's salary?" and retrieval
  happily returns a chunk from `hr-confidential/salaries.md`. The model can
  only leak what you put in its prompt, so **filter before retrieval**.
- **Tool abuse:** the model is asked to call `get_leave_balance("E07")` for
  *someone else's* ID. If the tool trusts the model's argument, it leaks data.
- **Prompt-based "security" fails:** "only show salaries to admins" in a
  system prompt is defeated by one jailbreak (layer 6).
- **Caches can leak across users** (layer 7) if the cache key ignores the role.

> 🔑 **Golden rule:** the LLM must **never make authorization decisions**.
> Authorization is enforced in **deterministic code**, using identity from a
> **verified token**, *before* data reaches the model and *before* a tool runs.

---

## 3. How it works

### 3.1 OAuth 2.x roles

| Role | In our app |
|---|---|
| **Resource owner** | The employee (Priya) |
| **Client** | The HelpDesk Buddy UI or CLI |
| **Authorization server (AS)** | Issues tokens: Keycloak, Auth0, Okta, Entra ID, Google… (simulated locally in our app) |
| **Resource server (RS)** | Our HelpDesk API: validates tokens and serves answers |

### 3.2 Grant types (how a client gets a token)

| Grant | Use case | Status |
|---|---|---|
| **Authorization Code + PKCE** | A user logs in through a browser (web, mobile, CLI apps) | ✅ **Recommended** for user-facing apps |
| **Client Credentials** | Machine-to-machine, no user (e.g. a nightly indexing job) | ✅ |
| **Refresh Token** | Get a new access token without logging in again | ✅ |
| Implicit | Token returned in the URL fragment | ❌ Removed in OAuth 2.1 |
| Resource Owner Password | The app collects the user's password directly | ❌ Removed in OAuth 2.1 |

**OAuth 2.1** (an IETF draft) consolidates OAuth 2.0 plus its security best
practices: PKCE required, no implicit or password grants, exact redirect URI
matching. RFC 9700 (*OAuth 2.0 Security Best Current Practice*) documents the
reasoning.

### 3.3 Authorization Code + PKCE flow

```
User        Client (UI)                Authorization Server            Resource Server (our API)
 │  click "Login"  │                              │                              │
 │───────────────► │ generate code_verifier (random)                             │
 │                 │ code_challenge = SHA256(verifier)                           │
 │                 │── redirect: /authorize?client_id&redirect_uri&scope         │
 │                 │            &code_challenge&state ──────────────────────────►│(AS)
 │◄──────────────────────── login page + consent ──────────────│                 │
 │── credentials / MFA ───────────────────────────────────────►│                 │
 │                 │◄── redirect back with ?code=XYZ&state ────│                 │
 │                 │── POST /token (code + code_verifier) ────►│                 │
 │                 │◄── access_token (JWT), refresh_token, id_token              │
 │                 │── GET /ask  Authorization: Bearer <access_token> ──────────►│
 │                 │                              │   validate token, check RBAC │
 │                 │◄──────────────────────────── answer ────────────────────────│
```

**PKCE** (RFC 7636) prevents a stolen authorization code from being exchanged
for a token, because only the original client knows the `code_verifier`.
`state` prevents CSRF.

### 3.4 JWT anatomy

`header.payload.signature`, each part Base64URL-encoded:

```json
// header
{"alg": "RS256", "typ": "JWT", "kid": "key-2026-01"}
// payload (claims)
{
  "iss": "https://auth.acme.example",   // issuer: who signed it
  "sub": "E42",                         // subject: the user
  "aud": "helpdesk-api",                // audience: who it's for
  "exp": 1763650000, "iat": 1763646400, // expiry / issued-at (unix seconds)
  "scope": "helpdesk:ask tickets:create",
  "roles": ["employee"]
}
```

**Validating a JWT, every request, in this order:**
1. Verify the **signature** with the issuer's public key (fetched from its
   JWKS endpoint), using an **allow-list of algorithms**. Never accept
   `alg: none`, and never let the token choose the algorithm.
2. Check `iss` (the expected issuer) and `aud` (it's for *this* API).
3. Check `exp` / `nbf` (not expired, not used too early).
4. Only then read `sub`, `scope` and `roles`.

> JWTs are **signed, not encrypted**. Anyone can read the payload. Never put
> secrets in it.

### 3.5 Scopes vs roles

| | Scopes | Roles |
|---|---|---|
| Meaning | What the **client app** may do on the user's behalf (delegated consent) | What the **user** is allowed to do in the organisation |
| Example | `tickets:create` | `hr_admin` |
| Source | Granted at consent time | User directory or IdP group mapping |

Effective permission = **the user's role allows it AND the token's scope allows it**.

### 3.6 RBAC model (NIST)

```
 Users ──(assigned)──► Roles ──(granted)──► Permissions (action on resource)
  Priya ─────────────► employee ──────────► docs:read:general, tickets:create, leave:read:self
  Sam   ─────────────► hr_admin ──────────► (all of employee) + docs:read:hr-confidential,
                                             leave:read:any
```

- **Hierarchical RBAC:** `hr_admin` *inherits* `employee`'s permissions.
- **Least privilege:** grant the minimum needed.
- **Deny by default:** if no rule allows it, it's denied.
- Alternatives at larger scale: **ABAC** (attribute-based, e.g. department =
  HR and location = EU) and **ReBAC** (relationship-based, e.g. "the manager
  of the ticket owner").

### 3.7 Where to enforce authorization in an LLM app

```
request ─► [1 validate token] ─► user = {sub, roles, scopes}
              │
              ├─► [2 RAG]   retrieve ONLY chunks where chunk.allowed_roles ∩ user.roles ≠ ∅
              │             (filter in the query, before ranking, not after generation)
              │
              ├─► [3 Tools] offer the LLM only the tools this role may use;
              │             at execution, check permission AGAIN and inject identity
              │             from the token (e.g. employee_id = user.sub), not from the model
              │
              ├─► [4 Cache] include the role / permission set in the cache key (layer 7)
              │
              └─► [5 Audit] log who asked what, which docs and tools were used (layer 8)
```

### 3.8 MCP authorization (for remote MCP servers)

When an MCP server is exposed over HTTP, the MCP spec (2026-07-28) defines
authorization based on OAuth 2.1:
- The MCP server is an **OAuth 2.1 resource server**. The MCP client is an
  OAuth client.
- Servers publish **Protected Resource Metadata** (RFC 9728) so clients can
  discover which authorization server to use (via `WWW-Authenticate` on 401).
- Clients send the **`resource`** parameter (RFC 8707) so tokens are bound to
  that server (audience).
- Tokens go in `Authorization: Bearer …`, never in query strings.
- Insufficient scope → HTTP 403 `insufficient_scope`, and the client can step up.
- **Client ID Metadata Documents** are the preferred registration method.
  Dynamic Client Registration is deprecated.
- **stdio** servers should *not* use this flow. They take credentials from the
  environment.

### 3.9 Our learning setup (simulated OAuth)

Running a real authorization server is out of scope for a first build. In
stage 5 we'll:
- create a tiny **local token issuer** endpoint that signs JWTs (HS256 with a
  local secret) for demo users `priya` (employee) and `sam` (hr_admin);
- protect the FastAPI app with **Bearer token validation** exactly as a real
  resource server would;
- apply RBAC to retrieval and tools.

Moving to production would mean swapping the local issuer for a real IdP (e.g.
Keycloak, which runs locally in Docker) and validating RS256 tokens via JWKS.
The rest of the code stays the same.

---

## 4. Design choices and trade-offs

| Choice | Trade-off |
|---|---|
| JWT (self-contained) vs opaque token + introspection | No network call per request vs instant revocation |
| Short vs long token lifetime | Smaller blast radius if stolen vs fewer refreshes |
| RBAC vs ABAC / ReBAC | Simple and auditable vs fine-grained and flexible |
| Pre-retrieval filter vs post-retrieval filter | Secure and correct top-k vs simpler, but leaks into ranking and is easy to get wrong |
| Hide disallowed tools vs show-and-deny | The model can't even try vs a clearer error message |

---

## 5. Common mistakes

1. Trusting the model (or the request body) for the user's identity or role.
2. Putting access rules only in the system prompt.
3. Filtering RAG results **after** generation, or not at all.
4. Decoding a JWT without **verifying** the signature, `aud`, `iss` and `exp`.
5. Accepting `alg: none` or algorithm confusion (HS256 vs RS256).
6. Tools running with a service superuser instead of the end user's permissions.
7. A cache that serves an admin's answer to an employee.
8. Logging raw tokens.

---

## 6. Mini code example (FastAPI + PyJWT + RBAC)

> `pip install fastapi uvicorn pyjwt`

```python
import time, jwt
from fastapi import FastAPI, Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

SECRET, ISSUER, AUDIENCE = "dev-only-secret-change-me", "http://localhost:8000", "helpdesk-api"

USERS = {"priya": {"sub": "E42", "roles": ["employee"]},
         "sam":   {"sub": "E07", "roles": ["hr_admin"]}}

ROLE_PERMS = {
    "employee": {"docs:read:general", "tickets:create", "leave:read:self"},
    "hr_admin": {"docs:read:general", "docs:read:hr-confidential",
                 "tickets:create", "leave:read:self", "leave:read:any"},
}

app = FastAPI()
bearer = HTTPBearer()

# --- simulated authorization server (DEMO ONLY: no password check) ---
@app.post("/token")
def issue_token(username: str):
    u = USERS.get(username) or (_ for _ in ()).throw(HTTPException(401, "unknown user"))
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": u["sub"], "roles": u["roles"],
              "iat": now, "exp": now + 900}                      # 15 minutes
    return {"access_token": jwt.encode(claims, SECRET, algorithm="HS256"),
            "token_type": "Bearer"}

# --- resource server: validate on every request ---
def current_user(creds: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
    try:
        claims = jwt.decode(creds.credentials, SECRET, algorithms=["HS256"],  # allow-list
                            audience=AUDIENCE, issuer=ISSUER)                 # checks exp too
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid token: {e}")
    perms = set().union(*(ROLE_PERMS.get(r, set()) for r in claims["roles"]))
    return {"sub": claims["sub"], "roles": claims["roles"], "perms": perms}

def require(perm: str):
    def check(user=Depends(current_user)):
        if perm not in user["perms"]:
            raise HTTPException(403, f"missing permission {perm}")
        return user
    return check

def allowed_doc_scopes(user) -> set[str]:
    return {p.split(":")[-1] for p in user["perms"] if p.startswith("docs:read:")}

@app.get("/ask")
def ask(q: str, user=Depends(current_user)):
    scopes = allowed_doc_scopes(user)        # e.g. {"general"} or {"general","hr-confidential"}
    # chunks = [c for c in ALL_CHUNKS if c["scope"] in scopes]  ← filter BEFORE retrieval
    return {"user": user["sub"], "searchable_doc_scopes": sorted(scopes), "question": q}

@app.get("/leave/{employee_id}")
def leave(employee_id: str, user=Depends(current_user)):
    if employee_id != user["sub"] and "leave:read:any" not in user["perms"]:
        raise HTTPException(403, "you can only view your own leave")
    return {"employee_id": employee_id, "days_left": 7}
```

Try it:

```bash
uvicorn main:app --reload
TOKEN=$(curl -s -X POST "localhost:8000/token?username=priya" | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -H "Authorization: Bearer $TOKEN" "localhost:8000/ask?q=salary+bands"   # only 'general'
curl -H "Authorization: Bearer $TOKEN" "localhost:8000/leave/E07"            # 403
```

---

### 6.1 Lessons from our build (stage 5)

The full implementation is in [app/auth.py](../../app/auth.py) and
[app/stage5_api.py](../../app/stage5_api.py). Running
`python app/stage5_rbac_oauth.py demo` checks 21 things, including these attacks:

| Attack | Result |
|---|---|
| Edit the payload (`roles: ["hr_admin"]`), keep the old signature | 401: signature verification failed |
| `alg: "none"` unsigned token | 401: algorithm not allowed (allow-list) |
| Wrong key / expired / other audience | 401 each |
| Valid signature, unknown role | 200 but **zero permissions** (deny by default) |
| Stolen authorization code without the PKCE verifier | 400 `invalid_grant`, and the code is burned |
| Unregistered `redirect_uri` | 400 |

What the LLM-specific checks showed:

1. **Pre-retrieval filtering works.** Asked for salary bands, the employee's
   search returned *no results* (the confidential chunks were never ranked),
   while the HR admin got the answer from `hr-confidential/salary-bands.md`.
2. **Scopes and roles are different.** Priya's *role* allows `create_ticket`,
   but a token issued with only `helpdesk:ask` scope means the tool is never
   offered to the model.
3. **⚠️ Access control isn't enough: the model can lie about actions.** In
   two cases, no write tool was available, or the tool returned "NOT DONE –
   needs confirmation". Both times Llama 3.1 still replied "I've created a ticket
   for you". **Fix:** the host, not the LLM, writes the reply for pending
   actions from structured data (`pending_actions`). A claim made when no tool
   was offered at all is an *output* problem, and layer 6 adds a guardrail for it.

## 7. Checklist: you understand this when you can…

- [ ] Explain AuthN vs AuthZ, OAuth vs OIDC, and scopes vs roles.
- [ ] Draw the Authorization Code + PKCE flow and explain PKCE and `state`.
- [ ] List what OAuth 2.1 removes and why.
- [ ] Validate a JWT correctly (signature, alg allow-list, iss, aud, exp).
- [ ] Design an RBAC role → permission table with least privilege and deny-by-default.
- [ ] Name the five enforcement points in an LLM app (token, RAG, tools, cache, audit).
- [ ] Explain why identity must be injected into tools from the token, not from the model.
- [ ] Summarise how MCP authorizes remote servers (RFC 9728, RFC 8707, bearer tokens).

---

## 8. Official sources and further reading

- RFC 6749, *The OAuth 2.0 Authorization Framework*: <https://datatracker.ietf.org/doc/html/rfc6749>
- OAuth 2.1 (IETF draft): <https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/>
- RFC 9700, *OAuth 2.0 Security Best Current Practice*: <https://datatracker.ietf.org/doc/html/rfc9700>
- RFC 7636, *PKCE*: <https://datatracker.ietf.org/doc/html/rfc7636>
- RFC 7519, *JSON Web Token*: <https://datatracker.ietf.org/doc/html/rfc7519>
- RFC 8725, *JWT Best Current Practices*: <https://datatracker.ietf.org/doc/html/rfc8725>
- RFC 9068, *JWT Profile for OAuth 2.0 Access Tokens*: <https://datatracker.ietf.org/doc/html/rfc9068>
- OpenID Connect Core 1.0: <https://openid.net/specs/openid-connect-core-1_0.html>
- oauth.net (community hub by the spec authors): <https://oauth.net/2/>
- NIST, *Role-Based Access Control* project: <https://csrc.nist.gov/projects/role-based-access-control>
- OWASP Authorization Cheat Sheet: <https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html>
- MCP Authorization (2026-07-28): <https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization>
- FastAPI Security docs: <https://fastapi.tiangolo.com/tutorial/security/>
- PyJWT docs: <https://pyjwt.readthedocs.io/>
