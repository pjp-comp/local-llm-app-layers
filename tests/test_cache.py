"""Layer 7 cache: keys, namespaces, TTL, LRU and the semantic gates - no LLM needed
(the verifier is pointed at a dead port to prove it fails SAFE, i.e. as a miss)."""
import asyncio

import numpy as np
import pytest
from ollama import AsyncClient

import cache as c


def vec(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


@pytest.fixture
def rc(tmp_path):
    r = c.ResponseCache(path=tmp_path / "cache.db")
    r.llm = AsyncClient(host="http://127.0.0.1:9")        # verifier unreachable on purpose
    return r


NS = c.namespace(prompt_version="faq/v1", index_version="i1", model="m", options={}, doc_scopes={"general"})


def test_normalise():
    assert c.normalise("  How do I reset my VPN password?? ") == "how do i reset my vpn password"


def test_namespace_changes_with_permissions_and_versions():
    base = dict(prompt_version="faq/v1", index_version="i1", model="m", options={})
    assert c.namespace(**base, doc_scopes={"general"}) != c.namespace(**base, doc_scopes={"general", "hr-confidential"})
    assert c.namespace(**base, doc_scopes={"general"}) != c.namespace(**{**base, "index_version": "i2"}, doc_scopes={"general"})
    # order of scopes must not matter
    assert c.namespace(**base, doc_scopes={"a", "b"}) == c.namespace(**base, doc_scopes={"b", "a"})


def test_exact_hit_only_in_same_namespace(rc):
    rc.put(NS, "How do I reset my VPN password?", "Use the portal.", vec(1, 0), "it#2")
    assert rc.get_exact(NS, "how do i reset my vpn password").answer == "Use the portal."
    assert rc.get_exact("other-namespace", "How do I reset my VPN password?") is None


def test_ttl_expiry(tmp_path):
    r = c.ResponseCache(path=tmp_path / "x.db", ttl_s=-1)
    r.put(NS, "q", "a", vec(1, 0), None)
    assert r.get_exact(NS, "q") is None


def test_lru_eviction(tmp_path):
    r = c.ResponseCache(path=tmp_path / "x.db", max_entries=2)
    for q in ["q1", "q2", "q3"]:
        r.put(NS, q, "a", vec(1, 0), None)
    assert len(r.stats()) == 2


def test_semantic_gate_and_top_chunk_and_fail_safe_verifier(rc):
    rc.put(NS, "hotel limit?", "180 USD", vec(1, 0, 0), "exp#2")
    low = asyncio.run(rc.get_semantic(NS, "meals?", vec(0, 1, 0), "exp#2"))
    assert low.hit is None and low.rejected_by == "gate"
    other = asyncio.run(rc.get_semantic(NS, "hotel cap?", vec(1, 0.1, 0), "exp#3"))
    assert other.hit is None and other.rejected_by == "top_chunk"
    dead = asyncio.run(rc.get_semantic(NS, "hotel cap?", vec(1, 0.1, 0), "exp#2"))
    assert dead.hit is None and dead.rejected_by == "verifier"      # error → MISS, never a hit
