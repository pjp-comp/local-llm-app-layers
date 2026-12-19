"""HelpDesk MCP server (layer 4): exposes tools + resources over MCP.

Run standalone (stdio):   python app/mcp_server/helpdesk_server.py
Inspect interactively:    npx @modelcontextprotocol/inspector .venv/bin/python app/mcp_server/helpdesk_server.py

This process knows nothing about LLMs. It only offers capabilities; the HOST
(stage4_mcp_tools.py) decides when to call them, on whose behalf, and whether
the user must confirm first.

Tools
  get_leave_balance(employee_id)                 read-only
  list_my_tickets(employee_id)                   read-only
  create_ticket(employee_id, title, description, priority)   writes data
Resources
  handbook://{name}   raw handbook document, e.g. handbook://leave-policy

`employee_id` is an IDENTITY parameter: the host fills it from the logged-in
user and hides it from the model, so the model can't act as someone else.
SDK: mcp 2.x (FastMCP was renamed MCPServer in 2.0). Protocol 2026-07-28.
"""
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.types import ToolAnnotations

DATA = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA / "helpdesk.db"
HANDBOOK = DATA / "handbook"

server = MCPServer(
    "helpdesk_tools",
    version="1.0.0",
    instructions="Acme Corp HR/IT actions: leave balances and IT tickets.",
    log_level="WARNING",          # stdout is the protocol channel; logs go to stderr
)


# ─────────────────────────────────────────────────────────────────────────────
# Tiny database (fictional sample data)
# ─────────────────────────────────────────────────────────────────────────────
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS employees(
                id TEXT PRIMARY KEY, name TEXT, role TEXT, contract TEXT,
                leave_total INTEGER, leave_used INTEGER);
            CREATE TABLE IF NOT EXISTS tickets(
                id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id TEXT, title TEXT,
                description TEXT, priority TEXT, status TEXT, created_at TEXT);
        """)
        if not conn.execute("SELECT 1 FROM employees LIMIT 1").fetchone():
            conn.executemany("INSERT INTO employees VALUES (?,?,?,?,?,?)", [
                ("E42", "Priya", "employee", "full-time", 20, 7),
                ("E13", "Alex",  "employee", "part-time (3 days/week)", 12, 10),
                ("E07", "Sam",   "hr_admin", "full-time", 20, 2),
            ])
            conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('tickets', 1000)")


init_db()


def _employee(conn, employee_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM employees WHERE id=?", (employee_id,)).fetchone()
    if not row:
        raise ToolError(f"unknown employee {employee_id}")
    return row


# ─────────────────────────────────────────────────────────────────────────────
# Tools
# ─────────────────────────────────────────────────────────────────────────────
@server.tool(annotations=ToolAnnotations(title="Get leave balance", read_only_hint=True))
def get_leave_balance(employee_id: str) -> dict:
    """Get the current user's OWN annual leave balance: days total, used/taken and remaining.
    Use whenever the user asks about THEIR leave, vacation, holiday or days off that they
    have left, remaining, used, taken or available (e.g. "what's left of my holiday allowance?").
    For general leave RULES (entitlements, carry-over) use search_handbook instead."""
    with db() as conn:
        e = _employee(conn, employee_id)
    return {"employee": e["name"], "contract": e["contract"], "days_total": e["leave_total"],
            "days_used": e["leave_used"], "days_remaining": e["leave_total"] - e["leave_used"]}


@server.tool(annotations=ToolAnnotations(title="List my tickets", read_only_hint=True))
def list_my_tickets(employee_id: str) -> list[dict]:
    """List the current user's IT tickets with their status.
    Use when the user asks about their existing tickets or requests."""
    with db() as conn:
        _employee(conn, employee_id)
        rows = conn.execute("SELECT id, title, priority, status, created_at FROM tickets "
                            "WHERE employee_id=? ORDER BY id DESC LIMIT 10", (employee_id,)).fetchall()
    return [dict(r) for r in rows]


@server.tool(annotations=ToolAnnotations(title="Create IT ticket", read_only_hint=False,
                                         destructive_hint=False, idempotent_hint=False))
def create_ticket(employee_id: str, title: str, description: str,
                  priority: Literal["low", "normal", "high"] = "normal") -> dict:
    """Create an IT support ticket for the current user.
    Use when the user reports a technical problem (broken laptop, software access, etc.)
    or explicitly asks to open a ticket. Use priority "high" only if work is blocked."""
    title, description = title.strip(), description.strip()
    if not 5 <= len(title) <= 120:                       # validate - never trust model output
        raise ToolError("title must be 5-120 characters")
    if len(description) > 2000:
        raise ToolError("description too long (max 2000 characters)")
    with db() as conn:
        _employee(conn, employee_id)
        cur = conn.execute(
            "INSERT INTO tickets(employee_id, title, description, priority, status, created_at) "
            "VALUES (?,?,?,?,?,?)",          # parameterised SQL: model text can't inject SQL
            (employee_id, title, description, priority, "open",
             datetime.now().isoformat(timespec="seconds")))
    return {"ticket_id": cur.lastrowid, "status": "open", "priority": priority, "title": title}


# ─────────────────────────────────────────────────────────────────────────────
# Resources (application-controlled, read-only data)
# ─────────────────────────────────────────────────────────────────────────────
@server.resource("handbook://{name}", mime_type="text/markdown")
def handbook_doc(name: str) -> str:
    """A general (non-confidential) handbook document, e.g. handbook://leave-policy"""
    path = HANDBOOK / f"{name}.md"           # top-level only: hr-confidential/ is not reachable
    if not path.is_file():
        raise ResourceError(f"no handbook document named {name!r}")
    return path.read_text()


if __name__ == "__main__":
    server.run()                              # stdio transport
