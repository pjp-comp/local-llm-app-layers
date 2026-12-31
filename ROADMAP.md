# Roadmap: The 8 Layers of a Production LLM App (with Ollama)

The aim is to learn each layer in the image by **reading a short guide**, then
**adding that layer to one small app** that grows a little at each stage.

```
1 API call → 2 System prompt → 3 RAG → 4 MCP tools
5 RBAC + OAuth → 6 Guardrails → 7 Cache + Router → 8 Observability + Evals
```

Each layer wraps the one before it. By stage 8 you have a small but realistic
architecture:

```
User ─► [5 Auth/RBAC] ─► [6 Input guardrails] ─► [7 Cache?] ─► [7 Router: pick model]
                                                                    │
            [2 System prompt] + [3 Retrieved docs] + [4 Tools] ─► [1 Ollama API call]
                                                                    │
       ◄─ [6 Output guardrails] ◄──────────────────────────────────┘
   (every step is traced by [8 Observability] and scored by [8 Evals])
```

---

## The app we'll build: "HelpDesk Buddy"

An internal company assistant that answers employee questions from a small
**company handbook** (leave policy, IT policy, expenses, and so on) and can take simple
actions such as *check leave balance* or *create an IT ticket*.

The theme is chosen so that every layer has a real job to do:

| Layer | What it does in HelpDesk Buddy |
|---|---|
| 1 API call | Talk to a local Ollama model |
| 2 System prompt | Give it a persona, rules, tone and output format |
| 3 RAG | Answer from the handbook files rather than from the model's memory |
| 4 MCP tools | `get_leave_balance`, `create_ticket` exposed through an MCP server |
| 5 RBAC + OAuth | Employees can't read the `hr-confidential/` docs; only admins can |
| 6 Guardrails | Block prompt injection, mask PII, refuse off-topic requests |
| 7 Cache + Router | Repeated questions are answered from the cache; easy questions go to a small model |
| 8 Observability + Evals | Trace every request; score answers against a test set |

---

## Your local setup (already detected)

| Purpose | Model | Why |
|---|---|---|
| Main chat + tool calling | `llama3.1:8b` | Good quality, supports tool calling |
| Small/fast model (router, guard judge) | `llama3.2:3b` or `qwen3:1.7b` | Cheap and fast |
| Embeddings (RAG, semantic cache) | `nomic-embed-text` | Small, fast (`bge-m3` as an alternative) |

- **Language:** Python 3.13 (already installed)
- **Libraries (added only when a stage needs them):** `requests` → `ollama` →
  `numpy` → `mcp` → `fastapi`, `uvicorn`, `pyjwt` → `pytest`
- **Storage:** plain files + SQLite (no Docker, no cloud services)

---

## Project structure (target)

```
ai_app/
├── ROADMAP.md                  ← this file
├── docs/                       ← concept guides (Phase A)
│   ├── 01-api-call/README.md
│   ├── 02-system-prompt/README.md
│   ├── 03-rag/README.md
│   ├── 04-mcp-tools/README.md
│   ├── 05-rbac-oauth/README.md
│   ├── 06-guardrails/README.md
│   ├── 07-cache-router/README.md
│   └── 08-observability-evals/README.md
├── app/                        ← HelpDesk Buddy (Phase B)
│   ├── data/handbook/          ← sample policy .md files (+ hr-confidential/)
│   ├── stage1_api_call.py
│   ├── stage2_system_prompt.py
│   ├── ...                     ← one runnable file per stage
│   └── final/                  ← stages combined into one clean app
├── requirements.txt
└── README.md                   ← how to run everything
```

Keeping **one file per stage** means you can run any stage on its own and diff
it against the previous one to see exactly what the new layer added.

---

## Phase A: Concept guides (one README per topic)

Every guide uses the same template so they are easy to compare:

1. **What it is**: a plain-English definition plus an analogy
2. **Why it matters**: the problem it solves and what breaks without it
3. **How it works**: a diagram plus the key terms
4. **Design choices and trade-offs**
5. **Common mistakes**
6. **Mini code example** (Ollama)
7. **Checklist**: "you understand this when you can…"
8. **Further reading**

### Planned contents per topic

**1. API call**
- What an LLM API is: request → model → response; Ollama's REST API (`/api/generate`, `/api/chat`)
- Messages and roles (`system`, `user`, `assistant`), stateless calls, chat history
- Parameters: `temperature`, `top_p`, `num_ctx` (context window), `num_predict`, `seed`
- Tokens, streaming versus non-streaming, JSON / structured output
- Errors, timeouts, retries

**2. System prompt**
- System versus user prompt; why the system prompt sets behaviour
- Anatomy: role, task, rules, constraints, output format, examples (few-shot)
- Prompt templates and variables; versioning prompts like code
- Limits: a prompt is *not* a security boundary (this leads into Guardrails)

**3. RAG (Retrieval-Augmented Generation)**
- Why: hallucination, knowledge cutoff, private data
- Pipeline: load → chunk → embed → store → retrieve → augment → generate
- Embeddings and cosine similarity (intuition, not heavy maths)
- Chunk size and overlap, top-k, metadata, citing sources
- Vector DB options (in-memory numpy → Chroma/pgvector later); hybrid search and re-ranking (overview)

**4. MCP tools (Model Context Protocol)**
- Tool or function calling first: the model *asks* for a tool and your code *runs* it
- The tool-call loop: model → tool request → execute → result → model
- What MCP adds: a standard protocol (host / client / server; tools, resources, prompts)
- Transports: stdio versus HTTP; writing an MCP server in Python
- Bridging MCP tools to Ollama tool calling; safety of side-effecting tools

**5. RBAC + OAuth**
- Authentication (who are you?) versus authorization (what may you do?)
- OAuth 2.0 / OIDC flows in brief; access tokens, JWT, scopes
- RBAC: users → roles → permissions
- Applying it to LLM apps: **filter RAG documents by role before retrieval**, and
  allow or deny tools by role. Never let the LLM make the permission decision.

**6. Guardrails**
- Input guardrails: prompt-injection / jailbreak detection, topic filter, length limits
- Output guardrails: PII masking, grounding check ("is the answer supported by the docs?"), format validation
- Techniques: regex/rules → classifier → LLM-as-judge (small model)
- Fail-safe responses; balancing false positives against safety

**7. Cache + Router**
- Exact cache (hash of the prompt) versus semantic cache (embedding similarity threshold)
- Cache invalidation, TTL, and why cache keys must include the user's role (ties back to RBAC)
- Model routing: rules-based versus classifier-based; small model for easy queries, big for hard
- Fallbacks when a model fails or times out; cost and latency trade-offs

**8. Observability + Evals**
- Observability: logs, traces, spans, latency, token counts (Ollama returns `eval_count`, `prompt_eval_count`)
- What to trace in an LLM app: prompt version, retrieved chunks, tool calls, model, cache hit, guardrail decisions
- Evals: golden datasets, exact-match versus LLM-as-judge scoring, RAG metrics
  (retrieval hit-rate, faithfulness, answer relevance)
- Regression testing prompts and models; offline versus online evals

---

## Phase B: Build HelpDesk Buddy, stage by stage

| Stage | Build | You'll see working |
|---|---|---|
| **0** | Setup: venv, `requirements.txt`, sample handbook docs | `ollama list` and a hello-world check |
| **1** | Raw HTTP call to `/api/chat` with `requests`, then the `ollama` library; streaming; CLI chat loop with history | A terminal chatbot |
| **2** | Prompt template file with persona, rules and output format; compare answers with and without it | Consistent, on-brand answers |
| **3** | Chunk handbook → embed with `nomic-embed-text` → numpy vector store → top-k retrieval → cited answers | "According to *leave-policy.md*…" |
| **4** | MCP server (`helpdesk_tools`) with 2 tools; client that converts MCP tools into Ollama tool schemas and runs the tool loop | "Create a ticket for my broken laptop" really creates one (stored in SQLite) |
| **5** | FastAPI wrapper; local token issuer (simulated OAuth, JWT); roles `employee` / `hr_admin`; role-filtered retrieval and tools | Same question, different answers by role |
| **6** | Input checks (injection patterns, off-topic); output checks (PII masking, grounding judge with the small model) | Attacks blocked, PII redacted |
| **7** | Exact and semantic cache (role-aware); router choosing `llama3.2:3b` or `llama3.1:8b` | Second ask returns instantly; latency drops |
| **8** | Trace every request to SQLite (spans, tokens, latency); simple trace viewer; eval script with a golden Q&A set and a score report | A score you can re-run after every change |
| **Final** | Combine all stages into `app/final/` with a clean module layout plus a top-level README | The complete mini production app |

---

## Suggested pace

| Week | Read | Build |
|---|---|---|
| 1 | Guides 1–2 | Stages 0–2 |
| 2 | Guide 3 | Stage 3 |
| 3 | Guide 4 | Stage 4 |
| 4 | Guides 5–6 | Stages 5–6 |
| 5 | Guides 7–8 | Stages 7–8 plus final |

For each stage: **read the guide → run the stage → change one thing and observe → tick the checklist.**

---

## Status

✅ Complete: all 8 guides, stages 0–8 and the final app are built. See the
[README](README.md) for how to run each stage, and [docs/](docs/README.md) to
start learning.
