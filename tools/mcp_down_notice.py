"""LOCAL PATCH 2026-12-28 mend 9 (pressure test 5ed88e3675bd): tell the session which tool servers are down.

When an MCP server fails to connect (or parks after losing its connection), its tools simply vanish from
the catalogue. tool_search then said "the sources above are connected and their tools remain available.
Retry", and the model spent ten minutes searching old files (Q4, 12-28 12:15-12:25). This builds one line
from the profile's live MCP status (tools.mcp_tool_discovery.get_mcp_status, cached state, never connects):

    Not connected in this session: alex_newfinance (connection refused). Its tools can't be used now; say so
    in your answer if it matters.

It names whichever server is down, is empty again once the server reconnects (status is read on every
call), and is used by tool_search, tool_describe and the unknown-tool error, so every profile and every
lane (scheduled runs included) gets it. Never raises.
"""
from __future__ import annotations

from typing import Optional

_DOWN = ("failed", "connecting")


def down_servers() -> list[dict]:
    try:
        from tools.mcp_tool_discovery import get_mcp_status
        return [s for s in get_mcp_status() if not s.get("disabled") and s.get("status") in _DOWN]
    except Exception:
        return []


def _why(entry: dict) -> str:
    err = str(entry.get("error") or "").strip()
    if entry.get("status") == "connecting":
        return "still connecting"
    if entry.get("needs_auth"):
        return "sign-in rejected"
    low = err.lower()
    for key, word in (("refused", "connection refused"), ("connect call failed", "connection refused"),
                      ("all connection attempts failed", "connection refused"), ("timed out", "timed out"), ("timeout", "timed out"),
                      ("name or service", "host not found"), ("nodename", "host not found"),
                      ("401", "key refused"), ("403", "key refused")):
        if key in low:
            return word
    return err[:80] or "connection lost"


def down_notice() -> Optional[str]:
    down = down_servers()
    if not down:
        return None
    names = ", ".join(f"{s['name']} ({_why(s)})" for s in down)
    one = len(down) == 1
    return (f"Not connected in this session: {names}. {'Its' if one else 'Their'} tools can't be used now; "
            "say so in your answer if it matters.")
