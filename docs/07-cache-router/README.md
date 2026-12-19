# 7. Cache + Router: Faster, Cheaper, Smarter Model Use

> **Layer 7 of 8.** Model calls are the slowest (and, in the cloud, the most
> expensive) part of your app. A **cache** avoids repeating work you've already
> done. A **router** sends each request to the **cheapest model that can handle
> it well**.

---

## 1. What it is

| Concept | One-liner | Analogy |
|---|---|---|
| **Cache** | Store answers (or intermediate results) and reuse them for identical or similar requests | A help-desk FAQ sheet: if someone asked it before, read out the answer |
| **Router** | Decide, per request, which model (or path) handles it | A hospital triage nurse: a minor cut goes to the nurse, chest pain to the specialist |
| **Fallback** | If the chosen model fails or times out, try another | The on-call backup doctor |

---

## 2. Why it matters

- **Latency:** `llama3.1:8b` may take several seconds per answer; a cache hit
  takes milliseconds; `llama3.2:3b` is roughly 2–3× faster than the 8B model.
- **Cost:** with cloud APIs, every token is billed. Caching and routing are the
  biggest cost levers in production.
- **Capacity:** locally, one machine can serve only so many generations per
  second. Fewer and smaller calls mean more users.
- **Reality check:** internal assistants get *lots* of repeated questions
  ("how do I reset my VPN password?").

Research such as **FrugalGPT** and **RouteLLM** shows that routing between
cheap and strong models can keep quality close to the strong model at a
fraction of the cost.

---

## 3. How it works

### 3.1 Where caching can happen

```
question ─► [A response cache] ─hit─► answer
              │ miss
              ▼
           [B embedding cache] ─► [C retrieval cache] ─► LLM call ─► [D model-side prompt/KV cache]
```

| Level | What's cached | Key | Notes |
|---|---|---|---|
| **A1 Exact response cache** | Final answer | hash(normalised question + context) | Simple and safe; only hits on identical text |
| **A2 Semantic response cache** | Final answer | **Embedding** of the question; hit if similarity ≥ threshold | Hits paraphrases ("vacation days left?" ≈ "remaining leave?"). Risk of false hits |
| **B Embedding cache** | Vectors for text | hash(text + embed model) | Don't re-embed unchanged docs or repeated queries |
| **C Retrieval cache** | Top-k chunk IDs for a query | hash(query + index version + role) | Saves vector search |
| **D Model-side prompt cache** | The model's KV cache for a prompt prefix | Automatic in Ollama while the model is loaded | Reusing an identical **prefix** (same system prompt first) skips recomputation. See `prompt_eval_cached_count` in responses |

Ollama-specific performance facts:
- **`keep_alive`** keeps a model loaded (default 5 min). Unloading means the next
  call pays `load_duration` again. Set it per request or with the
  `OLLAMA_KEEP_ALIVE` environment variable.
- **`OLLAMA_MAX_LOADED_MODELS`** and **`OLLAMA_NUM_PARALLEL`** control how many
  models stay loaded and how many requests each model serves concurrently
  (see the Ollama FAQ). Routing between 3B and 8B models needs enough RAM/VRAM
  for both (~2 GB + ~5 GB here).
- **Stable prompt prefix:** put the static system prompt first and variable
  parts (RAG context, question) last to maximise prefix reuse.

### 3.2 Designing the cache key: correctness first

A cache hit must only return an answer that would be **correct for this
request**. The key must therefore include everything that changes the answer:

```
cache_key = hash(
    normalise(question),      # lowercase, trim, collapse whitespace
    model + options,          # different model/temperature → different answer
    prompt_version,           # layer 2
    index_version,            # layer 3: docs changed → answers changed
    permission_scope,         # layer 5: ⚠️ an admin answer must never go to an employee
)
```

**Never cache:**
- Answers that depend on **live data or tool results** (leave balance, ticket status).
- **Side-effecting** requests ("create a ticket"). Replaying them from a cache
  would be a bug.
- Answers that failed guardrails (layer 6).
- Per-user personal data, unless the key includes the user ID.

### 3.3 Semantic cache: the threshold dilemma

```
similarity ≥ 0.95 → very safe, few hits
similarity ≥ 0.85 → more hits, some wrong answers
                    ("leave for full-time?" vs "leave for part-time?" can be 0.9 similar!)
```

Tune the threshold **with data**: log candidate hits, label them right or
wrong, and pick the threshold that gives an acceptable false-hit rate (layer 8).

### 3.4 Invalidation and expiry

> "There are only two hard things in Computer Science: cache invalidation and
> naming things." (Phil Karlton)

- **TTL** (time-to-live): entries expire, e.g. after 24 hours.
- **Version bump:** include `index_version` / `prompt_version` in the key, so a
  re-index or prompt change automatically misses old entries.
- **Size limit + LRU eviction.**

### 3.5 Routing strategies

| Strategy | How | Pros / cons |
|---|---|---|
| **Rules** | Keywords, length, tool-needed → model | Transparent, zero cost / brittle |
| **Embedding classifier** | Compare the query embedding to labelled example queries ("simple FAQ" vs "complex reasoning") | Cheap, robust to paraphrase / needs examples |
| **LLM classifier** | A small model labels the complexity: `simple` / `complex` | Flexible / adds a call (keep it tiny: `qwen3:1.7b`) |
| **Cascade** | Try the small model first; escalate if confidence is low or validation fails | Best savings / worst-case latency is higher |
| **Learned router** | Train on preference data (e.g. RouteLLM) | Best quality-cost / needs data |

**Routing dimensions besides complexity:**
- **Capability:** needs tool calling → a tools-capable model; needs vision → `qwen2.5vl:7b`.
- **Task type:** embeddings → `nomic-embed-text`; guard checks → a small model.
- **Context length:** a very long context → a model and `num_ctx` that fit it.
- **Availability:** fallback when a model errors or times out.

### 3.6 HelpDesk Buddy routing plan

```
                   ┌─────────────────────────────────────────┐
question ─► cache? │ hit → return (ms)                       │
                   └──────────────┬──────────────────────────┘
                                  │ miss
                         ┌────────▼─────────┐
                         │ router           │
                         └─┬──────────────┬─┘
     greeting / simple FAQ │              │ needs tools / multi-step / long context
                ┌──────────▼───┐     ┌────▼──────────┐
                │ llama3.2:3b  │     │ llama3.1:8b   │
                └──────────┬───┘     └────┬──────────┘
                           └──── on error/timeout: fall back to the other model ────┘
```

> **What we actually built (§6.1):** measuring changed this plan. Simple FAQs
> stay on `llama3.1:8b`, because the 3B model invented a policy. Only greetings
> go to the 3B model. A third path, **agent**, handles personal data and actions
> and is never cached.

---

## 4. Design choices and trade-offs

| Choice | Trade-off |
|---|---|
| Exact vs semantic cache | Zero false hits vs a much higher hit rate |
| High vs low similarity threshold | Correctness vs savings |
| Long vs short TTL | Hit rate vs staleness |
| Rules vs classifier vs cascade router | Simplicity vs accuracy vs cost savings |
| In-memory dict vs SQLite vs Redis | Simplest vs persistent single-node vs shared across servers |

---

## 5. Common mistakes

1. A cache key that ignores the user's role or permissions (a data leak; see layer 5).
2. Caching tool-based or side-effecting responses.
3. A semantic threshold picked by gut feeling.
4. No invalidation when documents or prompts change.
5. Routing hard questions to a tiny model and never measuring quality (layer 8).
6. Loading too many models at once and thrashing memory (models keep unloading and reloading).
7. Putting variable content at the *start* of prompts, which defeats prefix caching.
8. Looking up the semantic cache **before** routing: "How many vacation days do I
   *get*?" (policy) and "… do I *have left*?" (live data) are close neighbours.
   Route first, and look up the semantic cache only on the FAQ path.
9. Personalised answers in a shared cache: "Hi Priya, …" served to Alex. Either
   keep names out of cacheable prompts, or refuse to store such answers.
10. Different `num_ctx` values for the same model: Ollama reloads it on every
    switch (we measured 1–3.4 s per call and lost the prefix cache).

---

## 6. Mini code example

```python
import hashlib, json, sqlite3, time, numpy as np
from ollama import chat, embed

db = sqlite3.connect("cache.db")
db.execute("""CREATE TABLE IF NOT EXISTS cache(
    key TEXT PRIMARY KEY, scope TEXT, question TEXT, vec BLOB, answer TEXT, created REAL)""")

PROMPT_VERSION, INDEX_VERSION, TTL = "v1", "2026-11-20", 24 * 3600

def norm(q): return " ".join(q.lower().split())

def qvec(q):
    v = np.array(embed(model="nomic-embed-text", input=f"search_query: {q}").embeddings[0],
                 dtype=np.float32)
    return v / np.linalg.norm(v)

def scope_of(user_roles):            # permission scope is part of the key (layer 5)
    return ",".join(sorted(user_roles)) + f"|{PROMPT_VERSION}|{INDEX_VERSION}"

def cache_get(q, roles, threshold=0.92):
    scope = scope_of(roles)
    key = hashlib.sha256(f"{scope}|{norm(q)}".encode()).hexdigest()
    row = db.execute("SELECT answer, created FROM cache WHERE key=?", (key,)).fetchone()
    if row and time.time() - row[1] < TTL:
        return row[0], "exact"
    v = qvec(q)                                                   # semantic lookup
    for ans, blob, created in db.execute(
            "SELECT answer, vec, created FROM cache WHERE scope=?", (scope,)):
        if time.time() - created < TTL and float(np.frombuffer(blob, np.float32) @ v) >= threshold:
            return ans, "semantic"
    return None, "miss"

def cache_put(q, roles, answer):
    scope = scope_of(roles)
    key = hashlib.sha256(f"{scope}|{norm(q)}".encode()).hexdigest()
    db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?,?)",
               (key, scope, q, qvec(q).tobytes(), answer, time.time()))
    db.commit()

def route(q: str) -> str:
    """Tiny LLM classifier → model name."""
    res = chat(model="qwen3:1.7b", think=False, options={"temperature": 0},
               format={"type": "object", "properties": {"level": {"enum": ["simple", "complex"]}},
                       "required": ["level"]},
               messages=[{"role": "system", "content":
                          "Classify the request. simple = greeting or short factual FAQ. "
                          "complex = needs reasoning, multiple steps, actions or comparisons."},
                         {"role": "user", "content": q}])
    return "llama3.2:3b" if json.loads(res.message.content)["level"] == "simple" else "llama3.1:8b"

def ask(q, roles=("employee",)):
    cached, how = cache_get(q, roles)
    if cached:
        return cached, f"cache:{how}"
    model = route(q)
    try:
        ans = chat(model=model, messages=[{"role": "user", "content": q}]).message.content
    except Exception:
        model = "llama3.1:8b" if model != "llama3.1:8b" else "llama3.2:3b"   # fallback
        ans = chat(model=model, messages=[{"role": "user", "content": q}]).message.content
    cache_put(q, roles, ans)
    return ans, model

for q in ["How do I reset my VPN password?", "how do i reset my vpn password",
          "What's the process to reset VPN credentials?"]:
    t = time.time(); ans, src = ask(q); print(f"{src:16} {time.time()-t:5.2f}s  {q}")
```

Expected pattern: the first question is routed to a model (seconds), the
second is an `exact` hit (normalised text matches), and the third is likely a
`semantic` hit, depending on the threshold.

---

### 6.1 Lessons from our build (stage 7, measured)

Code: [`app/router.py`](../../app/router.py), [`app/cache.py`](../../app/cache.py),
[`app/stage7_cache_router.py`](../../app/stage7_cache_router.py). Every design
choice below came from a small experiment on this machine (`llama3.1:8b`,
`llama3.2:3b`, `nomic-embed-text`, 17 GB RAM).

**1. Router: an embedding kNN beat both rules and an LLM classifier.**
We used 38 labelled messages: 22 in the test set and 16 fresh "held-out"
messages written after the router was designed.

| Router | Test | Held-out | Median latency | Costly errors* |
|---|---|---|---|---|
| Regex rules | 19/22 | **10/16** | 0 ms | 5 |
| **Embedding kNN (k=3, 28 examples)** | **20/22** | **15/16** | 14 ms | **0** |
| LLM `qwen3:1.7b` | 19/22 | n/a | 144 ms | 0 |
| LLM `llama3.2:3b` | 17/22 | n/a | 222 ms | 5 |

\* *Costly* means a personal-data or action question sent to the FAQ path.
That path has no tools and its answers are cached, so the user gets a wrong
answer. The opposite mistake (FAQ → agent) only costs time, so the router is
built to make its mistakes in that direction. The rules did well on the wording
they were written for and broke on new wording. The kNN also reuses the one
question embedding that the cache and retrieval need, so routing costs no extra
model call.

**2. "Easy" doesn't mean "safe for the small model".** On 12 handbook FAQs:

| FAQ model | Correct | Mean latency | Failures |
|---|---|---|---|
| `llama3.2:3b` | 10/12 | 1.3 s | Invented a dress-code policy with a made-up `dress-code.md` source; gave only the high-cost hotel limit |
| `llama3.1:8b` | **12/12** | 3.1 s | n/a |

FAQs therefore stay on the 8B model, and only greetings go to the 3B model.
The big saving comes from the cache, not from a smaller model.

**3. A threshold alone can't make a semantic cache safe.** Cosine similarity
of question embeddings (`nomic-embed-text`, `search_query:` prefix) on 10
paraphrase pairs and 10 near-miss pairs:

| Threshold | Paraphrase hits (of 10) | **False hits** (of 10) |
|---|---|---|
| 0.80 | 7 | **7** |
| 0.85 | 5 | **6** |
| 0.90 | 2 | 2 |
| 0.92 | 2 | 0 |
| 0.95 | 1 | 0 |

"Leave days for **full-time** employees" vs "… **part-time** employees" scores
**0.918**, higher than most real paraphrases. We added two more gates, both
measured:

| Gate | Cost | What it caught |
|---|---|---|
| 1. cosine ≥ 0.80 | free (vector reused) | unrelated questions; meals vs hotel (0.67) |
| 2. same top-1 handbook chunk | free (retrieval runs anyway) | "work remotely from home" vs "from another country"; meals vs hotel |
| 3. LLM verifier: "does this cached **answer** fully answer the **new** question?" | ~0.6 s (8B) | primary vs secondary caregiver; full-time vs part-time |

Verifier findings:
- **The 3B verifier failed completely:** it rejected even identical questions (0 hits).
- **Asking "are these two questions the same?" made the 8B far too strict** (3/10 hits).
- **Showing the cached answer and asking whether it answers the new question worked:** 9 of the 10 paraphrases above the gate hit.

**4. The first demo run found a real bug: never trust a single signal for a path with fewer checks.**
The 3B input judge labelled *"I forgot my VPN password, how do I reset it?"* as
a **greeting**. The greeting path has no RAG and no grounding check, and the
3B model invented a procedure ("click *Forgot Password* on the login page").
Fix: route to greeting only when the judge **and** the kNN agree. On the next
run the judge made the same mistake and the kNN override sent the question to
the FAQ path.

**5. Changing `num_ctx` reloads the model. This was our biggest latency bug.**
The cache verifier sent no `num_ctx` (so it used the default) and the greeting
path used 2048. Every other call used 8192. Ollama reloaded the model on every
switch, even though `ollama ps` showed it as loaded:

| | Run 2 (mixed `num_ctx`) | Run 3 (one `NUM_CTX` in `config.py`) |
|---|---|---|
| `load_duration` per model switch | 1.0–3.4 s | **0.00 s** |
| Semantic cache hit | 7–8 s | **1.7–2.7 s** |
| Prompt tokens reused from the KV (prefix) cache | **0** | **286–351 of ~450** |
| Slowest FAQ miss | 69 s | 26 s |

The prefix cache (level D) only works because the FAQ prompt
([`helpdesk_faq.v1.md`](../../app/prompts/helpdesk_faq.v1.md)) puts its static
rules first and the retrieved context last. It also leaves out the user's name
and the date, so one answer is correct for every employee with the same
permissions.

**6. Memory is the limit of a multi-model router.** With 8B + 3B + embeddings
loaded (~9 GB) next to normal desktop apps, macOS used 3.3–3.9 GB of swap
during our runs. If you see slow, variable latency, check `ollama ps`,
`sysctl vm.swapusage` and `OLLAMA_MAX_LOADED_MODELS`, or route fewer models.

**7. Final demo, 19/19 correct.** These are medians from one run on this
machine. Treat them as a pattern, not a benchmark.

| Path | Latency | LLM calls | Cached? |
|---|---|---|---|
| Blocked by regex | 0.00 s | 0 | n/a (never reaches the cache) |
| **Exact hit** (other casing, other employee, contractor with the same doc scopes) | **0.00 s** | 0 | hit |
| **Semantic hit** (3 gates) | **2.2 s** | 2 (judge + verifier) | hit |
| No handbook match (e.g. employee asks for salary bands) | 0.85 s | 1 | host-written "I don't know" |
| Greeting (3B) | 2.5 s | 2 | no (personalised) |
| FAQ miss (8B + grounding judge) | 14.9 s | 3–4 | stored if clean |
| Agent (tools, live data) | 18.8 s | 3+ | **never** |
| Stage 6 baseline (same VPN question) | 20.5 s | 4 | n/a |

What the demo also proves:
- **RBAC:** Sam's cached salary-band answer is in the `hr-confidential`
  namespace. Priya asking the exact same text gets a miss and a host-written
  "I don't know".
- **Invalidation:** an edited handbook (new `index.version`) makes every old entry miss.
- **Fallback:**
  - With a missing primary model, the 3B model answers.
  - The grounding check still runs on that answer.
  - The answer is **not stored**, because a degraded answer shouldn't become the cached truth.
- **What is never stored:** agent answers, answers changed by guardrails,
  fallback answers, and answers that mention the user's name.

Most of the remaining cost of a cache miss is the 8B grounding judge
(stage 6). Stage 8 (evals) is where you would measure whether a cheaper judge
is good enough.

---

## 7. Checklist: you understand this when you can…

- [ ] Name 4 cache levels (response exact and semantic, embedding, retrieval, model prefix).
- [ ] Build a correct cache key, and explain why role and versions must be in it.
- [ ] List what must never be cached.
- [ ] Explain the semantic-threshold trade-off and how to tune it with data.
- [ ] Compare rules, classifier, cascade and learned routers.
- [ ] Explain Ollama's `keep_alive`, prefix reuse, and the multi-model memory limits.
- [ ] Implement a fallback when a model fails.

---

## 8. Official sources and further reading

- Ollama FAQ (keep-alive, concurrency, `OLLAMA_MAX_LOADED_MODELS`, `OLLAMA_NUM_PARALLEL`): <https://docs.ollama.com/faq>
- Ollama API, Chat (`keep_alive`, `prompt_eval_cached_count`): <https://docs.ollama.com/api/chat>
- Chen, Zaharia, Zou (2023), *FrugalGPT*: <https://arxiv.org/abs/2305.05176>
- Ong et al. (2024), *RouteLLM: Learning to Route LLMs with Preference Data*: <https://arxiv.org/abs/2406.18665>
- RouteLLM (LMSYS) code: <https://github.com/lm-sys/RouteLLM>
- GPTCache (semantic cache library, Zilliz): <https://github.com/zilliztech/GPTCache>
- Anthropic, *Prompt caching* (the same prefix principle in a cloud API): <https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching>
- MCP 2026-07-28 list caching hints (`ttlMs`, `cacheScope`): <https://blog.modelcontextprotocol.io/posts/2026-07-28/>
