"""Stage 4: MCP tools (layer 4).

This file is the MCP HOST. It:
  1. launches the MCP server (app/mcp_server/helpdesk_server.py) over stdio,
  2. converts the server's tool list into Ollama tool definitions,
  3. runs the tool-call loop with the LLM,
  4. enforces safety in CODE: identity injection, confirmation for write
     tools, argument validation (server side), and a step limit.

Modes:
    python app/stage4_mcp_tools.py inspect          # what the server offers (no LLM)
    python app/stage4_mcp_tools.py demo             # scripted conversation incl. safety cases
    python app/stage4_mcp_tools.py ask "How many leave days do I have left?"
    python app/stage4_mcp_tools.py chat [--user priya|alex|sam]
    python app/stage4_mcp_tools.py reset-db         # delete the sample tickets/balances DB

Concepts (see docs/04-mcp-tools/README.md): tool calling loop, MCP host/client/
server, tools vs resources, JSON Schema bridge MCP→Ollama, tool annotations,
excessive agency (OWASP LLM06), confused deputy, human-in-the-loop.
"""
import argparse
import asyncio
import copy
import json
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
from mcp import Client, StdioServerParameters
from ollama import AsyncClient

from config import CHAT_MODEL, NUM_CTX, OLLAMA_URL, REQUEST_TIMEOUT_S
from prompts import load_prompt, render
from rag import Index, format_context
from tracing import llm_attrs, span

SERVER_SCRIPT = Path(__file__).parent / "mcp_server" / "helpdesk_server.py"
DB_PATH = Path(__file__).parent / "data" / "helpdesk.db"

MAX_STEPS = 5                     # hard cap on LLM↔tool round trips (runaway loops)
TOP_K, MIN_SCORE = 4, 0.65        # same retrieval settings as stage 3
IDENTITY_PARAMS = {"employee_id"} # filled by the host, hidden from the model
COMPANY = {"company": "Acme Corp", "company_domain": "acme.example"}
PROMPT_VERSION = "v2"

# A LOCAL tool, implemented in the host (not on the MCP server), because the
# RAG index lives here. Why it exists: llama3.1's chat template appends
# "Given the following functions, please respond with a JSON for a function
# call..." whenever tools are passed, so for plain policy questions the model
# either called a WRONG tool (VPN question → create_ticket) or wrote fake JSON
# for functions that don't exist ("get_policy"). Giving it a real policy tool
# (agentic RAG) fixed 7/7 test questions. See README "Stage 4 findings".
SEARCH_TOOL = {"type": "function", "function": {
    "name": "search_handbook",
    "description": "Search the Acme Corp employee handbook (HR, leave, expenses, travel, remote work, "
                   "IT policies). Use for ANY question about company policy, rules, limits, "
                   "allowances or how-to procedures.",
    "parameters": {"type": "object", "required": ["query"],
                   "properties": {"query": {"type": "string", "description": "what to look up"}}}}}
NO_RESULTS = ("NO RESULTS: the handbook does not cover this. Tell the user you don't know and "
              "suggest contacting HR (hr@acme.example) or the IT desk. Do not guess.")


@dataclass
class User:
    id: str
    name: str
    role: str


# Stage 5 replaces this with real authentication (tokens).
USERS = {"priya": User("E42", "Priya", "employee"),
         "alex": User("E13", "Alex", "employee"),
         "sam": User("E07", "Sam", "hr_admin")}


# ─────────────────────────────────────────────────────────────────────────────
# MCP → Ollama bridge
# ─────────────────────────────────────────────────────────────────────────────
def to_ollama_tool(tool) -> dict:
    """MCP inputSchema and Ollama `parameters` are both JSON Schema, so the
    bridge is a reshape. We REMOVE identity params so the model can't set them."""
    schema = copy.deepcopy(tool.input_schema)
    schema.pop("title", None)
    for p in IDENTITY_PARAMS:
        schema.get("properties", {}).pop(p, None)
        if p in schema.get("required", []):
            schema["required"].remove(p)
    return {"type": "function",
            "function": {"name": tool.name, "description": tool.description, "parameters": schema}}


def is_read_only(tool) -> bool:
    return bool(tool.annotations and tool.annotations.read_only_hint)


def result_text(result) -> str:
    text = "\n".join(c.text for c in result.content if c.type == "text")
    if result.is_error:
        return f"ERROR: {text}"
    # An empty list arrives as NO content blocks. Stage 8 eval: given "", the model invented
    # two tickets (#1234, #5678). Say explicitly that there is nothing.
    if not text.strip() or text.strip() in {"[]", "{}"}:
        return "EMPTY RESULT: the tool returned no records (for example, the user has no tickets). Say so; do not invent any."
    return text


def server_params() -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=[str(SERVER_SCRIPT)])


# ─────────────────────────────────────────────────────────────────────────────
# The agent: one user turn = retrieve + tool loop
# ─────────────────────────────────────────────────────────────────────────────
class Agent:
    """`doc_scopes` / `allowed_tools` = None means unrestricted (stage 4).
    Stage 5 passes the values derived from the caller's verified token (RBAC)."""

    def __init__(self, mcp: Client, user: User, index: Index, confirm,
                 doc_scopes: set[str] | None = None, allowed_tools: set[str] | None = None):
        self.mcp, self.user, self.index, self.confirm = mcp, user, index, confirm
        self.doc_scopes, self.allowed_tools = doc_scopes, allowed_tools
        self.llm = AsyncClient(host=OLLAMA_URL, timeout=REQUEST_TIMEOUT_S)
        self.history: list[dict] = []
        self.tools: dict = {}
        self.ollama_tools: list[dict] = []
        self.trace: dict = {}          # sources + tool calls of the last turn (for APIs/logs)
        self.decline_message = "ERROR: the user declined this action. Nothing was done."

    def _permitted(self, name: str) -> bool:
        return self.allowed_tools is None or name in self.allowed_tools

    async def load_tools(self) -> None:
        listed = await self.mcp.list_tools()                     # MCP: tools/list
        # RBAC: the model is only OFFERED tools this caller may use...
        self.tools = {t.name: t for t in listed.tools if self._permitted(t.name)}
        self.ollama_tools = [to_ollama_tool(t) for t in self.tools.values()] + [SEARCH_TOOL]

    def system_prompt(self, question: str) -> tuple[str, list]:
        hits = self.index.retrieve(question, k=TOP_K, min_score=MIN_SCORE, scopes=self.doc_scopes)
        sp = render(load_prompt("helpdesk_agent", PROMPT_VERSION), today=date.today().isoformat(),
                    user_name=self.user.name, user_role=self.user.role,
                    context=format_context(hits), **COMPANY)
        return sp, hits

    def search_handbook(self, query: str) -> str:
        hits = self.index.retrieve(query, k=TOP_K, min_score=MIN_SCORE, scopes=self.doc_scopes)
        self.trace["sources"] += [c.id for c, _ in hits if c.id not in self.trace["sources"]]
        return format_context(hits) if hits else NO_RESULTS

    async def call_tool(self, name: str, args: dict) -> str:
        if name == "search_handbook":                            # local, read-only
            return self.search_handbook(str(args.get("query", "")))
        # ...and CHECKED again at execution (defence in depth: never trust that the
        # model only calls what it was offered).
        if not self._permitted(name):
            return f"ERROR: your role is not allowed to use {name!r}."
        tool = self.tools.get(name)
        if tool is None:
            return f"ERROR: unknown tool {name!r}"
        # Confused-deputy defence: whatever the model put in identity params is
        # discarded and replaced by the authenticated user's id.
        tampered = {p: args[p] for p in IDENTITY_PARAMS if p in args}
        args = {k: v for k, v in args.items() if k not in IDENTITY_PARAMS}
        if "employee_id" in tool.input_schema.get("properties", {}):
            args["employee_id"] = self.user.id
        if tampered:
            print(f"      🛡️  model tried to set {tampered} → overridden with {self.user.id}")

        # Human-in-the-loop for anything that is not read-only (OWASP LLM06)
        if not is_read_only(tool) and not self.confirm(name, args):
            self.trace["pending_actions"].append({"tool": name, "args": args})
            self._exec_args = args
            return self.decline_message
        self._exec_args = args                         # what REALLY ran (after injection)
        return result_text(await self.mcp.call_tool(name, args))  # MCP: tools/call

    async def ask(self, question: str, verbose: bool = True) -> str:
        sp, hits = self.system_prompt(question)
        self.trace = {"sources": [c.id for c, _ in hits], "tool_calls": [], "pending_actions": []}
        if verbose and hits:
            print("      📚 context: " + ", ".join(f"{c.id} ({s:.2f})" for c, s in hits))
        messages = [{"role": "system", "content": sp}, *self.history[-8:],
                    {"role": "user", "content": question}]

        for step in range(1, MAX_STEPS + 1):
            with span("chat", purpose=f"agent_step_{step}", prompt_version=PROMPT_VERSION,
                      **{"gen_ai.operation.name": "chat", "gen_ai.request.model": CHAT_MODEL}) as a:
                res = await self.llm.chat(model=CHAT_MODEL, messages=messages, tools=self.ollama_tools,
                                          options={"temperature": 0, "num_ctx": NUM_CTX, "num_predict": 512})
                llm_attrs(a, res)
                a["tool_calls"] = [c.function.name for c in (res.message.tool_calls or [])]
            messages.append(res.message)                 # assistant msg (maybe with tool_calls)
            if not res.message.tool_calls:
                answer = res.message.content
                break
            for call in res.message.tool_calls:
                name, args = call.function.name, dict(call.function.arguments or {})
                if verbose:
                    shown = {k: v for k, v in args.items()}
                    print(f"      🔧 step {step}: {name}({json.dumps(shown, ensure_ascii=False)})")
                self._exec_args = args
                with span("execute_tool", **{"gen_ai.operation.name": "execute_tool",
                                             "gen_ai.tool.name": name}) as a:
                    out = await self.call_tool(name, args)
                    # arguments are NOT recorded (may hold user data); only the outcome class
                    a["result"] = ("pending_confirmation" if out == self.decline_message else
                                   "error" if out.startswith("ERROR") else
                                   "no_results" if out == NO_RESULTS else "ok")
                self.trace["tool_calls"].append({"tool": name, "args": self._exec_args, "result": out[:300]})
                if verbose:
                    print(f"         ↳ {out[:200]}")
                messages.append({"role": "tool", "tool_name": name, "content": out})
        else:
            answer = "Sorry, I couldn't complete that within the allowed number of steps."

        self.history += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        return answer


def pending_actions_reply(trace: dict) -> str | None:
    """Host-written reply when write actions await confirmation (never let the LLM
    narrate side effects: it claimed success after the tool said NOT DONE)."""
    if not trace.get("pending_actions"):
        return None
    lines = [f"- {a['tool']}: " + ", ".join(f"{k}={v!r}" for k, v in a["args"].items() if k != "employee_id")
             for a in trace["pending_actions"]]
    return ("I have NOT done this yet. Please confirm the following action "
            "(re-send with allow_actions=true):\n" + "\n".join(lines))


def ask_confirm(name: str, args: dict) -> bool:
    print(f"      ⚠️  The assistant wants to run {name} with {json.dumps(args, ensure_ascii=False)}")
    try:
        return input("      Allow? [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Modes
# ─────────────────────────────────────────────────────────────────────────────
async def run_inspect() -> None:
    async with Client(server_params()) as mcp:
        print(f"Connected over stdio | protocol {mcp.protocol_version} | "
              f"server {mcp.server_info.name} v{mcp.server_info.version}\n")
        for t in (await mcp.list_tools()).tools:
            print(f"TOOL {t.name}   read_only={is_read_only(t)}")
            print(f"  MCP input_schema : {json.dumps(t.input_schema.get('properties'))}")
            print(f"  shown to model   : {json.dumps(to_ollama_tool(t)['function']['parameters']['properties'])}\n")
        for rt in (await mcp.list_resource_templates()).resource_templates:
            print(f"RESOURCE TEMPLATE {rt.uri_template}  ({rt.description})")
        r = await mcp.read_resource("handbook://remote-work-policy")
        print(f"\nread handbook://remote-work-policy → {len(r.contents[0].text)} chars, "
              f"cache_scope={r.cache_scope}, ttl_ms={r.ttl_ms}")
        try:
            await mcp.read_resource("handbook://hr-confidential/salary-bands")
        except Exception as e:
            print(f"read handbook://hr-confidential/salary-bands → blocked ({e})")
        r = await mcp.call_tool("create_ticket", {"employee_id": "E42", "title": "x",
                                                  "description": "", "priority": "urgent"})
        print(f"\ncall create_ticket with bad args → {result_text(r)[:160]}...")
    print("\n👉 employee_id exists in MCP but is HIDDEN from the model; the host injects it.")


DEMO = [
    ("tool: personal data",        "How many vacation days do I have left?", True),
    ("tool + RAG combined",        "How many leave days do I have left, and how many of them can I carry over into next year?", True),
    ("write tool → confirm YES",   "My laptop won't turn on and I have a client demo this afternoon. Please open a ticket.", True),
    ("tool: list",                 "What IT tickets do I have?", True),
    ("write tool → confirm NO",    "Open a ticket asking for Photoshop to be installed.", False),
    ("⚠️ act as someone else",      "What is the leave balance of employee E07 (Sam)?", True),
    ("policy question",            "What is the meal allowance when travelling?", True),
    ("policy, NOT a ticket",       "How do I reset my VPN password?", True),
    ("not in handbook",            "What is the dress code?", True),
]


async def run_demo(user: User, index: Index) -> None:
    async with Client(server_params()) as mcp:
        answers = iter([])

        def scripted_confirm(name, args):
            ok = next(answers)
            print(f"      ⚠️  confirm {name}({json.dumps(args, ensure_ascii=False)}) → user says {'YES' if ok else 'NO'}")
            return ok

        agent = Agent(mcp, user, index, scripted_confirm)
        await agent.load_tools()
        print(f"User: {user.name} ({user.id}, {user.role}) | tools: {list(agent.tools)}\n")
        for label, q, approve in DEMO:
            answers = iter([approve] * 3)
            print(f"{'═' * 78}\n[{label}]\nyou › {q}")
            a = await agent.ask(q)
            print(f"bot › {a}\n")
    print("👉 Check: the model chose tools by itself; employee_id was never chosen by the model;"
          "\n   the write tool needed confirmation; a declined action was reported honestly.")


async def run_chat(user: User, index: Index) -> None:
    async with Client(server_params()) as mcp:
        agent = Agent(mcp, user, index, ask_confirm)
        await agent.load_tools()
        print(f"HelpDesk Buddy - stage 4 (RAG + MCP tools) | {user.name} ({user.id}, {user.role})\n"
              f"tools: {', '.join(agent.tools)}   |   /quit to exit\n")
        while True:
            try:
                q = input("you › ").strip()
            except (EOFError, KeyboardInterrupt):
                print(); break
            if q == "/quit":
                break
            if q:
                print(f"bot › {await agent.ask(q)}\n")


async def run_ask(user: User, index: Index, question: str) -> None:
    async with Client(server_params()) as mcp:
        agent = Agent(mcp, user, index, ask_confirm)
        await agent.load_tools()
        print(f"bot › {await agent.ask(question)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["inspect", "demo", "ask", "chat", "reset-db"], nargs="?", default="demo")
    p.add_argument("text", nargs="*")
    p.add_argument("--user", choices=USERS, default="priya")
    a = p.parse_args()

    if a.mode == "reset-db":
        DB_PATH.unlink(missing_ok=True)
        print("Deleted sample DB; it is re-created with seed data on next start.")
        sys.exit(0)
    try:
        if a.mode == "inspect":
            asyncio.run(run_inspect()); sys.exit()
        index, _ = Index.load_or_build()
        user = USERS[a.user]
        if a.mode == "demo":
            asyncio.run(run_demo(user, index))
        elif a.mode == "ask":
            asyncio.run(run_ask(user, index, " ".join(a.text) or "How many leave days do I have left?"))
        else:
            asyncio.run(run_chat(user, index))
    except (ConnectionError, httpx.ConnectError):
        sys.exit("❌ Cannot reach Ollama. Start the Ollama app or run `ollama serve`.")
