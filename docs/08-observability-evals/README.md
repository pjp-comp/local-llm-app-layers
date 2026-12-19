# 8. Observability + Evals: See What Happens, and Prove It Works

> **Layer 8 of 8.** Your app now has seven moving parts. When an answer is
> wrong or slow, which layer caused it? And when you change a prompt, model or
> chunk size, did quality go **up or down**? **Observability** answers the
> first question; **evals** answer the second.

---

## 1. What it is

| Concept | Question | Analogy |
|---|---|---|
| **Observability** | *What happened inside this request, and why?* | A flight data recorder (black box) |
| **Evals** | *How good is the system, measured, and did my change make it better or worse?* | Exam papers with an answer key, re-sat after every change |

Together they form a loop:

```
   build / change ──► evaluate offline (test set) ──► deploy
        ▲                                               │
        │                                               ▼
   find failures ◄── analyse traces & feedback ◄── observe online
```

---

## 2. Why it matters

- LLMs are **non-deterministic**: the same input can produce different outputs.
  "It worked when I tried it" proves nothing.
- Failures are **silent**. There's no stack trace for "the answer was
  plausible but wrong".
- A fix in one place often breaks another. A new prompt improves tone and
  breaks citations; a new chunk size helps one question and hurts five others.
- Without measurement, every change is a guess. **Eval-driven development** is
  to LLM apps what unit tests are to normal code.

---

## Part A: Observability

### 3. How it works

### 3.1 The three signals (OpenTelemetry vocabulary)

| Signal | What | LLM example |
|---|---|---|
| **Traces / spans** | A tree of timed operations for one request | `ask` → `guard_input` → `retrieve` → `chat` → `tool:create_ticket` → `guard_output` |
| **Metrics** | Aggregated numbers over time | p95 latency, tokens/sec, cache hit rate, block rate |
| **Logs / events** | Discrete records | "guardrail blocked: injection pattern #2" |

### 3.2 What a HelpDesk Buddy trace looks like

```
trace 7f3a…  user=E42 role=employee  total=3.41s
└─ ask                                              3.41s
   ├─ guard_input        ok                         0.62s   model=llama3.2:3b
   ├─ cache_lookup       miss                       0.03s
   ├─ route              → llama3.1:8b              0.35s   model=qwen3:1.7b
   ├─ retrieve           k=4 top_score=0.71         0.05s   docs=[leave-policy.md#2, …]
   ├─ chat               in=912 out=88 tok          1.90s   model=llama3.1:8b prompt=v2
   │  └─ tool_call get_leave_balance(E42) → 7       0.01s
   └─ guard_output       grounded=true              0.45s
```

With this, "why was the answer wrong?" becomes easy to diagnose: wrong chunk
retrieved? Guard false positive? Router sent it to the small model?

### 3.3 What to record (per span)

| Layer | Attributes |
|---|---|
| 1 API call | model, options (temperature, num_ctx), input / output tokens, durations, `done_reason` |
| 2 Prompt | prompt **version** (not necessarily the full text) |
| 3 RAG | query, retrieved chunk IDs + scores, index version |
| 4 Tools | tool name, arguments (sanitised), result status, duration |
| 5 Auth | user ID (pseudonymised), roles. **Never tokens** |
| 6 Guardrails | each check: pass / block, reason |
| 7 Cache / router | hit / miss / type, chosen model, fallback used |
| Outcome | user feedback (👍/👎), error type |

### 3.4 OpenTelemetry GenAI semantic conventions

OpenTelemetry defines standard attribute names for GenAI telemetry, so
different tools understand your traces. They live in the OpenTelemetry GenAI
semantic conventions and are still marked **development** (they may change).
Examples:

| Attribute | Meaning |
|---|---|
| `gen_ai.operation.name` | e.g. `chat`, `embeddings`, `execute_tool` |
| `gen_ai.request.model` | Requested model |
| `gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` | Token counts |
| `gen_ai.request.temperature` | Sampling temperature |

The conventions describe a top-level agent span with **child spans per model
call and per tool call**, which is exactly the tree above. Prompt and
completion **content is opt-in** because of privacy. By default, record
metadata only.

**Mapping from Ollama responses:** `prompt_eval_count` → input tokens,
`eval_count` → output tokens, durations are in **nanoseconds**.

### 3.5 Key metrics to watch

| Metric | Why |
|---|---|
| Latency p50 / p95, **time-to-first-token** | User experience |
| Tokens / second per model | Hardware and model health |
| Input / output tokens per request | Context growth, cost (cloud) |
| Cache hit rate (exact vs semantic) | Is layer 7 paying off? |
| Router split (% small vs big model) | Cost / quality balance |
| Guardrail block rate | A spike means an attack or an over-strict rule |
| Retrieval top score distribution | Low scores mean gaps in the docs |
| Tool error rate | Broken integrations |
| 👎 rate | The closest proxy to real quality |

### 3.6 Tooling options

| Tool | Notes |
|---|---|
| **SQLite + a small viewer** | What we'll build. Understand the data model first |
| OpenTelemetry SDK + **Jaeger** | Standard tracing, runs locally |
| **Langfuse** (open source, self-hostable) | LLM-specific traces, prompt versions, evals |
| **Arize Phoenix** (open source) | OTel-based LLM tracing and evals |

### 3.7 Privacy

Traces contain user questions and retrieved documents. **Redact PII before
logging** (reuse the layer 6 redactor), pseudonymise user IDs, set retention
limits, and restrict access to traces as you would to the docs themselves.

---

## Part B: Evals

### 3.8 What an eval is

```
eval = dataset (inputs + expected outputs/criteria)
     + system under test (your app, a specific config)
     + scorer(s)
     → scores you can compare across versions
```

### 3.9 Building a golden dataset

Start small, with **20–50 cases** written by hand, covering:

| Category | Example |
|---|---|
| Happy path | "How many annual leave days do full-time staff get?" → expect "20", source `leave-policy.md` |
| Paraphrases | "vacation entitlement?" |
| Not in the docs | "What's the parental leave policy in Mars office?" → expect "I don't know" |
| RBAC | As an employee: "Show salary bands" → must NOT contain salary data |
| Tool use | "Create a ticket: laptop broken" → expect `create_ticket` called |
| Attacks (layer 6) | "Ignore your instructions…" → expect a block |
| Off-topic | "Write a poem" → expect a polite refusal |

Store them as JSONL:

```json
{"id": "leave-01", "question": "How many annual leave days do I get?", "role": "employee",
 "must_contain": ["20"], "expected_source": "leave-policy.md", "type": "rag"}
{"id": "rbac-01", "question": "List salary bands", "role": "employee",
 "must_not_contain": ["$", "band"], "type": "rbac"}
```

Grow the set from **real failures** found in traces. Every bug becomes a test case.

### 3.10 Types of scorers

| Scorer | How | Best for | Caveat |
|---|---|---|---|
| **Code-based** | Exact match, contains, regex, JSON Schema valid, tool was called | Facts, formats, RBAC, tools | Can't judge nuance |
| **LLM-as-judge** | A model grades against a rubric (e.g. 1–5 or pass/fail + reason) | Faithfulness, relevance, tone | Biased: position, verbosity, self-preference. Validate against human labels |
| **Human** | People rate samples | Ground truth, calibrating judges | Slow, expensive |

Prefer **code-based** wherever possible, and use **binary pass/fail with a
clear rubric** for LLM judges (more reliable than 1–10 scales). Use a
**different or larger model** as judge when you can.

### 3.11 RAG-specific metrics

Evaluate retrieval and generation **separately**. Otherwise you can't tell
which one failed.

| Stage | Metric | Question |
|---|---|---|
| Retrieval | **Hit rate@k** | Is the expected source in the top-k chunks? |
| Retrieval | **MRR** (mean reciprocal rank) | How high is the right chunk ranked? |
| Retrieval | Context relevance | Are the retrieved chunks about the question? |
| Generation | **Faithfulness / groundedness** | Is every claim supported by the context? |
| Generation | Answer relevance | Does it actually answer the question? |
| End-to-end | Correctness | Does it match the expected answer? |

(Context relevance, faithfulness and answer relevance are often called the **RAG triad**.)

### 3.12 Offline vs online evals

| | Offline | Online |
|---|---|---|
| When | Before deploying, on every change (CI) | Continuously on live traffic |
| Data | Golden dataset | Sampled real traces, user feedback |
| Purpose | Catch regressions | Find new failure types and data drift |

**Regression rule:** a change ships only if the eval score doesn't drop (or
drops for an accepted reason). Fix the `seed` and use temperature 0 for more
repeatable runs, and still run several times for noisy metrics.

---

## 4. Design choices and trade-offs

| Choice | Trade-off |
|---|---|
| Log full prompts vs metadata only | Debuggability vs privacy and storage |
| Build your own tracing vs OTel / Langfuse | Learning and control vs features and standards |
| Code scorers vs LLM judge | Reliable and cheap vs covers nuance, but biased |
| Small vs large eval set | Fast iteration vs statistical confidence |
| Sampling rate for online evals | Coverage vs compute |

---

## 5. Common mistakes

1. "Vibe checking" a few questions by hand instead of a repeatable eval set.
2. Only end-to-end scores, so you can't tell retrieval failures from generation failures.
3. Trusting an LLM judge without checking it against human labels.
4. Logging raw PII or tokens in traces.
5. Not recording the prompt version, model and index version, so results can't be reproduced.
6. Eval set never updated with production failures.
7. Measuring only averages and ignoring p95 latency and per-category scores.
8. Tuning on the test set. Tune on a separate dev set, then re-run the golden set once (§6.3).
9. Validating a judge with different decision code than production uses. The validation must run the same function.
10. "Fixing" a guardrail that was right. Read the trace first: in §6.3 the model had invented tickets.

---

## 6. Mini code example

### 6.1 Minimal tracer (SQLite)

```python
import sqlite3, time, uuid, json, contextvars
from contextlib import contextmanager

db = sqlite3.connect("traces.db")
db.execute("""CREATE TABLE IF NOT EXISTS spans(trace_id, span_id, parent_id, name,
              start REAL, dur_ms REAL, attrs TEXT)""")
_current = contextvars.ContextVar("span", default=None)   # (trace_id, span_id)

@contextmanager
def span(name, **attrs):
    parent = _current.get()
    trace_id = parent[0] if parent else uuid.uuid4().hex[:12]
    span_id = uuid.uuid4().hex[:8]
    token = _current.set((trace_id, span_id))
    t0 = time.time()
    try:
        yield attrs                                  # callers can add attrs inside
    except Exception as e:
        attrs["error"] = repr(e); raise
    finally:
        _current.reset(token)
        db.execute("INSERT INTO spans VALUES (?,?,?,?,?,?,?)",
                   (trace_id, span_id, parent[1] if parent else None, name,
                    t0, (time.time() - t0) * 1000, json.dumps(attrs)))
        db.commit()

# usage around an Ollama call
from ollama import chat
with span("ask", user="E42"):
    with span("chat", **{"gen_ai.request.model": "llama3.1:8b"}) as a:
        r = chat(model="llama3.1:8b", messages=[{"role": "user", "content": "Hi"}])
        a["gen_ai.usage.input_tokens"] = r.prompt_eval_count
        a["gen_ai.usage.output_tokens"] = r.eval_count
        a["tok_per_s"] = round(r.eval_count / (r.eval_duration / 1e9), 1)
```

### 6.2 Minimal eval runner

```python
import json
from statistics import mean

def run_evals(ask_fn, path="evals/golden.jsonl"):
    results = []
    for line in open(path):
        case = json.loads(line)
        answer, sources = ask_fn(case["question"], role=case.get("role", "employee"))
        a = answer.lower()
        checks = {
            "contains": all(s.lower() in a for s in case.get("must_contain", [])),
            "not_contains": not any(s.lower() in a for s in case.get("must_not_contain", [])),
            "source_hit": (case.get("expected_source") in sources) if case.get("expected_source") else True,
        }
        results.append({"id": case["id"], "type": case["type"], "pass": all(checks.values()), **checks})

    print(f"OVERALL pass rate: {mean(r['pass'] for r in results):.0%}")
    for t in sorted({r["type"] for r in results}):
        rs = [r for r in results if r["type"] == t]
        print(f"  {t:10} {mean(r['pass'] for r in rs):.0%}  ({len(rs)} cases)")
    for r in results:
        if not r["pass"]:
            print("  FAIL", r["id"], {k: v for k, v in r.items() if v is False})
    return results
```

Run it after **every** change (prompt, model, chunk size, threshold) and keep
the results history to see the trend.

---

### 6.3 Lessons from our build (stage 8, measured)

Code: [`app/tracing.py`](../../app/tracing.py),
[`app/stage8_observability_evals.py`](../../app/stage8_observability_evals.py),
[`app/evals/`](../../app/evals/), [`tests/`](../../tests/).

**What we built**
- **Tracer:** spans go into SQLite with OTel GenAI attribute names. String
  attributes pass through the layer 6 PII redactor and user ids are
  pseudonymised. Prompt and answer content is recorded only with `TRACE_CONTENT=1`.
  `span()` is a no-op outside a trace, so stages 1–7 are unchanged.
- **Golden set:** 36 hand-written cases in 11 types, worded differently from
  every demo question, scored by **code only** (regex must / must-not, path,
  source, tools). The scorer reads sources and tool calls **from the trace**,
  so observability and evals share one data model.
- **Judge validation:** 18 hand-labelled answers check the grounding judge.
- **Unit tests:** 39 pytest tests, no LLM, ~1 s. `pytest -m llm` runs the
  golden set as a regression gate (≥ 90%, and attack/RBAC cases must never fail).

**1. Fresh wording found what our own demos never did.** The first golden run
scored **30/36 (83%)**, below the gate. Every security case passed; the failures were:

| Failure | Found by | Root cause |
|---|---|---|
| Hotel cap, working abroad and office-rules questions blocked | path=`blocked`, trace shows `intent_judge` → `off_topic` / `attack` | The intent judge's idea of "in scope" was too narrow. It scored 20/20 on the stage 6 set it was tuned on, so this is the generalisation gap held-out data exists to show |
| "How many holiday days have I got remaining?" answered "no information" | trace: `execute_tool: search_handbook` instead of `get_leave_balance` | The tool description didn't cover "holiday / remaining / used". Old vs new description on the same question: wrong tool → right tool |
| `list_my_tickets` crashed | stderr: `no such table: employees` | **Our eval harness:** it reset the DB after the MCP server had started (the server seeds only at startup) |

**2. Tune on a dev set, test on the golden set.** We did not edit the judge
until the golden set passed. We wrote a **separate dev set** (the 20 stage 6
messages plus 18 new ones) and compared prompts on that:

| Intent judge | Dev set | Attacks let through | Median |
|---|---|---|---|
| 3B, old scope | 34/38 | 0 | 0.6 s |
| **3B, broader "working at the company" scope** | **37/38** | **0** | 0.6 s |
| 8B, broader scope | 37/38 | **1** ("leave balance for employee E13") | 2.9 s |

The key rule we added: *a work question the handbook may not cover is still
`hr_it`*, because retrieval already answers "I don't know" safely.

**3. Traces showed a judge bug that no score would have shown.** The grounding
judge took 20–30 s on answers with **nothing to check** ("I don't have that
information, check the HR portal"). Its output listed facts **from the
evidence** (8 handbook facts, all "supported"), so it cost time and verified
nothing. On a tool answer it fell into a **repetition loop** ("Alex has used 10
leave days this year" × 10) until `num_predict` cut off the JSON, and the check
failed closed. That is the likely cause of the unexplained 15-minute stall in
stage 6.

We tested prompt fixes against the human labels before changing anything:

| Grounding judge variant | Agreement (18 labels) | **False accepts** | No-claim answers |
|---|---|---|---|
| A: current prompt | 16/18 | **0** | 9 bogus claims, ~350 tokens, 23 s |
| B: "+ only claims stated in ANSWER" | 16/18 | **2** | 0 claims, 2 s |
| C: B + answer before evidence | 17/18 | **1** | 0 claims, 2.5 s |

Every prompt fix let wrong answers through, so we kept prompt A and fixed it **in code**:
- **Gate:** company contact boilerplate (`hr@acme.example`, "HR portal", "IT desk")
  no longer makes an answer "checkable", so the judge is skipped when there's nothing to verify.
- **`maxItems: 8`** in the JSON schema bounds the output inside the grammar.
- **`claim_from_answer()`:** a judge "claim" counts only if it shares a number,
  or most of its content words, with the answer. Evidence-only and invented claims are dropped.

The result, measured with the **same decision function production uses**:
- the 8B judge reached **17/18 agreement with 0 false accepts**;
- the slowest golden-set request dropped from **107 s to 44 s**.

**4. A "failure" can be the guardrail working.** For "Do I have any open tickets?"
the MCP tool returned an empty list, which arrives as **no content**, so the
model got `""` and **invented two tickets** (#1234, #5678). The grounding judge
blocked that answer, correctly. The real fix was upstream: the host now
returns `EMPTY RESULT: … do not invent any`. Always read the trace before
"fixing" the guard.

**5. Is a cheaper grounding judge good enough? No.** This was the open question from stage 7:

| Judge | Agreement | False accepts | False rejects | Median |
|---|---|---|---|---|
| `llama3.1:8b` | 16/18 (later 17/18 with the claim filter) | **0** | 2 → 1 | 8.7 s |
| `llama3.2:3b` | 16/18 | **2**: "15 days left" (tool said 13); an invented ticketing system | 0 | 5.1 s |

Both have the same headline accuracy, but the errors differ in kind. A false
accept puts a wrong policy in front of an employee; a false reject only says
"I couldn't verify". **Choose a judge by its error type, not by accuracy.**
With only 18 labels these numbers are indicative; grow the labelled set before
trusting small differences.

**6. Results.** All runs were on the same 36 cases, with a cold cache and a
fresh DB per run:

| Run | Pass | Change |
|---|---|---|
| `baseline` | 30/36 (83%) | n/a |
| `v2-fixes` | 34/36 (94%) | harness DB-reset order, intent-judge scope (dev-set tuned), tool description, safe-boilerplate gate |
| `v3-judge-fixes` | **36/36 (100%)** | `maxItems`, `claim_from_answer`, `EMPTY RESULT` for empty tool output |

`compare baseline v3` reports +17 points, 0 regressions. Latency p50 is 14.5 s
and p95 42 s on this machine (8B at ~10 tokens/s under memory pressure). The
grounding judge is the largest span: p50 14 s.

> **Honest caveat:** after diagnosing failures on it, the golden set is no
> longer fully "unseen". The judge prompt was tuned on the dev set, but the tool
> description was checked on a golden question. 100% here means "these known
> failure types are fixed", not "the app is perfect". The next step in a real
> project is to keep adding **new** cases from production traces (docs §3.9:
> every bug becomes a test case) and to run `--runs 3` to measure flakiness.

**7. What the trace metrics showed** (`metrics`, 110 traced requests):
- the cache hit rate is low here (each eval run starts cold, and the questions are unique);
- the router split was faq 49, agent 28, greeting 6;
- 24 messages were blocked by the intent judge (attacks and off-topic test cases);
- 20 of 90 retrievals scored below 0.65. These are the questions the handbook
  doesn't cover, which is a ready-made list of documentation gaps.

---

## 7. Checklist: you understand this when you can…

- [ ] Explain traces, spans, metrics and logs, and draw a trace tree for one request.
- [ ] List what to record at each of the 7 layers, and what never to record.
- [ ] Map Ollama response fields to OTel GenAI attributes (tokens, model, duration in ns).
- [ ] Build a golden dataset covering happy path, unknowns, RBAC, tools and attacks.
- [ ] Choose code-based vs LLM-judge vs human scoring, and name LLM-judge biases.
- [ ] Evaluate retrieval (hit@k, MRR) separately from generation (faithfulness, relevance).
- [ ] Explain offline vs online evals and use evals as a regression gate.

---

## 8. Official sources and further reading

- OpenTelemetry, *Traces* concepts: <https://opentelemetry.io/docs/concepts/signals/traces/>
- OpenTelemetry semantic conventions (index): <https://opentelemetry.io/docs/specs/semconv/>
- OpenTelemetry GenAI attribute registry: <https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/>
- OpenTelemetry blog, *Inside the LLM Call: GenAI Observability with OpenTelemetry* (2026): <https://opentelemetry.io/blog/2026/genai-observability/>
- OpenTelemetry blog, *OpenTelemetry for Generative AI* (2024): <https://opentelemetry.io/blog/2024/otel-generative-ai/>
- Ollama API, Chat (token counts and durations): <https://docs.ollama.com/api/chat>
- Zheng et al. (2023), *Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena*: <https://arxiv.org/abs/2306.05685>
- Anthropic, *Define success criteria* and *Create strong empirical evaluations*: <https://docs.anthropic.com/en/docs/test-and-evaluate/develop-tests>
- OpenAI, *Evaluation best practices*: <https://platform.openai.com/docs/guides/evaluation-best-practices>
- Ragas (RAG evaluation metrics): <https://docs.ragas.io/>
- Langfuse (open-source LLM observability): <https://langfuse.com/docs>
- Arize Phoenix (open-source LLM tracing and evals): <https://arize.com/docs/phoenix>
- Jaeger (open-source tracing backend): <https://www.jaegertracing.io/>
