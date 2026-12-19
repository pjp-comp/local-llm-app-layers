"""Layer 8: a minimal tracer (spans in SQLite, OpenTelemetry GenAI attribute names).

    with trace("ask", user="E42", role="employee"):      # root span = one request
        with span("chat", **{"gen_ai.request.model": m}) as a:
            ...; a["gen_ai.usage.output_tokens"] = n      # add attributes inside

- `span()` records ONLY inside an active `trace()`. Stages 1-7 call the same
  instrumented code without a trace, so they write nothing and behave as before.
- Context propagates with `contextvars`, which also works across `await`.
- Privacy (docs/08 §3.7): string attributes pass through the layer 6 PII
  redactor, user ids are pseudonymised, prompt/answer CONTENT is not recorded
  unless TRACE_CONTENT=1 (the OTel GenAI conventions make content opt-in too).
- Attribute names follow the OTel GenAI semantic conventions (status:
  development): gen_ai.operation.name, gen_ai.request.model,
  gen_ai.usage.input_tokens / output_tokens. Ollama durations are nanoseconds.
"""
import contextvars
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

TRACE_PATH = Path(__file__).parent / "data" / "traces.db"
RECORD_CONTENT = os.getenv("TRACE_CONTENT") == "1"
NS = 1e9

_current: contextvars.ContextVar = contextvars.ContextVar("span", default=None)   # (trace_id, span_id)
_local = threading.local()   # one connection PER THREAD: a web server calls us from a thread pool


def db() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _local.conn = sqlite3.connect(TRACE_PATH, timeout=10)
        conn.execute("""CREATE TABLE IF NOT EXISTS spans(trace_id TEXT, span_id TEXT, parent_id TEXT,
                       name TEXT, start REAL, dur_ms REAL, status TEXT, attrs TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id)")
    return conn


def pseudonymise(user_id: str) -> str:
    """Stable but not reversible without the salt: lets you group traces per user."""
    salt = os.getenv("TRACE_SALT", "dev-trace-salt")
    return "u_" + hashlib.sha256(f"{salt}:{user_id}".encode()).hexdigest()[:10]


def _clean(attrs: dict) -> dict:
    from guardrails import redact_pii          # lazy: avoid an import cycle
    out = {}
    for k, v in attrs.items():
        if isinstance(v, str):
            v = redact_pii(v, allow_company_email=True)[0][:500]
        out[k] = v
    return out


def active() -> bool:
    return _current.get() is not None


def current_trace_id() -> str | None:
    cur = _current.get()
    return cur[0] if cur else None


@contextmanager
def _record(name: str, parent: tuple | None, attrs: dict):
    trace_id = parent[0] if parent else uuid.uuid4().hex[:12]
    span_id = uuid.uuid4().hex[:8]
    token = _current.set((trace_id, span_id))
    t0, status = time.time(), "ok"
    try:
        yield attrs
    except BaseException as e:
        status, attrs["error.type"] = "error", type(e).__name__
        raise
    finally:
        _current.reset(token)
        db().execute("INSERT INTO spans VALUES (?,?,?,?,?,?,?,?)",
                     (trace_id, span_id, parent[1] if parent else None, name, t0,
                      (time.time() - t0) * 1e3, status, json.dumps(_clean(attrs), default=str)))
        db().commit()


@contextmanager
def trace(name: str, **attrs):
    """Start a new trace (root span)."""
    with _record(name, None, attrs) as a:
        yield a


@contextmanager
def span(name: str, **attrs):
    """Child span of the current one; a no-op outside a trace."""
    parent = _current.get()
    if parent is None:
        yield attrs
        return
    with _record(name, parent, attrs) as a:
        yield a


def content(text: str) -> str | None:
    """Prompt/answer text is recorded only when explicitly enabled."""
    return text if RECORD_CONTENT else None


def llm_attrs(a: dict, res) -> None:
    """Copy Ollama response stats (object or dict) onto a span, OTel GenAI names."""
    get = (lambda k: res.get(k)) if isinstance(res, dict) else (lambda k: getattr(res, k, None))
    a["gen_ai.usage.input_tokens"] = get("prompt_eval_count")
    a["gen_ai.usage.output_tokens"] = get("eval_count")
    a["gen_ai.response.finish_reasons"] = get("done_reason")
    if get("prompt_eval_cached_count") is not None:
        a["ollama.prompt_eval_cached_count"] = get("prompt_eval_cached_count")
    if get("load_duration"):
        a["ollama.load_s"] = round(get("load_duration") / NS, 3)
    if get("eval_count") and get("eval_duration"):
        a["ollama.tokens_per_s"] = round(get("eval_count") / (get("eval_duration") / NS), 1)


# ─────────────────────────────────────────────────────────────────────────────
# User feedback (docs/08 §3.5: the 👎 rate is the closest proxy to real quality)
# ─────────────────────────────────────────────────────────────────────────────
def trace_owner(trace_id: str) -> str | None:
    row = db().execute("SELECT attrs FROM spans WHERE trace_id=? AND parent_id IS NULL", (trace_id,)).fetchone()
    return json.loads(row[0]).get("user") if row else None


def record_feedback(trace_id: str, user: str, rating: int, comment: str = "") -> None:
    db().execute("CREATE TABLE IF NOT EXISTS feedback(trace_id TEXT PRIMARY KEY, user TEXT, rating INTEGER, "
                 "comment TEXT, ts REAL)")
    db().execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?,?)",
                 (trace_id, user, rating, _clean({"c": comment})["c"], time.time()))
    db().commit()


def feedback_summary() -> dict:
    db().execute("CREATE TABLE IF NOT EXISTS feedback(trace_id TEXT PRIMARY KEY, user TEXT, rating INTEGER, "
                 "comment TEXT, ts REAL)")
    up, down = (db().execute("SELECT COUNT(*) FROM feedback WHERE rating=?", (r,)).fetchone()[0] for r in (1, -1))
    return {"thumbs_up": up, "thumbs_down": down, "down_rate": round(down / (up + down), 3) if up + down else None}


# ─────────────────────────────────────────────────────────────────────────────
# Reading traces back
# ─────────────────────────────────────────────────────────────────────────────
def spans_of(trace_id: str) -> list[dict]:
    rows = db().execute("SELECT span_id, parent_id, name, start, dur_ms, status, attrs FROM spans "
                        "WHERE trace_id=? ORDER BY start", (trace_id,)).fetchall()
    return [dict(span_id=r[0], parent_id=r[1], name=r[2], start=r[3], dur_ms=r[4], status=r[5],
                 attrs=json.loads(r[6])) for r in rows]


def last_trace_ids(n: int = 5) -> list[str]:
    rows = db().execute("SELECT trace_id FROM spans WHERE parent_id IS NULL ORDER BY start DESC LIMIT ?",
                        (n,)).fetchall()
    return [r[0] for r in rows][::-1]


SHOW = ["route", "path", "cache", "gen_ai.request.model", "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens", "ollama.prompt_eval_cached_count", "ollama.load_s", "purpose",
        "gen_ai.tool.name", "result", "top_score", "chunks", "verdict", "failed", "category", "error.type"]


def render_tree(trace_id: str) -> str:
    spans = spans_of(trace_id)
    kids: dict = {}
    for s in spans:
        kids.setdefault(s["parent_id"], []).append(s)
    lines = []

    def walk(s, prefix, last, root=False):
        a = s["attrs"]
        shown = "  ".join(f"{k.removeprefix('gen_ai.').removeprefix('ollama.')}={a[k]}" for k in SHOW
                          if a.get(k) not in (None, "", []))
        branch = "" if root else ("└─ " if last else "├─ ")
        flag = " ❌" if s["status"] == "error" else ""
        lines.append(f"{prefix}{branch}{s['name']:<{max(1, 22 - len(prefix))}} {s['dur_ms']:8.0f} ms{flag}  {shown[:140]}")
        children = kids.get(s["span_id"], [])
        for i, c in enumerate(children):
            walk(c, prefix + ("" if root else ("   " if last else "│  ")), i == len(children) - 1)

    for r in kids.get(None, []):
        a = r["attrs"]
        lines.append(f"trace {trace_id}  user={a.get('user')} role={a.get('role')}  "
                     f"total={r['dur_ms'] / 1e3:.2f}s")
        walk(r, "", True, root=True)
    return "\n".join(lines)
