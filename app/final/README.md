# HelpDesk Buddy: the final app

All 8 layers behind one HTTP API, with a small browser chat page. Everything
runs locally: Ollama models, an MCP tool server, SQLite and FastAPI.

```bash
python app/final/server.py         # → http://127.0.0.1:8000   (API docs: /docs)
python app/final/smoke_test.py     # end-to-end check through the real API (exit 0 = pass)
```

Sign in as `priya` or `alex` (employees), `sam` (HR admin) or `casey`
(contractor). The password is `<username>-pass`. All data is fictional.

> The demo signs tokens with a built-in dev secret. Set `AUTH_SECRET` before
> running it anywhere other than your own machine.

---

## One request through the 8 layers

```
Browser (static/index.html)
 │  OAuth 2.1 code + PKCE, public client "helpdesk-web" ─────────────────── 5  auth.py
 ▼
POST /api/ask  (Bearer token)
 ├─ verify_token → Principal (role ∩ scopes = permissions) ─────────────── 5  auth.py
 ├─ per-user rate limit (10 / min) ─────────────────────────────────────── 6  OWASP LLM10
 └─ trace("ask") ──────────────────────────────────────────────────────── 8  tracing.py
     └─ SmartAssistant.ask ─────────────────────────────────────────────── 7  stage7_cache_router.py
         ├─ free input guards: size, injection regex, PII mask ─────────── 6  guardrails.py
         ├─ exact cache (namespace = permissions + versions) ── hit → done  7  cache.py
         ├─ 1 embedding (shared by router, cache, retrieval) ───────────── 3  rag.py
         ├─ intent judge (llama3.2:3b) ─────────────────────── block → done 6  guardrails.py
         ├─ router (embedding kNN) ─────────────────────────────────────── 7  router.py
         │   ├─ greeting → llama3.2:3b
         │   ├─ faq → semantic cache (3 gates) → RAG (scoped) → llama3.1:8b
         │   │        → output guards → store if clean ──────────────── 1/2/3/6/7
         │   └─ agent → stage 6/4 agent: MCP tools, identity injected,
         │             write actions need confirmation ───────────────── 4  stage4_mcp_tools.py
         └─ output guards: action claims, credential requests, prompt
            leaks, PII, grounding judge (llama3.1:8b) ─────────────────── 6  guardrails.py
 ◄─ {answer, path, sources, tools, seconds, trace_id}
POST /api/feedback  👍/👎 stored on the trace (only for your own traces) ─── 8
GET  /api/admin/metrics, /api/admin/traces/{id}  (needs ops:read = hr_admin) 8
```

| Layer | What it does here | Module | Guide |
|---|---|---|---|
| 1 API call | Raw `/api/chat` calls with fixed `num_ctx`, `keep_alive`, `num_predict` caps | `config.py`, `stage7_cache_router.generate` | [01](../../docs/01-api-call/README.md) |
| 2 System prompt | Versioned prompts; the cache-friendly FAQ prompt puts its static part first | `prompts/`, `prompts.py` | [02](../../docs/02-system-prompt/README.md) |
| 3 RAG | Heading chunks, `nomic-embed-text`, permission filter **before** ranking | `rag.py` | [03](../../docs/03-rag/README.md) |
| 4 MCP tools | Leave balance and tickets over MCP; the host injects `employee_id`; write actions need confirmation | `mcp_server/`, `stage4_mcp_tools.py` | [04](../../docs/04-mcp-tools/README.md) |
| 5 RBAC + OAuth | Code + PKCE, short JWTs, role ∩ scope, scoped docs and tools | `auth.py`, `stage5_api.py` | [05](../../docs/05-rbac-oauth/README.md) |
| 6 Guardrails | Regex first, then LLM judges that fail closed; host-written replies for pending actions; rate limit | `guardrails.py`, `final/server.py` | [06](../../docs/06-guardrails/README.md) |
| 7 Cache + Router | Exact and semantic cache with 3 gates; kNN router; fallback model | `cache.py`, `router.py` | [07](../../docs/07-cache-router/README.md) |
| 8 Observability + Evals | Spans with OTel GenAI names, feedback, metrics; golden-set gate | `tracing.py`, `stage8_observability_evals.py` | [08](../../docs/08-observability-evals/README.md) |

## Security notes (what the final app adds)

- **The browser is a public client.** It has no secret; PKCE (S256) protects the
  authorization code, `state` is checked on the redirect, and the token lives
  only in `sessionStorage`.
- **Model output is never rendered as HTML.** The page inserts answers with
  `textContent`, so an answer shaped by a poisoned document can't run script in
  the page (OWASP LLM05, improper output handling).
- **Observability data is sensitive too.** Metrics and traces need `ops:read`
  (`hr_admin` only). Traces hold pseudonymised user ids and PII-redacted
  attributes. Prompt and answer content is recorded only with `TRACE_CONTENT=1`.
- **Feedback is tied to the trace owner.** You can only rate your own answers.
- **Rate limiting.** Each user gets 10 requests per minute (`429` with
  `Retry-After`), because a local model is a shared, slow resource.

## Quality gates

```bash
pytest                                                  # 39 unit tests, no LLM (~1 s)
python app/stage8_observability_evals.py eval --tag x   # golden set (36 cases)
python app/stage8_observability_evals.py compare A.json B.json   # exit 1 on regression
pytest -m llm                                           # golden set as a pytest gate
```

## Limits (deliberately simple)

- **One process:** in-memory rate limits, OAuth codes and MCP session.
  Production needs a shared store (such as Redis) and a real identity provider.
- **No streaming:** answers return when complete, which typically takes 5–30 s
  on local models; cache hits return in milliseconds.
- **The demo identity provider and handbook are fictional.**
