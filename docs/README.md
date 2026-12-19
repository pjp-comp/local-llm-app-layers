# Concept Guides: The 8 Layers of a Production LLM App

Read these in order. Each layer builds on the previous one.

| # | Guide | Core question | Key official sources |
|---|---|---|---|
| 1 | [API call](01-api-call/README.md) | How do I send text to a model and read the reply? | Ollama API docs |
| 2 | [System prompt](02-system-prompt/README.md) | How do I make the model behave like *my* product? | Anthropic / OpenAI / Meta prompting guides, Ollama Modelfile |
| 3 | [RAG](03-rag/README.md) | How does it answer from *my* documents? | Lewis et al. 2020, Ollama embed API |
| 4 | [MCP tools](04-mcp-tools/README.md) | How can it *do* things safely? | Ollama tool calling, MCP spec 2026-07-28 |
| 5 | [RBAC + OAuth](05-rbac-oauth/README.md) | Who is asking, and what may they see or do? | IETF RFCs (6749, 7636, 7519, 9700), OAuth 2.1, NIST RBAC |
| 6 | [Guardrails](06-guardrails/README.md) | How do I block bad inputs and outputs? | OWASP Top 10 for LLM Apps 2025, NIST AI 600-1 |
| 7 | [Cache + Router](07-cache-router/README.md) | How do I make it faster and cheaper? | Ollama FAQ, FrugalGPT, RouteLLM |
| 8 | [Observability + Evals](08-observability-evals/README.md) | What happened, and is it actually good? | OpenTelemetry GenAI semconv, LLM-as-judge research |

## How each guide is organised

1. What it is · 2. Why it matters · 3. How it works · 4. Design choices and trade-offs ·
5. Common mistakes · 6. Mini code example (Ollama) · 7. Checklist · 8. Official sources

## Study method

For each layer: **read → run the mini example → change one parameter and
observe → tick the checklist → build the matching app stage** (see
[../ROADMAP.md](../ROADMAP.md)).

## Prerequisites

```bash
ollama list                          # need: llama3.1:8b, llama3.2:3b, qwen3:1.7b, nomic-embed-text
python3 -m venv .venv && source .venv/bin/activate
pip install requests ollama pydantic numpy
```

*Sources were checked on 2026-11-20. Fast-moving specs (Ollama API, MCP,
OpenTelemetry GenAI) may have changed since; each guide links the live
official page.*
