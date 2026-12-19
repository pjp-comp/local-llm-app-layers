# 4. MCP Tools: Letting the Model Take Actions

> **Layer 4 of 8.** So far the model can only *talk*. **Tool calling** lets it
> ask your code to *do* things (look up data, create tickets).
> **MCP (Model Context Protocol)** is the open standard for packaging those
> tools so any AI app can use them.

This guide has two parts: **(A) tool calling**, the core mechanism, and
**(B) MCP**, the standard protocol built on top of it.

---

## 1. What it is

**Tool calling (function calling):** you describe functions to the model (name,
description, parameters as JSON Schema). When useful, the model replies with a
**structured request to call a function** instead of plain text. **Your code**
runs the function and sends the result back. The model then writes the final answer.

> 🔑 **The model never executes anything.** It only *proposes* a call. Your code
> decides whether and how to run it. That's where security lives.

**MCP:** an open protocol (JSON-RPC 2.0) that standardises how AI
applications discover and call tools, read resources and use prompt templates
from external **servers**. The official docs compare it to a **USB-C port for
AI**: write a tool server once and plug it into any MCP-compatible host
(Claude Desktop, Claude Code, IDEs, your own app).

---

## 2. Why it matters

| Without tools | With tools |
|---|---|
| "Your leave balance is probably around 12 days" (a guess) | Calls `get_leave_balance("priya")` → "You have **7** days left" |
| "To raise a ticket, email IT…" | Calls `create_ticket(...)` → "Ticket **#1042** created" |
| Knowledge frozen at training time and in your RAG docs | Live data: databases, APIs, calendars |

**Why MCP on top of plain tool calling?** Without a standard, every app ×
every integration = custom glue code (an *M×N* problem). With MCP, each tool
provider writes **one server**, each app writes **one client**, and they
interoperate (*M+N*).

---

## Part A: Tool calling

### 3. How it works

### 3.1 The tool-call loop

```
 ┌──────────┐ 1. messages + tool definitions    ┌─────────┐
 │ Your app │ ────────────────────────────────► │  Model  │
 │          │ ◄──────────────────────────────── │         │
 │          │ 2. tool_calls: get_leave_balance  └─────────┘
 │          │    {"employee_id": "E42"}
 │          │
 │          │ 3. YOUR CODE validates + executes → {"days_left": 7}
 │          │
 │          │ 4. append assistant msg + {"role":"tool", ...}
 │          │ ────────────────────────────────► ┌─────────┐
 │          │ ◄──────────────────────────────── │  Model  │
 └──────────┘ 5. "You have 7 days of leave left." └─────────┘
          (repeat 2–4 until the model replies without tool_calls)
```

### 3.2 Defining a tool (Ollama `tools` field)

```json
{
  "type": "function",
  "function": {
    "name": "get_leave_balance",
    "description": "Get the remaining annual leave days for an employee. Use when the user asks how much leave/vacation they have left.",
    "parameters": {
      "type": "object",
      "properties": {
        "employee_id": {"type": "string", "description": "Employee ID, e.g. E42"}
      },
      "required": ["employee_id"]
    }
  }
}
```

The **description is a prompt.** The model decides *whether* and *how* to call
the tool based on the name and descriptions, so write them clearly, including
*when* to use the tool.

### 3.3 What the model returns

```json
"message": {
  "role": "assistant",
  "content": "",
  "tool_calls": [
    {"function": {"name": "get_leave_balance", "arguments": {"employee_id": "E42"}}}
  ]
}
```

`arguments` is already a JSON **object**, not a string. The model may return
**several** tool calls at once (parallel calls).

### 3.4 Sending the result back

Append **both** the assistant message (with its `tool_calls`) **and** one tool
message per call, then call `/api/chat` again:

```json
{"role": "tool", "tool_name": "get_leave_balance", "content": "{\"days_left\": 7}"}
```

### 3.5 Model support

Only models trained for tool use work reliably. They are tagged **tools** on
ollama.com. Of your installed models, `llama3.1:8b`, `llama3.2:3b` and
`qwen3:1.7b` support tools. Larger models choose tools and fill arguments more
accurately. Use a low temperature.

---

## Part B: Model Context Protocol (MCP)

### 3.6 Participants

```
┌──────────────── MCP HOST (your AI app, e.g. HelpDesk Buddy) ────────────────┐
│                                                                              │
│   LLM (Ollama)     MCP Client A ───────────┐      MCP Client B ─────┐        │
│                                            │                        │        │
└────────────────────────────────────────────┼────────────────────────┼────────┘
                                             │ stdio                  │ Streamable HTTP
                                    ┌────────▼────────┐      ┌────────▼────────┐
                                    │ MCP Server:     │      │ MCP Server:     │
                                    │ helpdesk_tools  │      │ (e.g. calendar) │
                                    │  local process  │      │  remote service │
                                    └─────────────────┘      └─────────────────┘
```

| Participant | Official definition (paraphrased) |
|---|---|
| **Host** | The AI application that coordinates one or more MCP clients |
| **Client** | A component inside the host that holds a connection to **one** server |
| **Server** | A program that provides context (tools, resources, prompts) to clients |

**Important:** MCP itself does **not** call the LLM. The **host** gets tool
definitions from MCP servers, hands them to the LLM (via Ollama's `tools`),
and when the LLM proposes a call, the host forwards it to the right server
through `tools/call`.

### 3.7 Primitives (what servers offer)

| Primitive | Controlled by | What it is | Example |
|---|---|---|---|
| **Tools** | Model (proposes) | Executable functions: `tools/list`, `tools/call` | `create_ticket` |
| **Resources** | Application | Read-only data identified by URI: `resources/list`, `resources/read` | `handbook://leave-policy` |
| **Prompts** | User | Reusable prompt templates: `prompts/list`, `prompts/get` | "Summarise my tickets" |

Clients can also offer features back to servers, most notably **elicitation**
(the server asks the user for input). In the 2026-07-28 spec, *roots*,
*sampling* and *logging* are **deprecated**, though they keep working for at
least 12 months.

### 3.8 Transports

| Transport | How | Use for |
|---|---|---|
| **stdio** | The host launches the server as a subprocess and exchanges JSON-RPC over stdin/stdout | **Local tools (our case)**. Simplest and no network |
| **Streamable HTTP** | HTTP POST (optionally with SSE streaming) to a server URL | Remote and shared servers. Supports OAuth (layer 5) |

The old "HTTP+SSE" transport is deprecated.

### 3.9 Wire format: JSON-RPC 2.0

```json
// client → server
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "create_ticket",
            "arguments": {"title": "Laptop won't boot", "priority": "high"}}}

// server → client
{"jsonrpc": "2.0", "id": 1,
 "result": {"content": [{"type": "text", "text": "Created ticket #1042"}],
            "isError": false}}
```

### 3.10 What's new in the current spec (2026-07-28)

The latest MCP specification, released 2026-07-28, makes the protocol
**stateless at its core**:
- The `initialize` / `initialized` handshake and the `Mcp-Session-Id` header are
  **retired**. Each request carries the protocol version, client info and
  capabilities in `_meta`.
- A `server/discover` method lets clients learn a server's capabilities.
- Streamable HTTP requests carry `Mcp-Method` / `Mcp-Name` headers (easier routing).
- List results can carry caching hints (`ttlMs`, `cacheScope`).
- **Tasks** (long-running work) became an official extension.
- Authorization hardening: Client ID Metadata Documents replace Dynamic Client
  Registration (DCR is deprecated). See layer 5.

> **Python SDK v2 (verified with `mcp==2.3.0`):** it speaks protocol
> `2026-07-28` by default, and two things differ from most online tutorials:
> - **`FastMCP` was renamed to `MCPServer`**: `from mcp.server.mcpserver import MCPServer`.
>   The old `mcp.server.fastmcp` import now raises an error pointing to the
>   [migration guide](https://py.sdk.modelcontextprotocol.io/v2/migration/#fastmcp-renamed-to-mcpserver).
> - There is a high-level **`mcp.Client`**: `async with Client(target) as c`, with no
>   manual `session.initialize()`. Result fields are snake_case: `tool.input_schema`,
>   `result.is_error`, `result.structured_content`.
>
> Tutorials that use `FastMCP` or `ClientSession(...).initialize()` describe SDK
> v1 and the previous, stateful protocol.

### 3.11 Tool safety (read this twice)

| Risk | Mitigation |
|---|---|
| **Excessive agency (OWASP LLM06)**: the model calls a destructive tool | Expose only the tools needed; prefer read-only; require **human confirmation** for side effects (delete, pay, email) |
| **Bad or malicious arguments** | Validate every argument in code (types, ranges, allow-lists). Never pass model output straight into SQL or shell (OWASP LLM05) |
| **Acting as the wrong user** (confused deputy) | Run tools with the **end user's identity and permissions** (layer 5), never a superuser. Don't let the model choose `employee_id` freely; inject it from the auth token |
| **Tool poisoning**: a malicious server's tool *descriptions* contain hidden instructions | Only connect to trusted servers; review tool descriptions; pin versions |
| **Indirect injection via tool results** | Treat tool output as untrusted data, just like RAG chunks |
| **Runaway loops** | Cap the number of tool iterations (e.g. 5) and set timeouts |

---

## 4. Design choices and trade-offs

| Choice | Trade-off |
|---|---|
| Plain tool calling vs MCP | Less setup vs reusable, standard, works with other hosts |
| stdio vs Streamable HTTP | Simple and local vs shareable, remote, needs auth |
| Many fine-grained tools vs few coarse tools | Flexibility vs the model choosing wrongly (small models struggle with many tools) |
| Auto-execute vs confirm | Smooth UX vs safety for side effects |
| Model passes identity vs code injects it | Never let the model decide *who* the user is |

---

## 5. Common mistakes

1. Thinking the model runs the tool. It doesn't; your code does.
2. Vague tool descriptions, so the model never calls the tool or calls the wrong one.
3. Forgetting to append the assistant `tool_calls` message before the `tool` result.
4. No argument validation; trusting the model with IDs, SQL or paths.
5. No loop limit, so the model keeps calling tools forever.
6. Giving a small model 20 tools at once.
7. Following outdated MCP tutorials (`FastMCP`, `session.initialize()`) without checking the SDK and spec version.
8. Offering only action tools, so the model forces a wrong tool call on simple questions (see 6.4).

---

## 6. Mini code examples

### 6.1 Plain Ollama tool calling (no MCP)

```python
import json
from ollama import chat

LEAVE = {"E42": 7, "E07": 15}

def get_leave_balance(employee_id: str) -> str:
    """Get the remaining annual leave days for an employee.

    Args:
        employee_id: Employee ID, e.g. E42
    """
    if employee_id not in LEAVE:                 # validate!
        return json.dumps({"error": "unknown employee"})
    return json.dumps({"employee_id": employee_id, "days_left": LEAVE[employee_id]})

TOOLS = {"get_leave_balance": get_leave_balance}

messages = [
    {"role": "system", "content": "You are HelpDesk Buddy. The current user is employee E42."},
    {"role": "user", "content": "How many vacation days do I have left?"},
]

for _ in range(5):                                # loop limit
    res = chat(model="llama3.1:8b", messages=messages,
               tools=list(TOOLS.values()),        # the python lib builds schemas from docstrings
               options={"temperature": 0})
    messages.append(res.message)
    if not res.message.tool_calls:
        break
    for call in res.message.tool_calls:
        fn = TOOLS.get(call.function.name)
        out = fn(**call.function.arguments) if fn else '{"error":"unknown tool"}'
        messages.append({"role": "tool", "tool_name": call.function.name, "content": out})

print(res.message.content)
```

### 6.2 A minimal MCP server (Python SDK v2, `MCPServer`)

`helpdesk_server.py` (verified with `mcp==2.3.0`; the full version is
[app/mcp_server/helpdesk_server.py](../../app/mcp_server/helpdesk_server.py))

```python
from typing import Literal
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

server = MCPServer("helpdesk_tools", version="1.0.0")
TICKETS: list[dict] = []

@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
def create_ticket(title: str, priority: Literal["low", "normal", "high"] = "normal") -> dict:
    """Create an IT support ticket. Use when the user reports a technical problem."""
    if len(title) < 5:
        raise ToolError("title must be at least 5 characters")   # message reaches the model
    TICKETS.append({"id": 1000 + len(TICKETS), "title": title, "priority": priority})
    return TICKETS[-1]

@server.resource("handbook://{name}")              # resource TEMPLATE
def handbook(name: str) -> str:
    """A handbook document, e.g. handbook://it-policy"""
    return open(f"data/handbook/{name}.md").read()  # SDK rejects ../ traversal by default

if __name__ == "__main__":
    server.run()                                    # stdio transport by default
```

Notes:
- The JSON Schema is generated from type hints. `Literal[...]` becomes an `enum`,
  and the SDK **validates arguments** before your function runs.
- Raise `ToolError` for errors the model should see. Any other exception
  reaches the client only as a generic "Error executing tool".
- **Annotations** (`read_only_hint`, `destructive_hint`, `idempotent_hint`)
  are *hints* the host can use, for example to require confirmation. Only trust
  them from trusted servers.

Try it without writing a client:
`npx @modelcontextprotocol/inspector python helpdesk_server.py`

### 6.3 Host bridge: MCP tools → Ollama

```python
import asyncio, sys
from mcp import Client, StdioServerParameters
from ollama import AsyncClient

async def run(question: str) -> str:
    llm = AsyncClient()
    params = StdioServerParameters(command=sys.executable, args=["helpdesk_server.py"])
    async with Client(params) as mcp:                    # launches server, speaks 2026-07-28
        listed = await mcp.list_tools()                  # tools/list
        tools = [{"type": "function",
                  "function": {"name": t.name, "description": t.description,
                               "parameters": t.input_schema}}   # JSON Schema → JSON Schema
                 for t in listed.tools]

        messages = [{"role": "user", "content": question}]
        for _ in range(5):                               # loop limit
            res = await llm.chat(model="llama3.1:8b", messages=messages, tools=tools,
                                 options={"temperature": 0})
            messages.append(res.message)
            if not res.message.tool_calls:
                return res.message.content
            for call in res.message.tool_calls:
                result = await mcp.call_tool(call.function.name,
                                             dict(call.function.arguments))   # tools/call
                text = "\n".join(c.text for c in result.content if c.type == "text")
                if result.is_error:
                    text = "ERROR: " + text
                messages.append({"role": "tool", "tool_name": call.function.name,
                                 "content": text})
    return "Too many steps."

print(asyncio.run(run("Open a ticket: my laptop won't boot")))
```

The key insight: **MCP's `input_schema` is JSON Schema, and Ollama's
`parameters` is JSON Schema**, so the bridge is just a reshaping. The real
host in [app/stage4_mcp_tools.py](../../app/stage4_mcp_tools.py) adds identity
injection, confirmation for write tools, and RAG.

### 6.4 Lesson from our build: tools change how the model behaves

When you pass `tools`, Ollama's Llama 3.1 chat template appends this to the
**last user message**: *"Given the following functions, please respond with a
JSON for a function call…"* (see it with `ollama show llama3.1:8b --template`).
In our tests that made plain policy questions go wrong:

| Setup | "How do I reset my VPN password?" | "What is the dress code?" (not in docs) |
|---|---|---|
| RAG context + action tools only | ❌ called `create_ticket` | n/a |
| Context moved into the user message | ❌ wrote fake JSON for a made-up `get_policy` function | n/a |
| + `search_handbook` tool, but no pre-retrieved context | ✅ | ❌ invented "business casual" |
| **Pre-retrieved context + `search_handbook` tool + explicit "NO RESULTS" message** | ✅ | ✅ "I don't know" |

Takeaways: (1) give the model a legitimate tool for every kind of question it
will get, including "look it up" (this is called **agentic RAG**); (2) make
empty results explicit, never silent; (3) **test tool selection on a fixed
question set** before trusting it (layer 8).

---

## 7. Checklist: you understand this when you can…

- [ ] Explain why the model proposes tool calls but never executes them.
- [ ] Draw the tool-call loop and the exact messages appended at each step.
- [ ] Write a tool definition with a good description and a JSON Schema.
- [ ] Explain host / client / server and tools / resources / prompts in MCP.
- [ ] Choose between stdio and Streamable HTTP.
- [ ] Summarise what changed in MCP 2026-07-28 (stateless, no `initialize`).
- [ ] Convert MCP tool listings into Ollama `tools`.
- [ ] List at least 4 tool-safety controls (LLM05, LLM06, confused deputy, loop limit).

---

## 8. Official sources and further reading

- Ollama, *Tool calling*: <https://docs.ollama.com/capabilities/tool-calling>
- Ollama blog, *Streaming responses with tool calling*: <https://ollama.com/blog/streaming-tool>
- Ollama models with tool support: <https://ollama.com/search?c=tools>
- MCP, *Introduction*: <https://modelcontextprotocol.io/docs/getting-started/intro>
- MCP, *Architecture overview*: <https://modelcontextprotocol.io/docs/learn/architecture>
- MCP Specification 2026-07-28: <https://modelcontextprotocol.io/specification/2026-07-28>
- MCP blog, *The 2026-07-28 Specification*: <https://blog.modelcontextprotocol.io/posts/2026-07-28/>
- MCP Python SDK: <https://github.com/modelcontextprotocol/python-sdk>
- MCP Inspector: <https://github.com/modelcontextprotocol/inspector>
- JSON-RPC 2.0 specification: <https://www.jsonrpc.org/specification>
- OWASP LLM06:2025 Excessive Agency: <https://genai.owasp.org/llmrisk/llm062025-excessive-agency/>

*MCP facts were checked against the official spec and blog on 2026-11-20.*
