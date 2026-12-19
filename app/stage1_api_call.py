"""Stage 1: API call (layer 1).

Two modes:

    python app/stage1_api_call.py demo   # 5 guided experiments with the raw HTTP API
    python app/stage1_api_call.py chat   # interactive terminal chatbot with memory

Concepts covered (see docs/01-api-call/README.md):
  - POST /api/chat request/response shape, raw with `requests`
  - token counts + durations (nanoseconds!) -> tokens/second
  - streaming (NDJSON) and time-to-first-token
  - statelessness: "memory" is just resending history
  - temperature + seed
  - structured output with a JSON Schema (`format`) + Pydantic validation
  - the official `ollama` Python library
"""
import json
import sys
import time
from typing import Literal

import requests
from ollama import Client, ResponseError
from pydantic import BaseModel

from config import CHAT_MODEL, CHAT_OPTIONS, OLLAMA_URL, REQUEST_TIMEOUT_S

NS = 1e9  # Ollama durations are in nanoseconds


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def chat_raw(messages: list[dict], **extra) -> dict:
    """One non-streaming call to POST /api/chat using plain HTTP."""
    body = {"model": CHAT_MODEL, "messages": messages, "stream": False,
            "options": CHAT_OPTIONS, **extra}
    resp = requests.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=REQUEST_TIMEOUT_S)
    resp.raise_for_status()
    return resp.json()


def stats(r: dict) -> str:
    """Human-readable metrics from a final response object."""
    tps = r["eval_count"] / (r["eval_duration"] / NS) if r.get("eval_duration") else 0
    return (f"in={r.get('prompt_eval_count', 0)} tok | out={r['eval_count']} tok | "
            f"{tps:.1f} tok/s | load={r.get('load_duration', 0) / NS:.2f}s | "
            f"total={r['total_duration'] / NS:.2f}s | done_reason={r.get('done_reason')}")


def header(title: str) -> None:
    print(f"\n{'═' * 78}\n{title}\n{'═' * 78}")


# ─────────────────────────────────────────────────────────────────────────────
# DEMO mode: guided experiments
# ─────────────────────────────────────────────────────────────────────────────
def demo_1_basic_call() -> None:
    header("1) Basic non-streaming call: the raw request and response")
    messages = [{"role": "user", "content": "In one sentence, what is an API?"}]
    print("REQUEST  →", json.dumps({"model": CHAT_MODEL, "messages": messages, "stream": False}))
    r = chat_raw(messages)
    printable = {k: v for k, v in r.items() if k != "message"}
    print("RESPONSE ← message.content:", r["message"]["content"])
    print("RESPONSE ← metadata:", json.dumps(printable, indent=2))
    print("STATS    :", stats(r))
    print("👉 Durations are NANOSECONDS. A big load_duration means a cold start (model loaded from disk).")


def demo_2_streaming() -> None:
    header("2) Streaming: NDJSON chunks and time-to-first-token (TTFT)")
    body = {"model": CHAT_MODEL, "stream": True, "options": CHAT_OPTIONS,
            "messages": [{"role": "user", "content": "List 3 benefits of streaming responses, briefly."}]}
    t0 = time.perf_counter()
    ttft, chunks, final = None, 0, {}
    with requests.post(f"{OLLAMA_URL}/api/chat", json=body, stream=True, timeout=REQUEST_TIMEOUT_S) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)              # one JSON object per line
            chunks += 1
            piece = chunk["message"]["content"]
            if piece and ttft is None:
                ttft = time.perf_counter() - t0
            print(piece, end="", flush=True)
            if chunk.get("done"):
                final = chunk                     # last chunk carries the metrics
    print(f"\n\nchunks={chunks} | TTFT={ttft:.2f}s | total={time.perf_counter() - t0:.2f}s")
    print("STATS    :", stats(final))
    print("👉 Same total time as non-streaming, but the user sees text after TTFT seconds.")


def demo_3_statelessness() -> None:
    header("3) Statelessness: the server remembers NOTHING between calls")
    first = [{"role": "user", "content": "Hi, my name is Priya and I work in Finance."}]
    r1 = chat_raw(first)
    print("call 1 user     : My name is Priya...")
    print("call 1 assistant:", r1["message"]["content"][:150])

    r2 = chat_raw([{"role": "user", "content": "What is my name and department?"}])
    print("\ncall 2 WITHOUT history →", r2["message"]["content"][:200])

    with_history = first + [r1["message"], {"role": "user", "content": "What is my name and department?"}]
    r3 = chat_raw(with_history)
    print("call 2 WITH history    →", r3["message"]["content"][:200])
    print(f"\n👉 Input tokens grew from {r2['prompt_eval_count']} to {r3['prompt_eval_count']}: "
          "'memory' = resending the conversation every time.")


def demo_4_temperature() -> None:
    header("4) Temperature and seed: randomness control")
    q = [{"role": "user", "content": "Suggest a creative name for an internal IT helpdesk bot. Reply with the name only."}]
    for temp, seed in [(0.0, None), (0.0, None), (1.2, None), (1.2, None), (1.2, 42), (1.2, 42)]:
        opts = {**CHAT_OPTIONS, "temperature": temp, "num_predict": 20}
        if seed is not None:
            opts["seed"] = seed
        r = chat_raw(q, options=opts)
        print(f"temperature={temp:<4} seed={str(seed):<5} → {r['message']['content'].strip()}")
    print("👉 temp 0 = same answer each time. High temp = varied. A fixed seed makes even "
          "high temp reproducible (useful for tests/evals).")


class TicketTriage(BaseModel):
    category: Literal["leave", "it", "expenses", "remote_work", "other"]
    urgent: bool
    summary: str


def demo_5_structured_output() -> None:
    header("5) Structured output: JSON Schema in `format` + Pydantic validation")
    requests_to_triage = [
        "My laptop screen is cracked and I have a client demo in 1 hour!",
        "How many days of leave can I carry over to next year?",
        "Can I claim the cost of a new monitor for working from home?",
    ]
    for text in requests_to_triage:
        r = chat_raw(
            [{"role": "user", "content": f"Triage this employee request. Return JSON with "
                                         f"category, urgent, summary (max 10 words).\nRequest: {text}"}],
            format=TicketTriage.model_json_schema(),      # constrains the output
            options={**CHAT_OPTIONS, "temperature": 0},
        )
        triage = TicketTriage.model_validate_json(r["message"]["content"])   # validates it
        print(f"• {text}\n    → {triage.model_dump()}")
    print("👉 Code can now rely on the shape. Always validate; never regex-parse free text.")


def run_demo() -> None:
    print(f"Model: {CHAT_MODEL} @ {OLLAMA_URL}   options: {CHAT_OPTIONS}")
    for step in (demo_1_basic_call, demo_2_streaming, demo_3_statelessness,
                 demo_4_temperature, demo_5_structured_output):
        step()
    print("\n✅ Demo finished. Try the chatbot: python app/stage1_api_call.py chat")


# ─────────────────────────────────────────────────────────────────────────────
# CHAT mode: interactive chatbot using the official `ollama` library
# ─────────────────────────────────────────────────────────────────────────────
HELP = """commands:
  /history        show the messages that will be sent next turn
  /reset          clear the conversation (start fresh)
  /model <name>   switch model, e.g. /model llama3.2:3b
  /temp <value>   set temperature, e.g. /temp 0.9
  /help           this help
  /quit           exit"""

MAX_HISTORY_MESSAGES = 20   # keep the request size bounded (context window!)


def run_chat() -> None:
    client = Client(host=OLLAMA_URL, timeout=REQUEST_TIMEOUT_S)
    model, options = CHAT_MODEL, dict(CHAT_OPTIONS)
    history: list[dict] = []

    print(f"HelpDesk Buddy - stage 1 (raw model, no system prompt yet). Model: {model}")
    print("Type a message, or /help.  Note: no system prompt, no handbook. Answers may be made up!\n")

    while True:
        try:
            user = input("you › ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user:
            continue

        # ── commands ──
        if user.startswith("/"):
            cmd, _, arg = user.partition(" ")
            if cmd == "/quit":
                break
            elif cmd == "/reset":
                history.clear()
                print("(conversation cleared)")
            elif cmd == "/history":
                print(json.dumps(history, indent=2, ensure_ascii=False) if history else "(empty)")
            elif cmd == "/model" and arg:
                model = arg
                print(f"(model → {model})")
            elif cmd == "/temp" and arg:
                options["temperature"] = float(arg)
                print(f"(temperature → {options['temperature']})")
            else:
                print(HELP)
            continue

        # ── one chat turn ──
        history.append({"role": "user", "content": user})
        history[:] = history[-MAX_HISTORY_MESSAGES:]        # trim oldest turns

        print("bot › ", end="", flush=True)
        reply, final, ttft, t0 = "", None, None, time.perf_counter()
        try:
            for chunk in client.chat(model=model, messages=history, options=options, stream=True):
                piece = chunk.message.content
                if piece and ttft is None:
                    ttft = time.perf_counter() - t0
                reply += piece
                print(piece, end="", flush=True)
                if chunk.done:
                    final = chunk
        except ResponseError as e:                 # e.g. model not found (HTTP 404)
            history.pop()
            print(f"\n[error from Ollama: {e.error}]")
            continue
        except ConnectionError:
            history.pop()
            print("\n[cannot reach Ollama - is it running?]")
            continue

        history.append({"role": "assistant", "content": reply})   # ← this IS the memory
        tps = final.eval_count / (final.eval_duration / NS) if final.eval_duration else 0
        print(f"\n      [{model} | in={final.prompt_eval_count} out={final.eval_count} tok | "
              f"TTFT={ttft or 0:.2f}s | {tps:.1f} tok/s | history={len(history)} msgs]\n")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "chat"
    try:
        {"demo": run_demo, "chat": run_chat}.get(mode, lambda: print(__doc__))()
    except requests.ConnectionError:
        print(f"Cannot reach Ollama at {OLLAMA_URL}. Start the Ollama app or run `ollama serve`.")
        sys.exit(1)
