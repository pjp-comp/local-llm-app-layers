"""Layers 2-3 without a model: prompt rendering and chunking."""
import pytest

from prompts import list_versions, load_prompt, render
from rag import chunk_markdown

MD = """# Leave Policy
Applies to all employees.

## Annual leave
Full-time employees receive 20 days.

## Sick leave
10 days per year.
"""


def test_render_requires_every_variable():
    with pytest.raises(KeyError):
        render("Hi {{name}} from {{company}}", name="Priya")
    assert render("Hi {{name}}", name="Priya") == "Hi Priya"


def test_prompt_versions_exist():
    assert {"v1", "v2"} <= set(list_versions("helpdesk_agent"))
    assert "{{context}}" in load_prompt("helpdesk_faq", "v1")


def test_faq_prompt_is_cache_friendly():
    """Layer 7: the shared FAQ prompt must not personalise, and context must come last."""
    t = load_prompt("helpdesk_faq", "v1")
    assert "{{user_name}}" not in t and "{{today}}" not in t
    assert t.rstrip().endswith("</context>")


def test_chunks_keep_heading_and_skip_short_preamble():
    chunks = chunk_markdown(MD, "leave-policy.md", "general")
    assert [c.section for c in chunks] == ["Annual leave", "Sick leave"]
    assert chunks[0].text.startswith("Leave Policy > Annual leave")
    assert chunks[0].id == "leave-policy.md#1"
