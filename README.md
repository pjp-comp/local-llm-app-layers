# HelpDesk Buddy: Learning the 8 Layers of an LLM App with Ollama

A small internal-assistant app built one layer at a time, fully local.

- 📍 Plan: [ROADMAP.md](ROADMAP.md)
- 📚 Concept guides: [docs/](docs/README.md) · [Glossary](docs/GLOSSARY.md)
- 🛠️ What to build next: [10 example applications](docs/APPLICATIONS.md)

## Prerequisites

- **Python 3.13** (the version this was built and tested with)
- **[Ollama](https://ollama.com/download)**, running locally (the desktop app, or `ollama serve`)
- **The models**, downloaded once:

  ```bash
  ollama pull llama3.1:8b        # main model: answers, tools, grounding judge
  ollama pull llama3.2:3b        # small model: intent judge, greetings
  ollama pull qwen3:1.7b         # tiny model: router comparison (stage 7)
  ollama pull nomic-embed-text   # embeddings: RAG, router, semantic cache
  ```
- **Memory:** built on a 16 GB Mac. Expect 5–30 s per answer, and longer while a
  model loads. With less RAM, use `CHAT_MODEL=llama3.2:3b` (lower quality).

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app/stage0_check.py          # verifies Ollama, models and sample data
pytest                              # 39 fast tests, no models needed
```

**Quick start (the finished app):** `python app/final/server.py`, then open
http://127.0.0.1:8000 and sign in as `priya` / `priya-pass`.

**To learn it step by step:** for each layer, read the guide in [docs/](docs/README.md),
run its stage below, change one thing, and tick the guide's checklist.

## Stages

| Stage | Run | Layer | Status |
|---|---|---|---|
| 0 | `python app/stage0_check.py` | Setup check | ✅ |
| 1 | `python app/stage1_api_call.py demo` / `chat` | [API call](docs/01-api-call/README.md) | ✅ |
| 2 | `python app/stage2_system_prompt.py compare` / `chat` / `show` / `modelfile` | [System prompt](docs/02-system-prompt/README.md) | ✅ |
| 3 | `python app/stage3_rag.py index` / `search "…"` / `ask "…"` / `compare` / `chat` | [RAG](docs/03-rag/README.md) | ✅ |
| 4 | `python app/stage4_mcp_tools.py inspect` / `demo` / `ask "…"` / `chat --user priya\|alex\|sam` | [MCP tools](docs/04-mcp-tools/README.md) | ✅ |
| 5 | `python app/stage5_rbac_oauth.py demo` / `serve` / `token <user>` | [RBAC + OAuth](docs/05-rbac-oauth/README.md) | ✅ |
| 6 | `python app/stage6_guardrails.py demo` / `check "…"` / `chat` | [Guardrails](docs/06-guardrails/README.md) | ✅ |
| 7 | `python app/stage7_cache_router.py demo` / `route "…"` / `chat` / `stats` / `clear` | [Cache + Router](docs/07-cache-router/README.md) | ✅ |
| 8 | `python app/stage8_observability_evals.py eval` / `compare A B` / `retrieval` / `judges` / `traces` / `metrics` / `ask "…"` | [Observability + Evals](docs/08-observability-evals/README.md) | ✅ |
| **Final** | `python app/final/server.py` → http://127.0.0.1:8000 · `python app/final/smoke_test.py` | [All 8 layers in one app](app/final/README.md) | ✅ |

## Project layout

```
app/
  config.py                  shared settings (models, Ollama URL, options); override via env vars
  llm.py                     shared streaming chat helper with metrics (used from stage 2 on)
  prompts.py                 load + render versioned prompt templates ({{variables}})
  rag.py                     chunk by heading, embed, numpy index (auto-rebuilt), scoped retrieval
  prompts/                   helpdesk_system.v1/v2 (stage 2), helpdesk_rag.v1 (stage 3), helpdesk_agent.v1/v2 (stage 4), helpdesk_faq.v1 (stage 7)
  data/handbook/             sample company policies (fictional "Acme Corp")
    hr-confidential/         HR-admin-only docs (used for RBAC in stage 5)
  stage0_check.py
  stage1_api_call.py         raw HTTP: request/response, streaming, statelessness, temperature, JSON
  stage2_system_prompt.py    no prompt vs v1 vs v2; chat with prompt; Modelfile SYSTEM
  stage3_rag.py              retrieval scores, grounded + cited answers, stage 2 vs 3 comparison
  mcp_server/helpdesk_server.py  MCP server: leave balance, tickets (SQLite), handbook:// resources
  stage4_mcp_tools.py        MCP host: tool loop, identity injection, confirm write tools, agentic RAG
  auth.py                    demo OAuth server (code + PKCE, JWT) + token verification + RBAC
  stage5_api.py              FastAPI: /oauth/*, /me, /ask (role-filtered RAG + tools), /leave/{id}
  stage5_rbac_oauth.py       demo: login flow, 11 attack checks, RBAC checks; serve; token
  guardrails.py              input (size, injection regex, PII mask, intent judge) + output checks
  stage6_guardrails.py       guarded assistant; 16 labelled attack/benign cases, scored
  router.py                  embedding-kNN router: greeting (3B) | faq (8B, cacheable) | agent (8B + tools)
  cache.py                   SQLite response cache: exact + semantic (3 gates), namespaced by permissions
  stage7_cache_router.py     cache + router around stage 6; 19 scripted cases incl. RBAC and fallback
  tracing.py                 spans in SQLite (OTel GenAI attribute names), PII-redacted, content opt-in
  evals/golden.jsonl         36 hand-written eval cases, 11 types (fresh wording)
  evals/grounding_labels.jsonl  18 human-labelled answers to validate the grounding judge
  stage8_observability_evals.py  eval runner (scores from traces), compare/regression gate, metrics
  final/server.py            the final app: one FastAPI server, all 8 layers (+ rate limit, feedback, ops endpoints)
  final/static/index.html    browser chat: OAuth code + PKCE in the page, answers rendered as text only
  final/smoke_test.py        17 end-to-end checks through the real API
tests/                       pytest: 39 fast unit tests (no LLM) + `-m llm` golden-set gate
docs/                        one concept guide per layer, plus GLOSSARY.md and APPLICATIONS.md
.github/workflows/tests.yml  runs the unit tests on every push
```

Demo users (stage 5+): `priya`, `alex` (employee), `sam` (hr_admin), `casey` (contractor); password = `<username>-pass`. Fictional data, demo only.

## Tests

```bash
pytest                 # 39 unit tests, no LLM, ~1 s
pytest -m llm          # golden set + retrieval through real models (slow, ~10 min)
```

Switch models without editing code: `CHAT_MODEL=llama3.2:3b python app/stage1_api_call.py chat`
