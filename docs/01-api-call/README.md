# 1. API Call: Talking to a Model

> **Layer 1 of 8.** Every other layer wraps this one. If you understand exactly
> what goes into and comes out of a single model call, the rest of the stack is
> just "code around that call".

---

## 1. What it is

An **LLM API call** is an HTTP request that sends text (and optionally images
or tool definitions) to an inference server. The server runs the model and
returns the generated text plus metadata.

**Analogy:** a very knowledgeable colleague with **no memory**. Each time you
talk to them you must hand over the entire conversation so far on a sheet of
paper. They read the whole sheet, write the next reply, and forget everything
the moment they hand it back.

**Ollama** is the inference server in this project. It runs open-weight models
on your machine and exposes a REST API at `http://localhost:11434`.

```
┌──────────────┐   HTTP POST /api/chat (JSON)   ┌──────────────────────┐
│  Your code   │ ─────────────────────────────► │ Ollama server        │
│  (client)    │                                │  ├─ loads model into │
│              │ ◄───────────────────────────── │  │  RAM/VRAM          │
└──────────────┘   JSON (or NDJSON stream)      │  └─ generates tokens │
                                                └──────────────────────┘
```

---

## 2. Why it matters

- It is the **only** way your app reaches the model. Prompts, RAG context and
  tool results all end up as fields in this one request.
- Most "weird" LLM behaviour is explained by the request: a missing history,
  a truncated context window, a high temperature, or the wrong model.
- Cost and latency (in the cloud) or speed and memory (locally) are decided
  here: how many tokens you send, how many you allow back, and which model you call.

---

## 3. How it works

### 3.1 How a model generates text

1. Your text is split into **tokens**: sub-word pieces. A rough rule for English
   is about 1 token ≈ ¾ of a word, but it varies by model and tokenizer.
2. The model reads all input tokens (the **prompt evaluation** or *prefill*
   phase).
3. It predicts a probability distribution for the **next token**, **samples** one,
   appends it, and repeats (the **generation** or *decode* phase).
4. It stops at an end-of-sequence token, a `stop` string, or the `num_predict` limit.

```
"What is the leave policy?"  →  [What][ is][ the][ leave][ policy][?]
                                        │ prefill (fast, parallel)
                                        ▼
                         next-token loop (slow, one at a time):
                         "Employees" → " get" → " 20" → " days" → ... → <eos>
```

This is why the metrics in section 3.6 have separate *prompt eval* and *eval*
timings.

### 3.2 Ollama's main endpoints

| Endpoint | Purpose |
|---|---|
| `POST /api/chat` | **Chat**: send a list of role-tagged messages. *We use this the most.* |
| `POST /api/generate` | Single prompt in, completion out (no message list) |
| `POST /api/embed` | Turn text into vectors (used in RAG, layer 3) |
| `GET /api/tags` | List local models (`ollama list`) |
| `POST /api/show` | Model details: template, parameters, capabilities |
| `GET /api/ps` | Models currently loaded in memory |
| `/v1/...` | OpenAI-compatible endpoints, so OpenAI SDKs work against Ollama |

### 3.3 The `/api/chat` request

```json
{
  "model": "llama3.1:8b",
  "messages": [
    {"role": "system",    "content": "You are a helpful HR assistant."},
    {"role": "user",      "content": "How many leave days do I get?"},
    {"role": "assistant", "content": "Full-time employees get 20 days."},
    {"role": "user",      "content": "And part-time?"}
  ],
  "stream": false,
  "options": { "temperature": 0.2, "num_ctx": 8192, "num_predict": 300 },
  "keep_alive": "10m"
}
```

| Field | Meaning |
|---|---|
| `model` | Which local model to run (`ollama list` shows the names) |
| `messages` | The whole conversation. Roles: `system`, `user`, `assistant`, `tool` |
| `stream` | Defaults to **`true`**. Set it to `false` to get one JSON object |
| `options` | Sampling and runtime settings (see 3.5) |
| `format` | `"json"` or a **JSON Schema** object for structured output (see 3.7) |
| `tools` | Function definitions the model may call (layer 4) |
| `think` | Turns "thinking" on or off for reasoning-capable models (e.g. `qwen3`) |
| `keep_alive` | How long the model stays loaded after the call (`"5m"`, `0` = unload now) |

### 3.4 Statelessness and chat history

The server **remembers nothing between calls**. "Memory" is just your code
appending every turn to `messages` and resending the whole list:

```
call 1: [system, user1]                         → assistant1
call 2: [system, user1, assistant1, user2]      → assistant2
call 3: [system, user1, assistant1, user2, assistant2, user3] → ...
```

As a result:
- Requests grow with every turn, so later replies are slower and the history
  eventually exceeds the context window.
- You own the history, so you can **trim** it (keep the last N turns),
  **summarise** older turns, or **inject** extra content such as retrieved
  documents (layer 3).

### 3.5 Key options (`options` object)

| Option | What it controls | Practical guidance |
|---|---|---|
| `temperature` | Randomness. 0 = most likely token, higher = more varied | 0–0.3 for factual Q&A, extraction and tools; 0.7+ for creative writing |
| `top_p` | Sample only from the smallest set of tokens whose probabilities add up to p | Usually leave at the default; tune *either* this *or* temperature |
| `top_k` | Sample only from the k most likely tokens | Usually leave at the default |
| `min_p` | Drop tokens below p × (probability of the top token) | An alternative to top_p |
| `seed` | Fixes the random seed | Makes runs reproducible for tests and evals |
| `stop` | Strings that end generation | e.g. `["\nUser:"]` |
| `num_predict` | Maximum tokens to generate | Prevents runaway output (OWASP LLM10) |
| `num_ctx` | **Context window size** in tokens (input + output) | ⚠️ See below |

> ⚠️ **`num_ctx` is the most common local-LLM bug.** The model may *support*
> a 128K context (Llama 3.1 does), but Ollama allocates a smaller default window
> for speed and memory. The default depends on your Ollama version and hardware.
> If prompt + history + RAG context exceed `num_ctx`, the oldest tokens are
> **silently dropped**, and the model "forgets" your system prompt.
> Set `num_ctx` explicitly once you add RAG, and check `prompt_eval_count` in the
> response.

### 3.6 The response

Non-streaming `/api/chat` response (abridged):

```json
{
  "model": "llama3.1:8b",
  "message": { "role": "assistant", "content": "Part-time employees get..." },
  "done": true,
  "done_reason": "stop",
  "total_duration": 2154000000,
  "load_duration":   12000000,
  "prompt_eval_count": 61,
  "prompt_eval_duration": 180000000,
  "eval_count": 42,
  "eval_duration": 1900000000
}
```

| Field | Meaning |
|---|---|
| `message.content` | The generated text |
| `message.tool_calls` | Present if the model wants to call a tool (layer 4) |
| `message.thinking` | Reasoning text when `think` is enabled |
| `done_reason` | Why it stopped (e.g. `stop` = natural end, `length` = hit `num_predict`) |
| `prompt_eval_count` | **Input tokens** processed |
| `eval_count` | **Output tokens** generated |
| `*_duration` | **Nanoseconds** (divide by 1e9 for seconds) |
| `load_duration` | Time to load the model into memory. Large on a cold start, near 0 when warm |

Useful derived numbers (you'll log these in layer 8):

```
generation speed (tokens/s) = eval_count / (eval_duration / 1e9)
total latency (s)           = total_duration / 1e9
```

### 3.7 Streaming

With `"stream": true` (the default) Ollama returns **NDJSON**: one JSON object
per line, each carrying a small piece of `message.content`. The last line has
`"done": true` and the metrics.

```
{"message":{"role":"assistant","content":"Part"},"done":false}
{"message":{"role":"assistant","content":"-time"},"done":false}
...
{"message":{"role":"assistant","content":""},"done":true,"eval_count":42,...}
```

**Why stream?** The total time is the same, but the user sees the first words
almost immediately (**time to first token, TTFT**). Use it for chat UIs. Skip
it for background jobs and anything you need to parse as a whole (JSON output).

### 3.8 Structured output (`format`)

When code (not a human) consumes the answer, ask for JSON. Pass a **JSON
Schema** as `format` and Ollama constrains generation to match it:

```json
"format": {
  "type": "object",
  "properties": {
    "category": {"type": "string", "enum": ["leave", "it", "expenses", "other"]},
    "urgent":   {"type": "boolean"}
  },
  "required": ["category", "urgent"]
}
```

Tips from the official docs: also **describe the expected JSON in the prompt**,
and use a **low temperature**. Always validate the result in code (e.g. with
Pydantic).

### 3.9 Model lifecycle and performance

- **Cold start:** the first call loads the model from disk into memory
  (`load_duration` can be seconds). After that it stays loaded for `keep_alive`
  (5 minutes by default).
- **Model size and speed:** `qwen3:1.7b` < `llama3.2:3b` < `llama3.1:8b`. Bigger
  models are smarter but slower and need more memory. Layer 7 (router) exploits
  this.
- Use `ollama ps` to see what is loaded and whether it runs on GPU or CPU.

### 3.10 Errors and resilience

| Symptom | Likely cause | Fix |
|---|---|---|
| `Connection refused` on :11434 | Server not running | Start the Ollama app or run `ollama serve` |
| HTTP 404 `model not found` | Model not pulled or a typo in the name | `ollama pull <model>` |
| Very slow first call | Cold model load | Warm up, raise `keep_alive` |
| Reply ignores early instructions | Context overflow | Raise `num_ctx`, trim history |
| Reply cut off mid-sentence | `done_reason: "length"` | Raise `num_predict` |
| Invalid JSON | No `format`, or a model too small | Use a `format` schema, validate, retry |

Production habits: **set timeouts**, **retry with exponential backoff** on
connection errors (never on validation errors that will just repeat), and
**cap output tokens**.

---

## 4. Design choices and trade-offs

| Choice | Options | Trade-off |
|---|---|---|
| Endpoint | `/api/chat` vs `/api/generate` | Chat handles roles and history; generate is simpler for one-shot tasks |
| Client | Raw `requests` vs the `ollama` library vs an OpenAI SDK on `/v1` | Raw = learn the protocol; library = convenience and types; OpenAI SDK = easy to swap providers |
| Streaming | On / off | Better perceived latency vs simpler parsing |
| Temperature | Low / high | Consistency vs variety |
| Context size | Small / large `num_ctx` | Speed and memory vs how much history and RAG fits |

---

## 5. Common mistakes

1. Expecting the server to remember earlier messages (it doesn't; resend history).
2. Forgetting `"stream": false` and then failing to `json.loads` an NDJSON body.
3. Leaving `num_ctx` at the default while stuffing in long documents.
4. Using high temperature for extraction or tool calls.
5. Treating durations as milliseconds (they are **nanoseconds**).
6. No timeout, so one stuck call hangs your app.
7. Parsing free-text answers with regex instead of using `format`.

---

## 6. Mini code examples

> Requirements: `pip install requests ollama pydantic`, plus `ollama pull llama3.1:8b`.

### 6.1 curl (see the raw protocol)

```bash
curl http://localhost:11434/api/chat -d '{
  "model": "llama3.1:8b",
  "messages": [{"role": "user", "content": "Say hello in 5 words."}],
  "stream": false
}'
```

### 6.2 Raw HTTP with `requests` (non-streaming)

```python
import requests

OLLAMA = "http://localhost:11434"

resp = requests.post(
    f"{OLLAMA}/api/chat",
    json={
        "model": "llama3.1:8b",
        "messages": [{"role": "user", "content": "What is an API? One sentence."}],
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 100},
    },
    timeout=120,
)
resp.raise_for_status()
data = resp.json()

print(data["message"]["content"])
tps = data["eval_count"] / (data["eval_duration"] / 1e9)
print(f"in={data['prompt_eval_count']} out={data['eval_count']} speed={tps:.1f} tok/s")
```

### 6.3 Streaming with `requests`

```python
import json, requests

with requests.post(
    "http://localhost:11434/api/chat",
    json={"model": "llama3.1:8b",
          "messages": [{"role": "user", "content": "Explain tokens briefly."}]},
    stream=True, timeout=120,
) as r:
    for line in r.iter_lines():
        if not line:
            continue
        chunk = json.loads(line)
        print(chunk["message"]["content"], end="", flush=True)
        if chunk.get("done"):
            print(f"\n[{chunk['eval_count']} tokens]")
```

### 6.4 The official `ollama` Python library and a chat loop with memory

```python
from ollama import chat

history = [{"role": "system", "content": "You are concise."}]

while True:
    user = input("you> ")
    if user in {"exit", "quit"}:
        break
    history.append({"role": "user", "content": user})

    reply = ""
    for chunk in chat(model="llama3.1:8b", messages=history, stream=True):
        piece = chunk.message.content
        reply += piece
        print(piece, end="", flush=True)
    print()

    history.append({"role": "assistant", "content": reply})  # ← this IS the memory
    history = history[:1] + history[-20:]                    # keep system + last 20 msgs
```

### 6.5 Structured output with Pydantic

```python
from ollama import chat
from pydantic import BaseModel
from typing import Literal

class Ticket(BaseModel):
    category: Literal["leave", "it", "expenses", "other"]
    urgent: bool
    summary: str

msg = "My laptop won't boot and I have a client demo in an hour!"
res = chat(
    model="llama3.1:8b",
    messages=[{"role": "user",
               "content": f"Classify this request as JSON (category, urgent, summary): {msg}"}],
    format=Ticket.model_json_schema(),
    options={"temperature": 0},
)
ticket = Ticket.model_validate_json(res.message.content)
print(ticket)
```

### 6.1 Run it in this repo (stage 1)

Code: [app/stage1_api_call.py](../../app/stage1_api_call.py) and the shared
helpers in [app/llm.py](../../app/llm.py) and [app/config.py](../../app/config.py).

```bash
python app/stage1_api_call.py demo   # 5 guided experiments with the raw HTTP API
python app/stage1_api_call.py chat   # terminal chatbot: /reset /history /model <name> /temp <t> /quit
```

| Demo | What to watch |
|---|---|
| 1 Basic call | The response fields: `eval_count` (tokens), durations in **nanoseconds**, tokens/second |
| 2 Streaming | Time to first token versus total time. Streaming feels faster but isn't. |
| 3 Statelessness | The model "remembers" only because the history is resent each time |
| 4 Temperature | Same prompt at different temperatures and seeds: variety versus repeatability |
| 5 Structured output | A JSON Schema in `format`, validated with Pydantic |

**Change one thing:** in `chat`, run `/model llama3.2:3b` and ask the same
question again. Compare quality and speed. Then try `/temp 1.5`.

**Used later:** the fixed `num_ctx` in `config.py` comes from stage 7. Changing
`num_ctx` between calls makes Ollama reload the model (see guide 7, section 6.1).

---

## 7. Checklist: you understand this when you can…

- [ ] Explain why the model "forgets" unless you resend history.
- [ ] Describe tokens, prefill vs decode, and why output tokens are slower.
- [ ] Call `/api/chat` with curl, `requests` and the `ollama` library.
- [ ] Explain `temperature`, `num_predict`, `num_ctx` and `seed`, and when to change each.
- [ ] Compute tokens/second from a response (and know durations are in ns).
- [ ] Choose streaming vs non-streaming for a given use case.
- [ ] Get validated JSON back using `format` plus Pydantic.
- [ ] Diagnose connection refused, model not found, truncation and context overflow.

---

## 8. Official sources and further reading

- Ollama API, Chat: <https://docs.ollama.com/api/chat>
- Ollama API, Generate: <https://docs.ollama.com/api/generate>
- Ollama API reference (GitHub): <https://github.com/ollama/ollama/blob/main/docs/api.md>
- Ollama structured outputs: <https://docs.ollama.com/capabilities/structured-outputs>
- Ollama blog, *Structured outputs*: <https://ollama.com/blog/structured-outputs>
- Ollama FAQ (context size, keep-alive, concurrency): <https://docs.ollama.com/faq>
- Ollama Python library: <https://github.com/ollama/ollama-python>
- Model pages: <https://ollama.com/library/llama3.1>, <https://ollama.com/library/qwen3>

*Facts were checked against the official Ollama docs on 2026-11-20. APIs evolve,
so re-check field names if something doesn't match.*
