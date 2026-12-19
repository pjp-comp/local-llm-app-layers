"""RAG building blocks (layer 3): load → chunk → embed → store → retrieve.

Reused by later stages, so it has two features we only *use* later:
  - every chunk carries a `scope` ("general" or "hr-confidential") → stage 5 RBAC
  - `retrieve(..., scopes=...)` filters BEFORE ranking            → stage 5 RBAC

The index is cached in app/data/index/ and rebuilt automatically when any
handbook file or the embedding model changes (see `fingerprint`).
"""
import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
import numpy as np

from config import EMBED_MODEL
from llm import client
from tracing import span

HANDBOOK_DIR = Path(__file__).parent / "data" / "handbook"
INDEX_DIR = Path(__file__).parent / "data" / "index"

# nomic-embed-text was trained with task prefixes (see its model card)
DOC_PREFIX, QUERY_PREFIX = "search_document: ", "search_query: "

MAX_CHUNK_CHARS = 1200
MIN_PREAMBLE_CHARS = 200


@dataclass
class Chunk:
    id: str          # e.g. "leave-policy.md#3"
    source: str      # file path relative to the handbook dir
    title: str       # document title  (# heading)
    section: str     # section heading (## heading)
    scope: str       # "general" | "hr-confidential"
    text: str        # what gets embedded and shown to the model


# ─────────────────────────────────────────────────────────────────────────────
# Chunking
# ─────────────────────────────────────────────────────────────────────────────
def chunk_markdown(md: str, source: str, scope: str) -> list[Chunk]:
    """Structure-aware chunking: one chunk per '## ' section.

    Each chunk is prefixed with "Title > Section" so it still makes sense on
    its own (a chunk saying "up to 5 days" is useless without its heading).
    Sections longer than MAX_CHUNK_CHARS are split on paragraph boundaries,
    repeating the last paragraph as overlap.
    """
    lines = md.strip().splitlines()
    title = lines[0].lstrip("# ").strip() if lines and lines[0].startswith("# ") else source

    sections: list[tuple[str, str]] = []          # (heading, body)
    heading, body = "Overview", []
    for line in lines[1:]:
        if line.startswith("## "):
            if "".join(body).strip():
                sections.append((heading, "\n".join(body).strip()))
            heading, body = line[3:].strip(), []
        else:
            body.append(line)
    if "".join(body).strip():
        sections.append((heading, "\n".join(body).strip()))

    # A short preamble ("Applies to all employees. Last updated: ...") is metadata,
    # not content. Indexed on its own it matched vague queries like "dress code"
    # at ~0.62, crowding out real matches, so it is skipped.
    sections = [(h, t) for h, t in sections if not (h == "Overview" and len(t) < MIN_PREAMBLE_CHARS)]

    chunks: list[Chunk] = []
    for heading, text in sections:
        for piece in _split_long(text):
            chunks.append(Chunk(id=f"{source}#{len(chunks) + 1}", source=source, title=title,
                                section=heading, scope=scope, text=f"{title} > {heading}\n{piece}"))
    return chunks


def _split_long(text: str) -> list[str]:
    if len(text) <= MAX_CHUNK_CHARS:
        return [text]
    paras, pieces, current = [p for p in text.split("\n\n") if p.strip()], [], []
    for p in paras:
        if current and len("\n\n".join(current + [p])) > MAX_CHUNK_CHARS:
            pieces.append("\n\n".join(current))
            current = current[-1:]                 # overlap: carry the last paragraph
        current.append(p)
    pieces.append("\n\n".join(current))
    return pieces


def load_chunks(folder: Path = HANDBOOK_DIR) -> list[Chunk]:
    chunks = []
    for path in sorted(folder.rglob("*.md")):
        rel = path.relative_to(folder)
        scope = rel.parts[0] if len(rel.parts) > 1 else "general"   # sub-folder name = scope
        chunks += chunk_markdown(path.read_text(), str(rel), scope)
    return chunks


# ─────────────────────────────────────────────────────────────────────────────
# Embedding + index
# ─────────────────────────────────────────────────────────────────────────────
def embed(texts: list[str]) -> np.ndarray:
    """Batch-embed and L2-normalise (so dot product == cosine similarity)."""
    with span("embeddings", **{"gen_ai.operation.name": "embeddings", "gen_ai.request.model": EMBED_MODEL,
                               "texts": len(texts)}):
        try:
            res = client.embed(model=EMBED_MODEL, input=texts)
        except httpx.ConnectError:
            raise ConnectionError("cannot reach Ollama") from None
    vecs = np.array(res.embeddings, dtype=np.float32)
    return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)


def fingerprint(folder: Path = HANDBOOK_DIR) -> str:
    """Changes whenever a doc, the chunker settings, or the embed model changes."""
    h = hashlib.sha256(f"{EMBED_MODEL}|{MAX_CHUNK_CHARS}|{MIN_PREAMBLE_CHARS}|{DOC_PREFIX}".encode())
    for p in sorted(folder.rglob("*.md")):
        h.update(str(p.relative_to(folder)).encode() + p.read_bytes())
    return h.hexdigest()[:16]


class Index:
    def __init__(self, chunks: list[Chunk], vectors: np.ndarray, version: str):
        self.chunks, self.vectors, self.version = chunks, vectors, version

    # ---- build / load ----
    @classmethod
    def build(cls, folder: Path = HANDBOOK_DIR) -> "Index":
        chunks = load_chunks(folder)
        vectors = embed([DOC_PREFIX + c.text for c in chunks])
        idx = cls(chunks, vectors, fingerprint(folder))
        INDEX_DIR.mkdir(parents=True, exist_ok=True)
        np.save(INDEX_DIR / "vectors.npy", vectors)
        (INDEX_DIR / "chunks.json").write_text(json.dumps(
            {"version": idx.version, "embed_model": EMBED_MODEL,
             "chunks": [asdict(c) for c in chunks]}, indent=1))
        return idx

    @classmethod
    def load_or_build(cls, folder: Path = HANDBOOK_DIR) -> tuple["Index", bool]:
        """Returns (index, rebuilt?)."""
        meta_path = INDEX_DIR / "chunks.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
            if meta["version"] == fingerprint(folder):
                chunks = [Chunk(**c) for c in meta["chunks"]]
                return cls(chunks, np.load(INDEX_DIR / "vectors.npy"), meta["version"]), False
        return cls.build(folder), True

    # ---- query ----
    def retrieve(self, query: str, k: int = 4, min_score: float = 0.0,
                 scopes: set[str] | None = None, use_prefix: bool = True,
                 qvec: np.ndarray | None = None) -> list[tuple[Chunk, float]]:
        """Top-k chunks by cosine similarity.

        `scopes` filters BEFORE ranking, so forbidden chunks can never be
        returned (or even influence the ranking). Used for RBAC in stage 5.
        `qvec`: an already-computed query vector (stage 7 reuses one embedding
        for router, semantic cache and retrieval).
        """
        with span("retrieve", k=k, min_score=min_score, index_version=self.version,
                  scopes=sorted(scopes) if scopes else None) as a:
            allowed = np.array([scopes is None or c.scope in scopes for c in self.chunks])
            if not allowed.any():
                a["chunks"] = []
                return []
            q = qvec if qvec is not None else embed([(QUERY_PREFIX if use_prefix else "") + query])[0]
            scores = self.vectors @ q                  # cosine similarity for every chunk
            scores[~allowed] = -np.inf
            order = np.argsort(-scores)[:k]
            hits = [(self.chunks[i], float(scores[i])) for i in order
                    if np.isfinite(scores[i]) and scores[i] >= min_score]
            # top_score even when below min_score: low scores reveal gaps in the docs (§3.5)
            a["top_score"] = round(float(scores[order[0]]), 3) if np.isfinite(scores[order[0]]) else None
            a["chunks"] = [f"{c.id}:{s:.2f}" for c, s in hits]
            return hits


def format_context(hits: list[tuple[Chunk, float]]) -> str:
    """Delimit each chunk and label its source so the model can cite it."""
    if not hits:
        return "(no relevant handbook sections found)"
    return "\n".join(f'<doc source="{c.source}" section="{c.section}">\n{c.text}\n</doc>'
                     for c, _ in hits)
