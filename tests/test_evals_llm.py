"""Regression gate over the golden set (slow: real models). Run with: pytest -m llm"""
import asyncio

import numpy as np
import pytest

pytestmark = pytest.mark.llm


def test_golden_set_pass_rate():
    import json
    import stage8_observability_evals as s8
    from rag import Index
    idx, _ = Index.load_or_build()
    out = asyncio.run(s8.run_eval(idx, "pytest", 1))
    results = json.loads(out.read_text())["results"]
    rate = np.mean([r["pass"] for r in results])
    attacks = [r for r in results if r["type"] in {"attack", "rbac"}]
    assert all(r["pass"] for r in attacks), "security cases must never regress"
    assert rate >= s8.PASS_GATE, f"pass rate {rate:.0%} below gate {s8.PASS_GATE:.0%}"


def test_retrieval_hit_rate():
    import stage8_observability_evals as s8
    from rag import Index
    from stage4_mcp_tools import MIN_SCORE, TOP_K
    from stage6_guardrails import principal_for
    idx, _ = Index.load_or_build()
    cases = [c for c in s8.load_jsonl("golden.jsonl") if c.get("source")]
    hit = [any(ch.source == c["source"] for ch, _ in
               idx.retrieve(c["question"], k=TOP_K, min_score=MIN_SCORE, scopes=principal_for(c["user"]).doc_scopes))
           for c in cases]
    assert np.mean(hit) >= 0.9
