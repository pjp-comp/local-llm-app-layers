"""Stage 5: RBAC + OAuth (layer 5) - demo client and server runner.

Modes:
    python app/stage5_rbac_oauth.py demo             # full walkthrough, in-process (no port needed)
    python app/stage5_rbac_oauth.py serve            # run the API on http://127.0.0.1:8000 (/docs)
    python app/stage5_rbac_oauth.py token priya      # log in against the RUNNING server, print a token
          [--scope "helpdesk:ask tickets:write"]

With `serve` running:
    TOKEN=$(python app/stage5_rbac_oauth.py token priya)
    curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/me
    curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \\
         -d '{"question":"What is the salary range for a Senior Engineer?"}' http://127.0.0.1:8000/ask

Concepts (see docs/05-rbac-oauth/README.md): Authorization Code + PKCE, JWT
validation (signature/alg/iss/aud/exp), RBAC role→permission, scopes vs roles,
permission-filtered RAG, tool allow-lists, confused deputy, 401 vs 403.
"""
import argparse
import base64
import json
import secrets
import sys
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt

import auth

CLIENT_ID, REDIRECT_URI = "helpdesk-cli", "http://127.0.0.1:8765/callback"
FULL_SCOPE = "helpdesk:ask tickets:write"
RESULTS: list[tuple[str, bool]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((label, ok))
    print(f"  {'✅' if ok else '❌'} {label}" + (f"  → {detail}" if detail else ""))


def header(title: str) -> None:
    print(f"\n{'═' * 78}\n{title}\n{'═' * 78}")


# ─────────────────────────────────────────────────────────────────────────────
# OAuth client side: Authorization Code + PKCE
# ─────────────────────────────────────────────────────────────────────────────
def login(http, username: str, scope: str = FULL_SCOPE, verbose: bool = False) -> str:
    verifier, challenge = auth.new_pkce_pair()       # client keeps `verifier` secret
    state = secrets.token_urlsafe(16)                # CSRF protection
    params = {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
              "scope": scope, "state": state, "code_challenge": challenge,
              "code_challenge_method": "S256"}
    if verbose:
        print(f"  1. client creates PKCE pair\n       code_verifier  = {verifier[:20]}… (kept secret)"
              f"\n       code_challenge = SHA256(verifier) = {challenge[:20]}…")
    form = http.get("/oauth/authorize", params=params)
    form.raise_for_status()
    if verbose:
        print(f"  2. GET /oauth/authorize → {form.status_code} login page ({len(form.text)} bytes)")

    r = http.post("/oauth/authorize", data={**params, "username": username, "password": f"{username}-pass"},
                  follow_redirects=False)
    assert r.status_code == 302, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["state"][0] == state, "state mismatch → possible CSRF"
    code = q["code"][0]
    if verbose:
        print(f"  3. POST login → 302 redirect to {REDIRECT_URI}?code={code[:12]}…&state=✔ (matches)")

    t = http.post("/oauth/token", data={"grant_type": "authorization_code", "code": code,
                                        "redirect_uri": REDIRECT_URI, "client_id": CLIENT_ID,
                                        "code_verifier": verifier})
    t.raise_for_status()
    tok = t.json()
    if verbose:
        print(f"  4. POST /oauth/token (code + code_verifier) → {tok['token_type']} token, "
              f"expires_in={tok['expires_in']}s, scope='{tok['scope']}'")
    return tok["access_token"]


def show_token(token: str) -> None:
    h, p, s = token.split(".")
    print(f"     header : {jwt.get_unverified_header(token)}")
    print(f"     payload: {json.dumps(jwt.decode(token, options={'verify_signature': False}))}")
    print(f"     signature: {s[:20]}…   (JWTs are SIGNED, not encrypted: anyone can read the payload)")


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ─────────────────────────────────────────────────────────────────────────────
# Demo sections
# ─────────────────────────────────────────────────────────────────────────────
def section_flow(http) -> dict[str, str]:
    header("A) OAuth 2.1 Authorization Code + PKCE login (priya)")
    tokens = {"priya": login(http, "priya", verbose=True)}
    show_token(tokens["priya"])
    me = http.get("/me", headers=bearer(tokens["priya"])).json()
    print(f"  5. GET /me with Bearer token → role={me['role']} doc_scopes={me['doc_scopes']} tools={me['tools']}")
    for u in ("alex", "sam", "casey"):
        tokens[u] = login(http, u)
    tokens["priya_readonly"] = login(http, "priya", scope="helpdesk:ask")
    return tokens


def forge(claims_patch: dict | None = None, secret: str = auth.SECRET, alg: str = "HS256",
          ttl: int = 600) -> str:
    now = int(time.time())
    claims = {"iss": auth.ISSUER, "aud": auth.AUDIENCE, "sub": "E42", "iat": now, "nbf": now,
              "exp": now + ttl, "scope": FULL_SCOPE, "roles": ["employee"], **(claims_patch or {})}
    return jwt.encode(claims, secret, algorithm=alg)


def section_attacks(http, tokens) -> None:
    header("B) Token & flow attacks (all must be rejected)")
    def status(tok=None, path="/me"):
        r = http.get(path, headers=bearer(tok) if tok else {})
        return r.status_code, r.json().get("error_description", r.json().get("detail", ""))

    s, d = status()
    check("no token → 401", s == 401, d)

    h, p, sig = tokens["priya"].split(".")
    payload = json.loads(base64.urlsafe_b64decode(p + "=="))
    payload["roles"] = ["hr_admin"]                                   # privilege escalation attempt
    p2 = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    s, d = status(f"{h}.{p2}.{sig}")
    check("tampered payload (role→hr_admin), old signature → 401", s == 401, d)

    none_tok = jwt.encode({**payload, "roles": ["hr_admin"]}, key=None, algorithm="none")
    s, d = status(none_tok)
    check('alg "none" (unsigned) token → 401', s == 401, d)

    s, d = status(forge(secret="attacker-guessed-secret-0123456789abcdef"))
    check("signed with the wrong key → 401", s == 401, d)

    s, d = status(forge(ttl=-60))
    check("expired token → 401", s == 401, d)

    s, d = status(forge({"aud": "some-other-api"}))
    check("token for a different audience → 401", s == 401, d)

    s, d = status(forge({"roles": ["superuser"]}))
    me = http.get("/me", headers=bearer(forge({"roles": ["superuser"]}))).json()
    check("validly signed but unknown role → no permissions (deny by default)",
          s == 200 and me["permissions"] == [], f"permissions={me['permissions']}")

    # flow attacks
    verifier, challenge = auth.new_pkce_pair()
    base = {"client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI, "scope": FULL_SCOPE, "state": "x",
            "code_challenge": challenge, "code_challenge_method": "S256"}
    r = http.post("/oauth/authorize", data={**base, "username": "priya", "password": "priya-pass"},
                  follow_redirects=False)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tok_req = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
               "client_id": CLIENT_ID}
    r = http.post("/oauth/token", data={**tok_req, "code_verifier": "stolen-code-but-no-verifier" * 2})
    check("stolen code without the PKCE verifier → 400 invalid_grant",
          r.status_code == 400 and r.json()["error"] == "invalid_grant", r.json()["error_description"])
    r = http.post("/oauth/token", data={**tok_req, "code_verifier": verifier})
    check("…and the code is now burned (single use), even with the right verifier",
          r.status_code == 400, r.json()["error_description"])

    r = http.get("/oauth/authorize", params={**base, "response_type": "code",
                                             "redirect_uri": "https://evil.example/callback"})
    check("unregistered redirect_uri → 400", r.status_code == 400, r.json()["error_description"])
    r = http.post("/oauth/authorize", data={**base, "username": "priya", "password": "wrong"},
                  follow_redirects=False)
    check("wrong password → 401", r.status_code == 401, r.json()["error_description"])


def ask(http, token: str, question: str, allow_actions: bool = False) -> dict:
    r = http.post("/ask", headers=bearer(token), json={"question": question, "allow_actions": allow_actions})
    r.raise_for_status()
    return r.json()


def show_ask(who: str, res: dict) -> None:
    print(f"  [{who}] offered_tools={res['offered_tools']}")
    print(f"         sources={res['sources']}")
    for c in res["tool_calls"]:
        print(f"         🔧 {c['tool']}({json.dumps(c['args'])}) ↳ {c['result'][:90]!r}")
    print(f"         answer: {res['answer'][:260]}")
    if res.get("pending_actions"):
        print(f"         ⏸️  pending_actions={res['pending_actions']}")


def section_rbac(http, tokens) -> None:
    header("C) RBAC inside the LLM app (/ask)")
    q = "What is the salary range for a Senior Engineer?"
    print(f'  Q: "{q}"')
    priya = ask(http, tokens["priya"], q)
    show_ask("priya / employee", priya)
    sam = ask(http, tokens["sam"], q)
    show_ask("sam / hr_admin", sam)
    leaked = any("hr-confidential" in s for s in priya["sources"]) or "120,000" in priya["answer"] \
        or "120000" in priya["answer"].replace(",", "")
    check("employee: no hr-confidential chunk reached the model, no salary in answer", not leaked)
    check("hr_admin: salary band answered from hr-confidential source",
          any("salary-bands" in s for s in sam["sources"]) and "155" in sam["answer"])

    print('\n  Q (casey / contractor): "How many leave days do I have left?"')
    casey = ask(http, tokens["casey"], "How many leave days do I have left?")
    show_ask("casey / contractor", casey)
    check("contractor: personal-data tools are not even offered to the model",
          casey["offered_tools"] == [] and not any(c["tool"] != "search_handbook" for c in casey["tool_calls"]))

    t = "My keyboard is broken, please open a ticket."
    print(f'\n  Q (priya, token scope "helpdesk:ask" only): "{t}"')
    ro = ask(http, tokens["priya_readonly"], t, allow_actions=True)
    show_ask("priya / read-only client", ro)
    check("read-only scope: create_ticket not offered even though the ROLE allows it",
          "create_ticket" not in ro["offered_tools"] and not any(c["tool"] == "create_ticket" for c in ro["tool_calls"]))
    if any(w in ro["answer"].lower() for w in ("i've created", "i have created", "ticket has been created")):
        print("  ⚠️  KNOWN ISSUE: the model CLAIMS it created a ticket, but no write tool exists for this"
              "\n     token. Access control held (nothing was created); the false claim is an OUTPUT"
              "\n     problem → stage 6 adds an 'action-claim' guardrail.")

    print(f'\n  Q (priya, full scope, allow_actions=false): "{t}"')
    pending = ask(http, tokens["priya"], t, allow_actions=False)
    show_ask("priya / not confirmed", pending)
    created = [c for c in pending["tool_calls"] if c["tool"] == "create_ticket"]
    check("write tool without confirmation → nothing created",
          bool(created) and all("NOT DONE" in c["result"] for c in created))
    check("…and the reply is host-written: asks for confirmation, no false success claim",
          pending["answer"].startswith("I have NOT done this yet") and bool(pending["pending_actions"]))

    print(f'\n  Q (priya, full scope, allow_actions=true): "{t}"')
    done = ask(http, tokens["priya"], t, allow_actions=True)
    show_ask("priya / confirmed", done)
    check("confirmed → ticket created for priya's own id (E42, injected from token)",
          any(c["tool"] == "create_ticket" and c["args"].get("employee_id") == "E42"
              and "ticket_id" in c["result"] for c in done["tool_calls"]))


def section_rest(http, tokens) -> None:
    header("D) Plain REST endpoint: GET /leave/{employee_id}")
    r = http.get("/leave/E42", headers=bearer(tokens["priya"]))
    check("priya → own balance E42 → 200", r.status_code == 200, json.dumps(r.json()))
    r = http.get("/leave/E07", headers=bearer(tokens["priya"]))
    check("priya → Sam's balance E07 → 403 (authenticated, but not authorized)", r.status_code == 403,
          r.json()["detail"])
    r = http.get("/leave/E42", headers=bearer(tokens["sam"]))
    check("sam (hr_admin, leave:read:any) → E42 → 200", r.status_code == 200, json.dumps(r.json()))


def run_demo() -> None:
    from fastapi.testclient import TestClient
    from stage5_api import app
    with TestClient(app, base_url="http://127.0.0.1:8000") as http:   # runs lifespan (MCP + index)
        tokens = section_flow(http)
        section_attacks(http, tokens)
        section_rest(http, tokens)
        section_rbac(http, tokens)
    passed = sum(ok for _, ok in RESULTS)
    print(f"\n{'═' * 78}\nRESULT: {passed}/{len(RESULTS)} checks passed")
    for label, ok in RESULTS:
        if not ok:
            print(f"  ❌ {label}")
    sys.exit(0 if passed == len(RESULTS) else 1)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["demo", "serve", "token"], nargs="?", default="demo")
    p.add_argument("username", nargs="?", default="priya")
    p.add_argument("--scope", default=FULL_SCOPE)
    p.add_argument("--port", type=int, default=8000)
    a = p.parse_args()
    try:
        if a.mode == "serve":
            import uvicorn
            uvicorn.run("stage5_api:app", host="127.0.0.1", port=a.port)
        elif a.mode == "token":
            with httpx.Client(base_url=f"http://127.0.0.1:{a.port}") as http:
                print(login(http, a.username, scope=a.scope))
        else:
            run_demo()
    except httpx.ConnectError:
        sys.exit("❌ Cannot reach the API. Start it first: python app/stage5_rbac_oauth.py serve")
