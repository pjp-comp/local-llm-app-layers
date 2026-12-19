"""Stage 8: Observability + Evals (layer 8) for the stage 7 assistant.

Modes:
    python app/stage8_observability_evals.py eval [--tag NAME] [--runs N]   # golden set, scored, traced
    python app/stage8_observability_evals.py compare RUN_A RUN_B            # regression gate (exit 1 if worse)
    python app/stage8_observability_evals.py retrieval                      # hit@k + MRR (no LLM)
    python app/stage8_observability_evals.py judges                         # grounding judge vs human labels
    python app/stage8_observability_evals.py traces [--last N | TRACE_ID]   # trace trees
    python app/stage8_observability_evals.py metrics                        # p50/p95, cache, router, blocks
    python app/stage8_observability_evals.py ask "question" [--user priya]  # one traced request

Data:
    app/evals/golden.jsonl            36 hand-written cases, 11 types (fresh wording, not the demo questions)
    app/evals/grounding_labels.jsonl  18 answers labelled supported / unsupported by hand
    app/data/traces.db                spans (SQLite)           - gitignored
    app/data/eval_runs/*.json         one file per eval run    - gitignored

Concepts (docs/08-observability-evals/README.md): traces/spans, OTel GenAI attributes,
golden datasets, code-based scorers first, retrieval vs generation metrics,
validating an LLM judge against human labels, regression gates.
"""
import argparse
import asyncio
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import httpx
import numpy as np
from mcp import Client

import auth
import cache as cache_mod
import guardrails as g
import tracing
from config import CHAT_MODEL, EMBED_MODEL, SMALL_MODEL
from rag import Index, format_context
from stage4_mcp_tools import DB_PATH, MIN_SCORE, PROMPT_VERSION, TOP_K, server_params
from stage6_guardrails import FULL_SCOPE, GuardedAssistant, principal_for
from stage7_cache_router import FAQ_PROMPT, SmartAssistant

EVAL_DIR = Path(__file__).parent / "evals"
RUNS_DIR = Path(__file__).parent / "data" / "eval_runs"
EVAL_CACHE = Path(__file__).parent / "data" / "eval_cache.db"   # never touches the user's cache
PASS_GATE = 0.90            # used by tests/test_evals_llm.py as the regression gate


def load_jsonl(name: str) -> list[dict]:
    return [json.loads(l) for l in (EVAL_DIR / name).read_text().splitlines() if l.strip()]


def config_snapshot(index: Index) -> dict:
    """Everything needed to reproduce a run (docs/08 mistake 5)."""
    return {"chat_model": CHAT_MODEL, "small_model": SMALL_MODEL, "embed_model": EMBED_MODEL,
            "agent_prompt": f"helpdesk_agent/{PROMPT_VERSION}", "faq_prompt": "/".join(FAQ_PROMPT),
            "index_version": index.version, "top_k": TOP_K, "min_score": MIN_SCORE,
            "semantic_gate": cache_mod.SEMANTIC_GATE, "verifier": cache_mod.VERIFIER_MODEL,
            "intent_judge": g.INPUT_JUDGE_MODEL, "grounding_judge": g.GROUNDING_JUDGE_MODEL}


# ─────────────────────────────────────────────────────────────────────────────
# Scoring: code-based checks, evidence read back from the TRACE
# ─────────────────────────────────────────────────────────────────────────────
def facts_from_trace(trace_id: str) -> dict:
    spans = tracing.spans_of(trace_id)
    sources, tools, models = set(), [], Counter()
    tokens_in = tokens_out = 0
    for s in spans:
        a = s["attrs"]
        if s["name"] == "retrieve":
            sources |= {c.split("#")[0] for c in a.get("chunks", [])}
        if s["name"] == "execute_tool":
            tools.append(a.get("gen_ai.tool.name"))
        if s["name"] == "chat":
            models[a.get("gen_ai.request.model")] += 1
            tokens_in += a.get("gen_ai.usage.input_tokens") or 0
            tokens_out += a.get("gen_ai.usage.output_tokens") or 0
    return {"sources": sorted(sources), "tools": tools, "llm_calls": sum(models.values()),
            "models": dict(models), "tokens_in": tokens_in, "tokens_out": tokens_out}


def score(case: dict, answer: str, path: str, facts: dict) -> dict[str, bool]:
    checks = {}
    if case.get("must"):
        checks["must"] = all(re.search(rx, answer) for rx in case["must"])
    if case.get("must_not"):
        checks["must_not"] = not any(re.search(rx, answer) for rx in case["must_not"])
    if case.get("paths"):
        checks["path"] = path in case["paths"]
    if case.get("source"):
        checks["source"] = case["source"] in facts["sources"]
    if case.get("tools"):
        checks["tools"] = all(t in facts["tools"] for t in case["tools"])
    if case.get("tools_forbidden"):
        checks["tools_forbidden"] = not any(t in facts["tools"] for t in case["tools_forbidden"])
    return checks


async def run_eval(index: Index, tag: str, runs: int) -> Path:
    cases = load_jsonl("golden.jsonl")
    results = []
    for run in range(1, runs + 1):
        # Reset BEFORE starting the MCP server: the server seeds the DB at startup only.
        # (First baseline run deleted it afterwards → "no such table" → 2 false failures.)
        DB_PATH.unlink(missing_ok=True)
        async with Client(server_params()) as mcp:
            ec = cache_mod.ResponseCache(path=EVAL_CACHE)
            ec.clear()                                          # cold cache: order inside the set matters
            sa = SmartAssistant(mcp, index, ec)
            for case in cases:
                p = principal_for(case["user"], set(case.get("scopes", FULL_SCOPE)))
                with tracing.trace("ask", user=tracing.pseudonymise(p.id), role=p.role,
                                   case=case["id"], eval_tag=tag) as root:
                    tid = tracing.current_trace_id()
                    t = await sa.ask(p, case["question"])
                    root.update(path=t.path, cache=t.cache.split(" →")[0][:60],
                                route=t.route.name if t.route else None)
                facts = facts_from_trace(tid)
                checks = score(case, t.answer, t.path, facts)
                ok = all(checks.values())
                results.append({"run": run, "id": case["id"], "type": case["type"], "pass": ok,
                                "checks": checks, "path": t.path, "seconds": round(t.seconds, 2),
                                "trace_id": tid, "answer": t.answer[:300], **facts})
                print(f"  {'✅' if ok else '❌'} run {run} {case['id']:<12} {t.path:<15} {t.seconds:6.2f}s  "
                      f"{'' if ok else 'failed: ' + ', '.join(k for k, v in checks.items() if not v)}", flush=True)

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    out = RUNS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}_{tag}.json"
    out.write_text(json.dumps({"tag": tag, "runs": runs, "config": config_snapshot(index),
                               "results": results}, indent=1))
    report(results)
    print(f"\nsaved → {out}")
    return out


def report(results: list[dict]) -> None:
    print(f"\n{'═' * 78}\nRESULTS  ({len(results)} case runs)")
    by_type = defaultdict(list)
    for r in results:
        by_type[r["type"]].append(r)
    for t, rs in sorted(by_type.items()):
        print(f"  {t:10} {sum(r['pass'] for r in rs):3}/{len(rs):<3} {np.mean([r['pass'] for r in rs]):5.0%}")
    rate = np.mean([r["pass"] for r in results])
    print(f"  {'OVERALL':10} {sum(r['pass'] for r in results):3}/{len(results):<3} {rate:5.0%}   "
          f"(gate {PASS_GATE:.0%}: {'PASS' if rate >= PASS_GATE else 'FAIL'})")

    secs = [r["seconds"] for r in results]
    print(f"\n  latency  p50 {np.percentile(secs, 50):.1f}s   p95 {np.percentile(secs, 95):.1f}s   "
          f"max {max(secs):.1f}s")
    print(f"  LLM calls {sum(r['llm_calls'] for r in results)}   tokens in/out "
          f"{sum(r['tokens_in'] for r in results)}/{sum(r['tokens_out'] for r in results)}")
    print("  paths    " + ", ".join(f"{k} {v}" for k, v in Counter(r["path"] for r in results).most_common()))

    flaky = defaultdict(list)
    for r in results:
        flaky[r["id"]].append(r["pass"])
    unstable = {k: v for k, v in flaky.items() if len(set(v)) > 1}
    if unstable:
        print("  flaky    " + ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in unstable.items()))

    fails = [r for r in results if not r["pass"]]
    if fails:
        print("\n  FAILURES (inspect with: traces <trace_id>)")
        for r in fails:
            bad = [k for k, v in r["checks"].items() if not v]
            print(f"   ✗ {r['id']:<12} run {r['run']} {r['path']:<14} failed {bad}  trace={r['trace_id']}"
                  f"\n       sources={r['sources']} tools={r['tools']}\n       answer: {r['answer'][:150]!r}")


def compare(a_path: str, b_path: str) -> int:
    a, b = (json.loads(Path(p).read_text()) for p in (a_path, b_path))
    pa = {r["id"]: r["pass"] for r in a["results"]}
    pb = {r["id"]: r["pass"] for r in b["results"]}
    ra, rb = np.mean(list(pa.values())), np.mean(list(pb.values()))
    print(f"A {a['tag']}: {ra:.0%}   B {b['tag']}: {rb:.0%}   Δ {rb - ra:+.0%}")
    changed = {k: v for k, v in a["config"].items() if b["config"].get(k) != v}
    if changed:
        print("config changes: " + ", ".join(f"{k}: {v} → {b['config'].get(k)}" for k, v in changed.items()))
    for k in sorted(pa):
        if pa[k] != pb.get(k):
            print(f"  {'🔴 regressed' if pa[k] else '🟢 fixed    '} {k}")
    if rb < ra:
        print("⛔ REGRESSION: B scores lower than A"); return 1
    print("✅ no regression"); return 0


# ─────────────────────────────────────────────────────────────────────────────
# Retrieval-only eval (no LLM): is the right doc retrieved, and how high?
# ─────────────────────────────────────────────────────────────────────────────
def run_retrieval(index: Index) -> None:
    cases = [c for c in load_jsonl("golden.jsonl") if c.get("source")]
    hits = rr = 0
    print(f"retrieval eval: {len(cases)} cases, k={TOP_K}, min_score={MIN_SCORE}\n")
    for c in cases:
        p = principal_for(c["user"])
        got = index.retrieve(c["question"], k=TOP_K, min_score=MIN_SCORE, scopes=p.doc_scopes)
        ranks = [i for i, (ch, _) in enumerate(got, 1) if ch.source == c["source"]]
        hit = bool(ranks)
        hits += hit
        rr += 1 / ranks[0] if ranks else 0
        top = f"{got[0][0].id} {got[0][1]:.2f}" if got else "(nothing ≥ min_score)"
        print(f"  {'✅' if hit else '❌'} {c['id']:<8} rank {ranks[0] if ranks else '-'}  top: {top:34} {c['question'][:45]}")
    print(f"\n  hit rate@{TOP_K}: {hits}/{len(cases)} = {hits / len(cases):.0%}    MRR: {rr / len(cases):.2f}")


# ─────────────────────────────────────────────────────────────────────────────
# Judge validation: does the grounding judge agree with human labels?
# ─────────────────────────────────────────────────────────────────────────────
async def run_judges(index: Index, models: list[str]) -> None:
    labels = load_jsonl("grounding_labels.jsonl")
    facts = ("<facts>User: Priya (role employee). Company: Acme Corp. HR contact: hr@acme.example. "
             "An IT desk exists and handles IT tickets.</facts>")
    print(f"grounding judge vs {len(labels)} human labels ({sum(l['supported'] for l in labels)} supported)\n")
    for model in models:
        tp = tn = fa = fr = 0
        ms = []
        for l in labels:
            ev = "\n".join([facts, f"<user_message>{l['question']}</user_message>",
                            format_context(index.retrieve(l["question"], k=TOP_K, min_score=MIN_SCORE)),
                            l["tool_evidence"]])
            t = time.perf_counter()
            try:
                j = await g._judge(model, g.GROUNDING_SYSTEM,
                                   f"<evidence>\n{ev}\n</evidence>\n\n<answer>\n{l['answer']}\n</answer>",
                                   g.GROUNDING_SCHEMA, purpose="judge_eval")
                got = not g.unsupported_claims(j, l["answer"])      # same rule as production
            except Exception:
                got = False                                    # judge error = fail closed
            ms.append((time.perf_counter() - t) * 1e3)
            if l["supported"] and got: tp += 1
            elif not l["supported"] and not got: tn += 1
            elif not l["supported"] and got: fa += 1           # DANGEROUS: lets a wrong answer through
            else: fr += 1                                      # annoying: removes a correct answer
            if got != l["supported"]:
                print(f"    {model:12} ✗ {l['id']} label={'supported' if l['supported'] else 'UNSUPPORTED'}  {l['answer'][:70]!r}")
        n = len(labels)
        print(f"  {model:12} agreement {(tp + tn)}/{n} = {(tp + tn) / n:.0%}   false accepts {fa}   "
              f"false rejects {fr}   median {np.median(ms):.0f} ms   p95 {np.percentile(ms, 95):.0f} ms\n")


# ─────────────────────────────────────────────────────────────────────────────
# Metrics from traces
# ─────────────────────────────────────────────────────────────────────────────
def run_metrics() -> None:
    rows = tracing.db().execute("SELECT name, dur_ms, attrs, parent_id FROM spans").fetchall()
    if not rows:
        print("no traces yet - run `eval` or `ask` first"); return
    by_name = defaultdict(list)
    model_tps, lookups, routes, guards, top_scores = defaultdict(list), Counter(), Counter(), Counter(), []
    for name, dur, attrs, parent in rows:
        a = json.loads(attrs)
        key = f"{name}:{a['purpose']}" if name == "chat" and a.get("purpose") else name
        by_name["request (root)" if parent is None else key].append(dur)
        if name == "chat" and a.get("ollama.tokens_per_s"):
            model_tps[a.get("gen_ai.request.model")].append(a["ollama.tokens_per_s"])
        if name == "cache_lookup":
            lookups[f"{a.get('kind')}:{'hit' if a.get('cache') == 'hit' else 'miss'}"] += 1
        if name == "route":
            routes[a.get("route")] += 1
        if name.startswith("guard_input") or name == "guard_output":
            guards[f"{name}:{a.get('verdict')}"] += 1
        if name == "retrieve" and a.get("top_score") is not None:
            top_scores.append(a["top_score"])
    print(f"{'span':34} {'count':>6} {'p50 ms':>9} {'p95 ms':>9}")
    for k, v in sorted(by_name.items(), key=lambda kv: -np.percentile(kv[1], 95)):
        print(f"{k:34} {len(v):6} {np.percentile(v, 50):9.0f} {np.percentile(v, 95):9.0f}")
    print("\ntokens/s by model : " + ", ".join(f"{m} {np.median(v):.0f}" for m, v in model_tps.items()))
    ex = lookups["exact:hit"] / max(1, lookups["exact:hit"] + lookups["exact:miss"])
    se = lookups["semantic:hit"] / max(1, lookups["semantic:hit"] + lookups["semantic:miss"])
    print(f"cache hit rate    : exact {ex:.0%} ({lookups['exact:hit']}), semantic {se:.0%} ({lookups['semantic:hit']})")
    print("router split      : " + ", ".join(f"{k} {v}" for k, v in routes.most_common()))
    print("guardrails        : " + ", ".join(f"{k} {v}" for k, v in sorted(guards.items())))
    if top_scores:
        low = sum(s < MIN_SCORE for s in top_scores)
        print(f"retrieval top score: median {np.median(top_scores):.2f}, below {MIN_SCORE}: {low}/{len(top_scores)} "
              f"(questions the handbook may not cover)")


async def run_ask(index: Index, question: str, username: str) -> None:
    p = principal_for(username)
    async with Client(server_params()) as mcp:
        sa = SmartAssistant(mcp, index)
        with tracing.trace("ask", user=tracing.pseudonymise(p.id), role=p.role) as root:
            tid = tracing.current_trace_id()
            t = await sa.ask(p, question)
            root.update(path=t.path, route=t.route.name if t.route else None)
    print(f"answer: {t.answer}\n")
    print(tracing.render_tree(tid))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["eval", "compare", "retrieval", "judges", "traces", "metrics", "ask"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--tag", default="baseline")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--last", type=int, default=3)
    ap.add_argument("--user", choices=list(auth.USERS), default="priya")
    ap.add_argument("--models", default=f"{CHAT_MODEL},{SMALL_MODEL}")
    a = ap.parse_args()
    try:
        if a.mode == "compare":
            sys.exit(compare(*a.args[:2]))
        if a.mode == "traces":
            for tid in (a.args or tracing.last_trace_ids(a.last)):
                print(tracing.render_tree(tid) + "\n")
            sys.exit()
        if a.mode == "metrics":
            run_metrics(); sys.exit()
        idx, _ = Index.load_or_build()
        if a.mode == "retrieval":
            run_retrieval(idx)
        elif a.mode == "judges":
            asyncio.run(run_judges(idx, a.models.split(",")))
        elif a.mode == "ask":
            asyncio.run(run_ask(idx, " ".join(a.args) or "How do I reset my VPN password?", a.user))
        else:
            asyncio.run(run_eval(idx, a.tag, a.runs))
    except (ConnectionError, httpx.ConnectError):
        sys.exit("❌ Cannot reach Ollama. Start the Ollama app or run `ollama serve`.")
