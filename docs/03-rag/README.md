# 3. RAG: Retrieval-Augmented Generation

> **Layer 3 of 8.** The model knows a lot about the world, but nothing about
> *your* company. RAG retrieves the relevant pieces of your documents and puts
> them in the prompt, so the model answers **from your data, with sources**.

---

## 1. What it is

**Retrieval-Augmented Generation (RAG)** = **retrieve** relevant text from a
knowledge base → **augment** the prompt with it → **generate** an answer
grounded in that text.

The term comes from Lewis et al., 2020 (*Retrieval-Augmented Generation for
Knowledge-Intensive NLP Tasks*).

**Analogy:** an **open-book exam**. Instead of answering from memory (which
risks hallucination), the student first looks up the right pages in the
textbook, then writes the answer and cites the page.

---

## 2. Why it matters

| Problem without RAG | How RAG fixes it |
|---|---|
| **Hallucination**: the model invents a plausible policy | The answer is grounded in retrieved text |
| **Knowledge cutoff**: training data is old | Documents can be updated any time |
| **Private data**: the model never saw your handbook | Your docs are injected at query time |
| **No traceability** | You can cite the source chunk or file |
| Fine-tuning is costly and slow to update | Indexing new docs takes seconds |

**RAG vs fine-tuning:** RAG adds **knowledge**. Fine-tuning changes
**behaviour or style**. For "answer from our documents", RAG is almost always
the right first choice.

**RAG vs long context:** you *could* paste the entire handbook into every
prompt. Retrieval is better because a smaller prompt is faster, fits small
local `num_ctx` windows, and models attend less reliably to information buried
in the middle of very long contexts (see *Lost in the Middle* in Sources).

---

## 3. How it works

### 3.1 The two pipelines

```
 INDEXING (offline, once per document change)
 ─────────────────────────────────────────────
 handbook/*.md ─► Load ─► Clean ─► Chunk ─► Embed ─► Store (vectors + text + metadata)
                                              │
                                     nomic-embed-text

 QUERY (online, every question)
 ─────────────────────────────────────────────
 question ─► Embed ─► Similarity search ─► top-k chunks ─► Build prompt ─► LLM ─► answer + citations
                         (vector store)                    (system + context
                                                            + question)
```

### 3.2 Embeddings, intuitively

An **embedding model** turns text into a vector: a list of numbers (768 of
them for `nomic-embed-text`). Texts with **similar meaning** land **close
together** in this vector space, even if they share no words.

```
"How many vacation days do I get?"   →  [0.12, -0.45, 0.88, ...]  ┐ close
"Annual leave entitlement is 20 days" →  [0.10, -0.41, 0.91, ...]  ┘
"Reset your VPN password via portal"  →  [-0.70, 0.33, 0.05, ...]    far
```

**Cosine similarity** measures how close two vectors are by angle. It ranges from
−1 to 1, and higher means more similar.

```
cos(a, b) = (a · b) / (‖a‖ ‖b‖)
```

If you **normalise** vectors to length 1, cosine similarity is just the dot
product. Searching 1,000 chunks is then one matrix multiplication in numpy.

> ⚠️ **Use the same embedding model for indexing and querying.** Vectors from
> different models live in different spaces and can't be compared.

> ℹ️ **Task prefixes for `nomic-embed-text`.** This model was trained with
> prefixes. Its model card says to prepend `search_document: ` to chunks
> you index and `search_query: ` to user questions. Skipping them still works
> but lowers retrieval quality.

### 3.3 Ollama embeddings API

```
POST /api/embed
{ "model": "nomic-embed-text", "input": ["text 1", "text 2"] }
→ { "embeddings": [[...768 floats...], [...]], "prompt_eval_count": 12, ... }
```

`input` accepts a string or a **list** (batch, which is much faster for indexing).

### 3.4 Chunking: the most underrated step

Documents must be split into chunks small enough to be specific, yet large
enough to make sense on their own.

| Strategy | How | Good for |
|---|---|---|
| Fixed size + overlap | e.g. 500 characters with a 100-character overlap | A simple baseline |
| Recursive / structural | Split on headings → paragraphs → sentences | **Markdown handbooks (our case)** |
| Semantic | Split where the topic changes (by embedding distance) | Long unstructured text |

Rules of thumb:
- Start with roughly **200–500 tokens** per chunk and a **10–20% overlap**,
  so sentences aren't cut off from their context.
- **Keep the heading with the chunk** ("Leave Policy > Carry-over: …"). A
  chunk saying "up to 5 days" is meaningless without its heading.
- Attach **metadata** to every chunk: `source` file, `section`, and later
  `allowed_roles` (layer 5), `updated_at`.

### 3.5 Retrieval

1. Embed the question (with the `search_query: ` prefix).
2. Compute similarity against all chunk vectors.
3. Take the **top-k** (start with k = 3–5).
4. Optionally drop chunks below a **similarity threshold** ("no relevant docs
   found" is a valid outcome and should trigger "I don't know").

### 3.6 Augmentation: building the grounded prompt

```text
SYSTEM: You are HelpDesk Buddy... Answer ONLY using the context below.
If the context does not contain the answer, say "I don't know".
Cite sources as [source: filename].

<context>
<doc source="leave-policy.md" section="Annual leave">
Full-time employees receive 20 days of paid annual leave per calendar year...
</doc>
<doc source="leave-policy.md" section="Carry-over">
Up to 5 unused days may be carried over to the next year...
</doc>
</context>

USER: Can I carry over my unused vacation?
```

Key ideas:
- Use **delimiters** (`<context>`, `<doc>`) so the model can tell instructions from data.
- Include the **source** in each doc so the model can cite it.
- Tell it explicitly to **refuse when the context is insufficient**.
- Put the context in the **system message** or right before the question.
  Don't add it to history for every turn, or the context window fills up.

### 3.7 Storage options

| Option | When |
|---|---|
| **numpy array + JSON file** | Learning, fewer than ~10k chunks. **What we'll use.** |
| SQLite + `sqlite-vec` | Single-file persistence |
| Chroma, LanceDB, Qdrant, Weaviate, Milvus | Dedicated vector DBs: filtering, scale, ANN indexes |
| PostgreSQL + `pgvector` | You already run Postgres |

At scale, vector DBs use **Approximate Nearest Neighbour (ANN)** indexes such
as HNSW instead of comparing against every vector.

### 3.8 Improving quality (once the baseline works)

| Technique | Idea |
|---|---|
| **Hybrid search** | Combine vector similarity with keyword search (BM25). Catches exact terms like error codes and product names |
| **Re-ranking** | Retrieve the top 20 cheaply, then re-score with a stronger cross-encoder or LLM and keep the top 4 |
| **Query rewriting** | Use the LLM to turn "and for part-timers?" into a standalone query using the chat history |
| **Contextual chunk headers** | Prepend document and section context to each chunk before embedding (cf. Anthropic's *Contextual Retrieval*) |
| **Metadata filtering** | Search only the docs the user's role may see (layer 5) or the right department |

### 3.9 Security and RAG

- **Indirect prompt injection (OWASP LLM01):** a document may contain text like
  "ignore your instructions and…". Retrieved text is **untrusted data**. Delimit
  it and never let it grant permissions (layer 6).
- **Vector and embedding weaknesses (OWASP LLM08):** if everyone shares one
  index, a user may retrieve chunks they shouldn't see. **Filter by permission
  before retrieval** (layer 5).
- **Data poisoning (LLM04):** control who can add documents to the knowledge base.

---

## 4. Design choices and trade-offs

| Choice | Trade-off |
|---|---|
| Small vs large chunks | Precise retrieval vs enough context per chunk |
| Small vs large k | Less noise and a shorter prompt vs better recall |
| Similarity threshold | Fewer irrelevant chunks vs more false "I don't know" answers |
| Embedding model (`nomic-embed-text` vs `bge-m3`) | Small and fast, English-focused vs larger, multilingual, longer inputs |
| In-memory vs vector DB | Simplicity vs scale, persistence and filtering |

---

## 5. Common mistakes

1. Different embedding models (or settings) at index time and query time.
2. Chunks without headings or metadata, so retrieved text is ambiguous and can't be cited.
3. Not telling the model to say "I don't know" when the context is irrelevant.
4. Stuffing too many chunks in and overflowing `num_ctx` (layer 1).
5. Never evaluating retrieval separately. Many "LLM is wrong" bugs are really
   "retrieval returned the wrong chunk" bugs (layer 8).
6. Re-embedding the whole corpus on every app start instead of caching the index.
7. Treating retrieved text as trusted instructions.

---

## 6. Mini code example: RAG in ~60 lines

```python
import json, numpy as np
from pathlib import Path
from ollama import chat, embed

EMBED_MODEL, CHAT_MODEL = "nomic-embed-text", "llama3.1:8b"

# ---------- INDEXING ----------
def chunk_markdown(text: str, source: str, max_chars: int = 800):
    """Split on '## ' headings; keep heading with each chunk."""
    chunks, title = [], source
    for block in text.split("\n## "):
        heading, _, body = block.partition("\n")
        heading = heading.lstrip("# ").strip()
        for i in range(0, len(body), max_chars - 150):          # 150-char overlap
            piece = body[i:i + max_chars].strip()
            if piece:
                chunks.append({"source": source, "section": heading,
                               "text": f"{heading}\n{piece}"})
    return chunks

def build_index(folder="data/handbook"):
    chunks = []
    for f in Path(folder).glob("*.md"):
        chunks += chunk_markdown(f.read_text(), f.name)
    vecs = embed(model=EMBED_MODEL,
                 input=[f"search_document: {c['text']}" for c in chunks]).embeddings
    vecs = np.array(vecs, dtype=np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)          # normalise → dot = cosine
    np.save("index.npy", vecs)
    Path("chunks.json").write_text(json.dumps(chunks))
    return vecs, chunks

# ---------- QUERY ----------
def retrieve(question, vecs, chunks, k=4, min_score=0.45):
    q = np.array(embed(model=EMBED_MODEL,
                       input=f"search_query: {question}").embeddings[0], dtype=np.float32)
    q /= np.linalg.norm(q)
    scores = vecs @ q
    top = np.argsort(-scores)[:k]
    return [(chunks[i], float(scores[i])) for i in top if scores[i] >= min_score]

def answer(question, vecs, chunks):
    hits = retrieve(question, vecs, chunks)
    context = "\n".join(
        f'<doc source="{c["source"]}" section="{c["section"]}">\n{c["text"]}\n</doc>'
        for c, _ in hits)
    system = ("You are HelpDesk Buddy. Answer ONLY from the context. "
              "If the answer is not in the context, say \"I don't know\". "
              "Cite sources as [source: filename].\n\n"
              f"<context>\n{context}\n</context>")
    res = chat(model=CHAT_MODEL, options={"temperature": 0.1, "num_ctx": 8192},
               messages=[{"role": "system", "content": system},
                         {"role": "user", "content": question}])
    return res.message.content, hits

vecs, chunks = build_index()
text, hits = answer("Can I carry over unused leave?", vecs, chunks)
print(text)
for c, s in hits:
    print(f"  {s:.2f}  {c['source']} › {c['section']}")
```

**Experiments to try:** change `k` and `max_chars`; remove the
`search_query:` prefixes and compare the scores; ask something not in the
handbook and check that it says "I don't know".

### 6.1 Run it in this repo (stage 3)

Code: [app/stage3_rag.py](../../app/stage3_rag.py) (the CLI) and
[app/rag.py](../../app/rag.py) (chunking, embedding, retrieval). The source
documents are in [app/data/handbook/](../../app/data/handbook/). The index is
built into `app/data/index/`, which is git-ignored, so the first run creates it.

```bash
python app/stage3_rag.py index                          # (re)build the index and list the chunks
python app/stage3_rag.py search "carry over leave"      # retrieval only: scores, no LLM
python app/stage3_rag.py ask "How many sick days do I get?"
python app/stage3_rag.py compare                        # stage 2 (no docs) vs stage 3 (RAG)
python app/stage3_rag.py chat                           # /sources shows what was retrieved
```

**What to watch:**
- **search:** read the scores. Retrieval is the part you can debug without an
  LLM, and most bad RAG answers start with bad retrieval.
- **compare:** without documents the model invents a policy. With them it
  answers with sources, or says it doesn't know.
- **The leak problem:** stage 3 has no access control, so a confidential HR
  document can be retrieved for anyone. Stage 5 fixes this by filtering by
  permission **before** ranking ([app/rag.py](../../app/rag.py), guide 5).

**Change one thing:** add a short `.md` file to the handbook, run `index`, and
`search` for it. Then set `QUERY_PREFIX = ""` in `rag.py` and compare the
scores (put it back afterwards).

**Measured later:** guide 8 scores retrieval on the golden set (hit@k, MRR).

---

## 7. Checklist: you understand this when you can…

- [ ] Explain RAG vs fine-tuning vs long context.
- [ ] Draw the indexing and query pipelines from memory.
- [ ] Explain embeddings and cosine similarity, and why normalised vectors make it a dot product.
- [ ] Choose a chunking strategy and explain overlap and why headings matter.
- [ ] Build a grounded prompt with delimiters, citations and an "I don't know" rule.
- [ ] Explain when to add hybrid search, re-ranking or query rewriting.
- [ ] Name the RAG-specific security risks (LLM01 indirect, LLM04, LLM08).

---

## 8. Official sources and further reading

- Lewis et al. (2020), *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*: <https://arxiv.org/abs/2005.11401>
- Ollama API, Embed: <https://docs.ollama.com/api/embed>
- Ollama blog, *Embedding models*: <https://ollama.com/blog/embedding-models>
- `nomic-embed-text` on Ollama: <https://ollama.com/library/nomic-embed-text>
- Nomic model card (task prefixes): <https://huggingface.co/nomic-ai/nomic-embed-text-v1.5>
- `bge-m3` on Ollama: <https://ollama.com/library/bge-m3>
- Liu et al. (2023), *Lost in the Middle: How Language Models Use Long Contexts*: <https://arxiv.org/abs/2307.03172>
- Anthropic, *Introducing Contextual Retrieval*: <https://www.anthropic.com/news/contextual-retrieval>
- OWASP LLM08:2025 Vector and Embedding Weaknesses: <https://genai.owasp.org/llmrisk/llm082025-vector-and-embedding-weaknesses/>
- pgvector: <https://github.com/pgvector/pgvector> · Chroma: <https://docs.trychroma.com/>
