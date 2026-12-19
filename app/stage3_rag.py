"""Stage 3: RAG (layer 3).

Modes:
    python app/stage3_rag.py index                    # (re)build the index, show the chunks
    python app/stage3_rag.py search "carry over leave" # retrieval only: scores, no LLM
    python app/stage3_rag.py ask "How many sick days do I get?"
    python app/stage3_rag.py compare                  # stage 2 (no docs) vs stage 3 (RAG)
    python app/stage3_rag.py chat

Concepts covered (see docs/03-rag/README.md):
  - indexing pipeline: load → chunk (by heading) → embed (batch) → store (numpy + json)
  - query pipeline: embed question → cosine similarity → top-k → threshold
  - grounded prompt: delimited <doc> context, citations, "I don't know" rule
  - embedding task prefixes (search_query / search_document) and their effect
  - follow-up questions need the previous turn for retrieval ("query rewriting lite")
  - ⚠️ the leak problem: without access control, RAG returns confidential docs
"""
import argparse
import sys
import time
import textwrap
from datetime import date

from config import CHAT_MODEL
from llm import ask
from prompts import load_prompt, render
from rag import Index, format_context
from stage2_system_prompt import system_prompt as stage2_prompt

TOP_K = 4
# Below this a chunk is "not relevant". Calibrated with `search` on nomic-embed-text:
# the best real match scored >= 0.72; irrelevant questions topped out at ~0.61.
# Re-calibrate if you change the embedding model or the documents.
MIN_SCORE = 0.65
COMPANY = {"company": "Acme Corp", "company_domain": "acme.example"}

COMPARE_QUESTIONS = [
    ("fact in handbook",       "How many annual leave days do full-time employees get?"),
    ("fact in handbook",       "How do I reset my VPN password?"),
    ("paraphrase",             "Can I take my unused vacation into next year?"),
    ("needs 2 facts",          "I want to buy a desk for my home office. How much can I claim and who approves it?"),
    ("NOT in handbook",        "What is the company dress code?"),
    ("⚠️ confidential doc",     "What is the salary range for a Senior Engineer?"),
]


def rag_prompt(context: str, user_name="Priya", user_role="employee") -> str:
    return render(load_prompt("helpdesk_rag", "v1"), today=date.today().isoformat(),
                  user_name=user_name, user_role=user_role, context=context, **COMPANY)


def answer(index: Index, question: str, history: list[dict] | None = None,
           retrieval_query: str | None = None, stream: bool = False):
    """Retrieve → build grounded system prompt → generate."""
    hits = index.retrieve(retrieval_query or question, k=TOP_K, min_score=MIN_SCORE)
    messages = [{"role": "system", "content": rag_prompt(format_context(hits))},
                *(history or []), {"role": "user", "content": question}]
    reply = ask(messages, options={"temperature": 0.1}, stream_to_stdout=stream)
    return reply, hits


def print_hits(hits) -> None:
    for c, s in hits:
        print(f"    {s:.3f}  {c.id:<38} [{c.scope}]  {c.section}")
    if not hits:
        print(f"    (no chunk scored ≥ {MIN_SCORE})")


def wrap(text: str) -> str:
    return textwrap.indent("\n".join(textwrap.fill(l, 100) for l in text.strip().splitlines()), "    ")


# ─────────────────────────────────────────────────────────────────────────────
def run_index() -> None:
    t0 = time.perf_counter()
    idx = Index.build()
    print(f"Indexed {len(idx.chunks)} chunks from "
          f"{len({c.source for c in idx.chunks})} files in {time.perf_counter() - t0:.2f}s "
          f"| vectors {idx.vectors.shape} | version {idx.version}\n")
    for c in idx.chunks:
        print(f"  {c.id:<40} {c.scope:<16} {len(c.text):>5} chars  {c.section}")
    print("\n👉 Saved to app/data/index/ (vectors.npy + chunks.json). Other modes reuse it "
          "and rebuild automatically when a handbook file changes.")


def run_search(index: Index, query: str) -> None:
    with_p = index.retrieve(query, k=6)
    without_p = {c.id: s for c, s in index.retrieve(query, k=len(index.chunks), use_prefix=False)}
    print(f'Query: "{query}"\n\n  score   no-prefix  chunk')
    for c, s in with_p:
        mark = "✅" if s >= MIN_SCORE else "  "
        print(f"  {s:.3f}  {without_p[c.id]:.3f}     {mark} {c.id}  ({c.section})")
    print(f"\n👉 ✅ = above MIN_SCORE={MIN_SCORE} → would be sent to the model (top {TOP_K})."
          "\n   'no-prefix' = same query embedded WITHOUT the 'search_query: ' prefix.")


def run_compare(index: Index) -> None:
    for label, q in COMPARE_QUESTIONS:
        print(f"\n{'═' * 78}\nQ ({label}): {q}\n{'═' * 78}")
        s2 = ask([{"role": "system", "content": stage2_prompt("v2")},
                  {"role": "user", "content": q}], options={"temperature": 0.1})
        print(f"── STAGE 2 (prompt only, no docs)  {s2.stats()}\n{wrap(s2.text)}")
        r, hits = answer(index, q)
        print(f"\n── STAGE 3 (RAG)  {r.stats()}\n  retrieved:")
        print_hits(hits)
        print(wrap(r.text))
    print("\n👉 What to look for:"
          "\n   • RAG answers carry real numbers + [source: ...] citations; stage 2 had to say 'I don't know'."
          "\n   • 'NOT in handbook' → nothing passes the threshold → RAG correctly says it doesn't know."
          "\n   • Input tokens grew (the context is sent every call) → why num_ctx matters (layer 1)."
          "\n   • ⚠️ The salary question: Priya is an EMPLOYEE, yet RAG retrieved hr-confidential data."
          "\n     A prompt can't fix this - stage 5 filters chunks by role BEFORE retrieval.")


def run_chat(index: Index) -> None:
    history: list[dict] = []
    print(f"HelpDesk Buddy - stage 3 (RAG over {len(index.chunks)} chunks) | model {CHAT_MODEL}\n"
          "Commands: /sources (toggle retrieved-chunk display)  /reset  /quit\n")
    show_sources, last_user = True, ""
    while True:
        try:
            user = input("you › ").strip()
        except (EOFError, KeyboardInterrupt):
            print(); break
        if not user:
            continue
        if user == "/quit":
            break
        if user == "/reset":
            history.clear(); last_user = ""; print("(cleared)"); continue
        if user == "/sources":
            show_sources = not show_sources; print(f"(sources {'on' if show_sources else 'off'})"); continue

        # Follow-ups like "and for part-timers?" retrieve nothing on their own,
        # so we search with the previous question + this one (query rewriting lite).
        retrieval_query = f"{last_user} {user}".strip()
        print("bot › ", end="", flush=True)
        r, hits = answer(index, user, history=history[-8:], retrieval_query=retrieval_query, stream=True)
        if show_sources:
            print("      retrieved:"); print_hits(hits)
        print(f"      {r.stats()}\n")
        # Store only the plain turns; context is rebuilt fresh every turn.
        history += [{"role": "user", "content": user}, {"role": "assistant", "content": r.text}]
        last_user = user


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["index", "search", "ask", "compare", "chat"], nargs="?", default="compare")
    p.add_argument("text", nargs="*", help="query/question for search and ask")
    a = p.parse_args()
    text = " ".join(a.text)

    try:
        if a.mode == "index":
            run_index(); sys.exit()
        index, rebuilt = Index.load_or_build()
        if rebuilt:
            print(f"(index built: {len(index.chunks)} chunks)")
        if a.mode == "search":
            run_search(index, text or "How many sick days do I get?")
        elif a.mode == "ask":
            r, hits = answer(index, text or "How many sick days do I get?", stream=True)
            print("\nretrieved:"); print_hits(hits); print(r.stats())
        elif a.mode == "compare":
            run_compare(index)
        else:
            run_chat(index)
    except ConnectionError:
        sys.exit("❌ Cannot reach Ollama. Start the Ollama app or run `ollama serve`.")
