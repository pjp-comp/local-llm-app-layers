"""Stage 5: the HelpDesk HTTP API, protected with OAuth 2.1-style tokens + RBAC.

One FastAPI app plays two roles (in production these are separate systems):
  /oauth/authorize, /oauth/token  → demo AUTHORIZATION SERVER  (see auth.py)
  /me, /ask, /leave/{id}          → RESOURCE SERVER (our API)

Run:   python app/stage5_rbac_oauth.py serve        (http://127.0.0.1:8000/docs)
Demo:  python app/stage5_rbac_oauth.py demo

Where authorization is enforced (docs/05-rbac-oauth §3.7):
  1. every request: verify_token()  → Principal (identity ONLY from the token)
  2. RAG: retrieval filtered to principal.doc_scopes BEFORE ranking
  3. tools: only permitted tools are offered, and re-checked on execution;
     employee_id is injected from the token (stage 4), never from the model
  4. write actions need explicit confirmation (allow_actions=true)
  5. plain REST endpoints check permissions in code (/leave/{id})
"""
import json
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp import Client
from pydantic import BaseModel, Field

import auth
from rag import Index
from stage4_mcp_tools import Agent, User, pending_actions_reply, result_text, server_params


@asynccontextmanager
async def lifespan(app: FastAPI):
    # One MCP connection + one RAG index for the whole process.
    async with Client(server_params()) as mcp:
        app.state.mcp = mcp
        app.state.index, _ = Index.load_or_build()
        yield


app = FastAPI(title="HelpDesk Buddy API (stage 5)", lifespan=lifespan)


# ─────────────────────────────────────────────────────────────────────────────
# Error mapping
# ─────────────────────────────────────────────────────────────────────────────
@app.exception_handler(auth.OAuthError)
async def oauth_error(_: Request, e: auth.OAuthError):
    # RFC 6749 §5.2 error shape; token responses must not be cached
    return JSONResponse({"error": e.error, "error_description": e.description}, status_code=e.status,
                        headers={"Cache-Control": "no-store"})


@app.exception_handler(auth.AuthError)
async def auth_error(_: Request, e: auth.AuthError):
    # RFC 6750 §3: tell the client WHY via WWW-Authenticate
    return JSONResponse({"error": e.error, "error_description": e.description}, status_code=e.status,
                        headers={"WWW-Authenticate": f'Bearer error="{e.error}", '
                                                     f'error_description="{e.description[:80]}"'})


# ─────────────────────────────────────────────────────────────────────────────
# Authorization server endpoints (demo IdP)
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/oauth/authorize", response_class=HTMLResponse, tags=["oauth (demo IdP)"])
def authorize_form(response_type: str, client_id: str, redirect_uri: str, scope: str, state: str,
                   code_challenge: str, code_challenge_method: str = "S256"):
    """Step 1: the browser lands here; we show a login form (validate the client FIRST)."""
    if response_type != "code":
        raise auth.OAuthError("unsupported_response_type", "only response_type=code is supported")
    auth.check_client(client_id, redirect_uri, scope)
    hidden = "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in {
        "client_id": client_id, "redirect_uri": redirect_uri, "scope": scope, "state": state,
        "code_challenge": code_challenge, "code_challenge_method": code_challenge_method}.items())
    return f"""<!doctype html><title>Acme login (demo)</title>
<h2>Acme Corp sign-in (demo IdP)</h2>
<p><b>{escape(client_id)}</b> wants: <code>{escape(scope)}</code></p>
<form method="post">{hidden}
  <input name="username" placeholder="username (priya, alex, sam, casey)">
  <input name="password" type="password" placeholder="password (&lt;username&gt;-pass)">
  <button>Sign in &amp; allow</button></form>"""


@app.post("/oauth/authorize", tags=["oauth (demo IdP)"])
def authorize_submit(username: str = Form(), password: str = Form(), client_id: str = Form(),
                     redirect_uri: str = Form(), scope: str = Form(), state: str = Form(),
                     code_challenge: str = Form(), code_challenge_method: str = Form("S256")):
    """Step 2: user authenticated + consented → redirect back with a one-time code."""
    code = auth.authorize(username, password, client_id, redirect_uri, scope,
                          code_challenge, code_challenge_method)
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)


@app.post("/oauth/token", tags=["oauth (demo IdP)"])
def token(grant_type: str = Form(), code: str = Form(), redirect_uri: str = Form(),
          client_id: str = Form(), code_verifier: str = Form()):
    """Step 3: client swaps code + PKCE verifier for an access token."""
    if grant_type != "authorization_code":
        raise auth.OAuthError("unsupported_grant_type", "only authorization_code is supported")
    return JSONResponse(auth.exchange_code(code, client_id, redirect_uri, code_verifier),
                        headers={"Cache-Control": "no-store"})


# ─────────────────────────────────────────────────────────────────────────────
# Resource server
# ─────────────────────────────────────────────────────────────────────────────
bearer = HTTPBearer(auto_error=False)


def current_principal(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> auth.Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise auth.AuthError(401, "invalid_request", "missing bearer token")
    return auth.verify_token(creds.credentials)


@app.get("/me", tags=["api"])
def me(p: auth.Principal = Depends(current_principal)):
    return {"id": p.id, "name": p.name, "role": p.role, "scopes": sorted(p.scopes),
            "permissions": sorted(p.permissions), "doc_scopes": sorted(p.doc_scopes),
            "tools": sorted(p.allowed_tools)}


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    allow_actions: bool = Field(False, description="confirm write actions (e.g. create_ticket)")


@app.post("/ask", tags=["api"])
async def ask(body: AskRequest, request: Request, p: auth.Principal = Depends(current_principal)):
    agent = Agent(request.app.state.mcp, User(p.id, p.name, p.role), request.app.state.index,
                  confirm=lambda name, args: body.allow_actions,
                  doc_scopes=p.doc_scopes, allowed_tools=p.allowed_tools)
    agent.decline_message = ("ERROR: NOT DONE - this action needs the user's confirmation. Tell the "
                             "user to confirm, and the request will be re-sent with allow_actions=true.")
    await agent.load_tools()
    answer = await agent.ask(body.question, verbose=False)
    # Don't let the LLM narrate side effects. In tests it said "I've created a
    # ticket" right after the tool returned NOT DONE. When an action awaits
    # confirmation, the HOST writes the reply from structured data instead.
    answer = pending_actions_reply(agent.trace) or answer
    return {"user": {"id": p.id, "role": p.role}, "answer": answer,
            "offered_tools": sorted(agent.tools), **agent.trace}


@app.get("/leave/{employee_id}", tags=["api"])
async def leave(employee_id: str, request: Request, p: auth.Principal = Depends(current_principal)):
    """Plain REST endpoint (no LLM): authorization is ordinary code."""
    own = employee_id == p.id
    if not ((own and p.can("leave:read:self")) or p.can("leave:read:any")):
        raise HTTPException(403, "you may only view your own leave balance")
    result = await request.app.state.mcp.call_tool("get_leave_balance", {"employee_id": employee_id})
    if result.is_error:
        raise HTTPException(404, result_text(result))
    return result.structured_content or json.loads(result_text(result))


@app.get("/health", tags=["api"])
def health():
    return {"ok": True}
