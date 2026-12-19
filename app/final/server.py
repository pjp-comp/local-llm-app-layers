"""HelpDesk Buddy - the final app: all 8 layers behind one HTTP API + a browser chat.

Run:    python app/final/server.py         → http://127.0.0.1:8000  (API docs: /docs)
Smoke:  python app/final/smoke_test.py     (drives the real API end to end)

One request, layer by layer (details: app/final/README.md):

  browser ──OAuth code+PKCE──► /oauth/*                    5  auth.py (demo IdP)
  POST /api/ask  Bearer token ─► verify_token → Principal   5  auth.py
     rate limit per user                                    6  OWASP LLM10 (unbounded consumption)
     trace("ask") ─────────────────────────────────────────  8  tracing.py
       SmartAssistant.ask                                    7  stage7_cache_router.py
         free input guards → exact cache → intent judge     6/7
         router: greeting | faq | agent                     7  router.py
         faq: semantic cache → RAG → 8B → output guards     3/2/1/6
         agent: tools via MCP (identity injected, confirm)  4  stage4_mcp_tools.py
  POST /api/feedback (👍/👎 stored on the trace)            8
  GET  /api/admin/metrics | /api/admin/traces/{id}          8  (needs ops:read → hr_admin)
"""
import os
import sys
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # app/ on the import path

import numpy as np
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from mcp import Client
from pydantic import BaseModel, Field

import auth
import tracing
from cache import CACHE_PATH, ResponseCache
from rag import Index
from stage4_mcp_tools import server_params
from stage5_api import auth_error, authorize_form, authorize_submit, current_principal, oauth_error, token
from stage7_cache_router import SmartAssistant

STATIC = Path(__file__).parent / "static"
RATE_LIMIT = (10, 60.0)          # max requests per window (seconds), per user


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with Client(server_params()) as mcp:       # one MCP session for the process
        index, _ = Index.load_or_build()
        cache_db = Path(os.getenv("HELPDESK_CACHE_DB", str(CACHE_PATH)))   # smoke test uses a fresh one
        app.state.assistant = SmartAssistant(mcp, index, ResponseCache(path=cache_db))
        app.state.calls = defaultdict(deque)          # user id → request timestamps
        yield


app = FastAPI(title="HelpDesk Buddy (final)", version="1.0.0", lifespan=lifespan)

# Layer 5 - reuse the stage 5 authorization server + error mapping (RFC 6749 / 6750 shapes)
app.add_exception_handler(auth.OAuthError, oauth_error)
app.add_exception_handler(auth.AuthError, auth_error)
app.add_api_route("/oauth/authorize", authorize_form, methods=["GET"], response_class=HTMLResponse,
                  tags=["oauth (demo IdP)"])
app.add_api_route("/oauth/authorize", authorize_submit, methods=["POST"], tags=["oauth (demo IdP)"])
app.add_api_route("/oauth/token", token, methods=["POST"], tags=["oauth (demo IdP)"])


def rate_limited(request: Request, p: auth.Principal = Depends(current_principal)) -> auth.Principal:
    """Sliding window per user. Local models are slow: one user must not starve the rest."""
    n, window = RATE_LIMIT
    q, now = request.app.state.calls[p.id], time.monotonic()
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= n:
        raise HTTPException(429, f"rate limit: {n} requests per {window:.0f}s", headers={"Retry-After": "30"})
    q.append(now)
    return p


def ops_reader(p: auth.Principal = Depends(current_principal)) -> auth.Principal:
    if not p.can("ops:read"):
        raise HTTPException(403, "ops:read permission required")
    return p


# ─────────────────────────────────────────────────────────────────────────────
# API
# ─────────────────────────────────────────────────────────────────────────────
class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)      # guardrails enforce the real limit
    allow_actions: bool = Field(False, description="confirm a pending write action (create_ticket)")


@app.post("/api/ask", tags=["api"])
async def ask(body: AskRequest, request: Request, p: auth.Principal = Depends(rate_limited)):
    sa: SmartAssistant = request.app.state.assistant
    with tracing.trace("ask", user=tracing.pseudonymise(p.id), role=p.role, client="final-api") as root:
        trace_id = tracing.current_trace_id()
        t = await sa.ask(p, body.question, allow_actions=body.allow_actions)
        root.update(path=t.path, route=t.route.name if t.route else None, cache=t.cache.split(" →")[0][:60])
    facts = [s for s in tracing.spans_of(trace_id) if s["name"] in {"retrieve", "execute_tool"}]
    return {
        "answer": t.answer,                      # the browser renders this as TEXT, never HTML (LLM05)
        "needs_confirmation": t.answer.startswith("I have NOT done this yet"),
        "path": t.path, "route": t.route.name if t.route else None, "cache": t.cache,
        "seconds": round(t.seconds, 2), "llm_calls": t.llm_calls, "trace_id": trace_id,
        "sources": sorted({c.split("#")[0] for s in facts if s["name"] == "retrieve" for c in s["attrs"].get("chunks", [])}),
        "tools": [s["attrs"].get("gen_ai.tool.name") for s in facts if s["name"] == "execute_tool"],
    }


class Feedback(BaseModel):
    trace_id: str = Field(min_length=6, max_length=32)
    rating: int = Field(description="1 = 👍, -1 = 👎")
    comment: str = Field("", max_length=500)


@app.post("/api/feedback", tags=["api"])
def feedback(body: Feedback, p: auth.Principal = Depends(current_principal)):
    if body.rating not in (1, -1):
        raise HTTPException(422, "rating must be 1 or -1")
    if tracing.trace_owner(body.trace_id) != tracing.pseudonymise(p.id):    # only rate YOUR answers
        raise HTTPException(404, "trace not found")
    tracing.record_feedback(body.trace_id, tracing.pseudonymise(p.id), body.rating, body.comment)
    return {"ok": True}


@app.get("/api/me", tags=["api"])
def me(p: auth.Principal = Depends(current_principal)):
    return {"id": p.id, "name": p.name, "role": p.role, "scopes": sorted(p.scopes),
            "doc_scopes": sorted(p.doc_scopes), "tools": sorted(p.allowed_tools), "ops": p.can("ops:read")}


@app.get("/api/admin/metrics", tags=["ops"])
def metrics(_: auth.Principal = Depends(ops_reader)):
    rows = tracing.db().execute("SELECT name, dur_ms, attrs, parent_id FROM spans").fetchall()
    by: dict[str, list[float]] = defaultdict(list)
    paths: dict[str, int] = defaultdict(int)
    for name, dur, attrs, parent in rows:
        by["request" if parent is None else name].append(dur)
        if parent is None:
            paths[tracing.json.loads(attrs).get("path") or "?"] += 1
    return {"spans": {k: {"count": len(v), "p50_ms": round(float(np.percentile(v, 50))),
                          "p95_ms": round(float(np.percentile(v, 95)))} for k, v in sorted(by.items())},
            "paths": dict(paths), "feedback": tracing.feedback_summary()}


@app.get("/api/admin/traces/{trace_id}", tags=["ops"])
def trace_tree(trace_id: str, _: auth.Principal = Depends(ops_reader)):
    if not tracing.spans_of(trace_id):
        raise HTTPException(404, "trace not found")
    return {"trace_id": trace_id, "tree": tracing.render_tree(trace_id)}


@app.get("/health", tags=["ops"])
def health():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    print("HelpDesk Buddy → http://127.0.0.1:8000   (users: priya, alex, sam, casey; password <user>-pass)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
