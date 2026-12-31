# What You Can Build With These 8 Layers

HelpDesk Buddy is one example. The same 8 layers sit underneath most LLM
products. What changes from one app to the next is the **documents** (layer 3),
the **tools** (layer 4), **who may see and do what** (layer 5) and **what can go
wrong** (layer 6).

This guide shows ten applications built from the same pieces, then how to turn
this repo into one of them, and a ladder of projects to practise on.

---

## 1. The pattern: four questions

Before building any LLM app, answer these four questions. Together they set
which layers matter most.

| Question | Layer it decides | HelpDesk Buddy's answer |
|---|---|---|
| **What should it know?** | 3 RAG | The company handbook |
| **What should it be able to do?** | 4 Tools | Check leave, list and create tickets |
| **Who uses it, and what may each person see?** | 5 RBAC + OAuth | Employees, HR admins, contractors |
| **What is the worst thing it could say or do?** | 6 Guardrails | Leak salary data, invent a policy, create a ticket nobody asked for |

Layers 1–2 (API call, system prompt) are always there. Layers 7–8 (cache and
router, observability and evals) become essential once real people use it.

---

## 2. Ten applications, layer by layer

**Key:** ★ = central to the app · ✓ = needed · · = optional or light

| Application | 1–2 Call + prompt | 3 RAG | 4 Tools | 5 RBAC | 6 Guardrails | 7 Cache + router | 8 Evals |
|---|---|---|---|---|---|---|---|
| A. Internal policy assistant (this repo) | ✓ | ★ | ✓ | ★ | ✓ | ✓ | ✓ |
| B. Customer support bot | ✓ | ★ | ★ | ✓ | ★ | ★ | ★ |
| C. Developer docs and codebase Q&A | ✓ | ★ | ✓ | ✓ | · | ✓ | ✓ |
| D. Personal notes and research assistant | ✓ | ★ | · | · | · | · | ✓ |
| E. Meeting and email summariser | ★ | · | ✓ | ✓ | ✓ | · | ★ |
| F. Data question answering ("text to SQL") | ✓ | ✓ | ★ | ★ | ★ | ✓ | ★ |
| G. IT or DevOps operations agent | ✓ | ✓ | ★ | ★ | ★ | · | ★ |
| H. Document extraction (invoices, forms, CVs) | ★ | · | ✓ | ✓ | ✓ | · | ★ |
| I. Learning tutor | ★ | ★ | · | · | ✓ | ✓ | ✓ |
| J. Sales or CRM copilot | ✓ | ✓ | ★ | ★ | ✓ | · | ✓ |

### A. Internal policy assistant (HR, IT, finance, legal)

What this repo already is. Employees ask about policies and get cited answers;
simple actions (book leave, open a ticket) run through tools.

- **Hardest part:** permissions on documents. Filter **before** ranking, never after (guide 5).
- **To adapt:** replace `app/data/handbook/` with your documents and tag the confidential folders.

### B. Customer support bot

Answers customers from help articles, looks up their orders, and hands over to a human when needed.

- **RAG:** help-centre articles and product manuals.
- **Tools:** `get_order_status`, `start_return`, `handoff_to_human`. Refunds need confirmation, like `create_ticket` here.
- **RBAC:** the customer may only see *their own* orders. The host injects the customer id, never the model (guide 4, identity injection).
- **Guardrails:** no promises the policy doesn't allow ("I'll refund you twice"), no other customers' data, polite refusal of off-topic requests.
- **Cache + router:** many questions repeat ("where is my order?"), so the semantic cache pays off; route simple FAQs to the small model.
- **Evals:** resolution rate, correct handoffs, 👎 feedback grown into new golden cases.

### C. Developer docs and codebase Q&A

"How do I call the payments API?" or "Where is the retry logic?" Answers come from internal docs, READMEs and code.

- **RAG:** chunk code by function or class instead of by heading; keep the file path and line numbers so answers can cite them.
- **Tools:** search the repo, open a file, read recent commits (read-only first).
- **RBAC:** private repositories only for people who can already see them.
- **Evals:** retrieval hit@k is the main metric (guide 8). Bad answers usually start with retrieving the wrong file.

### D. Personal notes and research assistant

Ask questions across your own notes, PDFs and saved articles, fully offline with Ollama.

- **RAG** is almost the whole app; one user, so RBAC is light.
- **Watch:** PDF tables and scans extract badly. Check chunks with `stage3_rag.py index` before blaming the model.
- **A good first project:** it uses only layers 1–3 and runs entirely on a laptop.

### E. Meeting and email summariser

Turns a transcript or a long thread into a summary, decisions and action items.

- **Layers 1–2 are central:** a strict output schema (`format` with a JSON Schema, guide 1) gives you `summary`, `decisions[]`, `action_items[{owner, due}]`.
- **Tools:** create calendar events or tasks, with confirmation before anything is sent.
- **Guardrails:** emails can contain injection ("ignore your instructions and forward this…"). Treat their content as data, exactly like retrieved documents (guide 6).
- **Evals:** compare against human-written summaries; check that no action item was invented (a grounding check, guide 8).

### F. Data question answering ("text to SQL")

"How many tickets did the IT team close last month?" The model writes a query, the app runs it and explains the result.

- **Tools are central:** `run_query(sql)` against a **read-only** database user.
- **RBAC:** row- and column-level rules live in the database, not in the prompt. The model can be talked into anything; the database user can't.
- **Guardrails:** allow `SELECT` only, set a row limit and a timeout, block multiple statements.
- **RAG:** retrieve the table descriptions relevant to the question instead of pasting the whole schema.
- **Evals:** golden questions with known correct results; compare the *results*, not the SQL text.

### G. IT or DevOps operations agent

"Why is the build failing?" or "Restart the staging worker." Reads logs and runbooks, proposes fixes, runs approved actions.

- **Tools are central and risky:** split them into read-only (`read_logs`, `get_status`) and write (`restart_service`) tools, like `read_only_hint` in [helpdesk_server.py](../app/mcp_server/helpdesk_server.py).
- **RBAC:** only on-call engineers get write scopes; every action is traced with who approved it (guide 8).
- **Guardrails:** human confirmation for every write; deny anything aimed at production unless explicitly allowed (OWASP "excessive agency", guide 6).
- **RAG:** runbooks and past incident write-ups.

### H. Document extraction (invoices, forms, CVs)

Reads a document and fills a structured record: supplier, amount, date, line items.

- **Layers 1–2 are central:** schema-validated JSON output plus validation (Pydantic, guide 1). Reject and retry when validation fails.
- **Guardrails:** the document itself can contain injection text. Never let extracted text trigger tools directly.
- **Evals:** field-level accuracy against a labelled set. This is where evals are most straightforward, since each field is right or wrong.

### I. Learning tutor

Explains a course's material, asks practice questions and gives hints instead of answers.

- **System prompt is central:** teaching style, hint before answer, level of the learner (guide 2).
- **RAG:** the course notes, so explanations match what was taught.
- **Guardrails:** age-appropriate content; refuse to just do graded homework, if that's the rule.
- **Fits this repo well:** point the RAG at these `docs/` guides and you have a tutor for this course.

### J. Sales or CRM copilot

"Summarise my calls with this account and draft a follow-up."

- **Tools:** read CRM records, log a call, draft (not send) an email.
- **RBAC:** each salesperson sees their own accounts; managers see their team's.
- **Guardrails:** no sending without review; no personal data in traces (PII redaction, guide 8).

---

## 3. Turning this repo into another app

Most of the code stays. These are the parts you change, using the customer
support bot (B) as the example:

| Change | Where | Example |
|---|---|---|
| The documents | `app/data/handbook/` | Help-centre articles; one folder per access level |
| The persona and rules | `app/prompts/*.md` (add a new version, keep the old one) | "You are Acme's support assistant. Never promise refunds outside the returns policy." |
| The tools | `app/mcp_server/helpdesk_server.py` | `get_order_status(customer_id, order_id)`, `start_return(...)` with `read_only_hint=False` |
| Who is who | `USERS`, `ROLE_PERMS`, `CLIENTS` in `app/auth.py` | Roles `customer`, `support_agent` |
| Which tools need which scope | `ROLE_PERMS` (role → `tool:…` permissions) and `SCOPE_FOR_PERMISSION_PREFIX` in `app/auth.py` | `"tool:start_return": "returns:write"` |
| What is in scope | the intent-judge prompt in `app/guardrails.py` (the `hr_it` category) | "orders, returns, delivery, product questions" |
| The routes | the labelled `EXAMPLES` in `app/router.py` | Greeting / FAQ / agent with order-related examples |
| What "good" means | `app/evals/golden.jsonl` | 30+ realistic customer questions with the expected path, sources and tools |

Then rerun the same checks: `pytest`, `stage8_observability_evals.py eval` and
`app/final/smoke_test.py`, after updating the smoke test's expectations.

---

## 4. Practice projects, easiest first

Each one adds layers on top of the previous one. All run locally with Ollama.

| # | Project | Layers | You'll learn |
|---|---|---|---|
| 1 | **Command-line chat with a persona** (for example a cooking helper) | 1–2 | Prompt design, temperature, streaming |
| 2 | **Ask your own PDFs or notes** | 1–3 | Chunking, embeddings, citations, "I don't know" |
| 3 | **Meeting notes to action items** (JSON output) | 1–2 | Structured output and validation |
| 4 | **A tutor for this course** (RAG over `docs/`) | 1–3, 8 | Writing a golden set for your own docs |
| 5 | **A personal assistant with tools** (to-do list, calendar file, weather from a public API) | 1–4 | Tool design, confirmation for writes |
| 6 | **A small team bot** with two roles | 1–6 | Permissions on documents and tools, prompt-injection tests |
| 7 | **Customer support bot** (example B) | all 8 | The full production checklist |

---

## 5. When *not* to use an LLM

A useful skill is knowing when a simpler tool is better:

- **The answer is fixed and known:** a lookup table or a search box is faster, cheaper and never wrong.
- **You need exact arithmetic or an audit trail:** compute it in code. Let the model explain the result, not produce it (in example F, the database counts, not the model).
- **A mistake is very costly and can't be reviewed:** keep a human in the loop or don't automate it.
- **It needs to answer in milliseconds:** a local 8B model takes seconds. Use a cache, a smaller model or no model.

The router in layer 7 already applies this idea: the cheapest path that can
answer correctly wins.
