"""LOCAL PATCH 2026-12-28 mend 5 (pressure test 42fcd8572784): a cron run that lost its tools is not "ok".

Before this, a scheduled run whose tool calls were refused (the fail-closed pre_tool_call guard timing out,
or MCP tools gone: "is not a known tool") still ended with an answer and was booked last_status "ok", with
nobody told (12-25, 12-27 and 12-28 morning runs; 24 lost calls). This module reads the run's own tool
results from the profile's state.db (the run's session and any child session it rotated into) and, when
tools were lost, books the run "incomplete" and sends ONE notice to the seat that owns the job's profile
through the Alex Identity inbox. It never alerts the job's delivery target (that is Alex's Telegram).

Where a run's result is written: the answer goes to ``$HERMES_HOME/cron/output/<job_id>/<timestamp>.md``
(cron.jobs.save_job_output); the status to ``$HERMES_HOME/cron/jobs.json`` (last_status, last_error,
last_run_at; cron.jobs.mark_job_run) and the execution ledger (cron.executions.finish_execution).
This module adds ``last_audit`` (counts and samples) to the same job record.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import urllib.request
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

LOST_MARKERS = (
    "pre_tool_call plugin callback timed out",   # fail-closed guard refused the call (mend 4)
    "is not a known tool",                       # MCP tools vanished mid-run
    "Unknown tool:",
    # mend 11 (12-28, fe7bc5402a4c): the tool sandbox gone (Docker stopped when the disk filled at 13:11)
    "not available in this execution context",
    "EnvironmentConnectionError",
    "'docker version' failed",
    "No space left on device",
)
MIN_LOST = 3          # this many lost calls make the run incomplete ...
MIN_SHARE = 0.5       # ... or any loss that is at least half of the run's tool results
INCOMPLETE = "incomplete"

# Seat that owns each profile's scheduled jobs (hermes-investor's inbox is routed to its maintainer).
OWNER_SEATS = {"head": "head-of-research", "analyst": "research-analyst"}
DEFAULT_SEAT = "openclaw-hermes-maintainer"
IDENTITY_URL = "http://desk.tailc74a8f.ts.net:8770/mcp"


def _home() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home())


def _session_ids(agents: Iterable) -> list[str]:
    out = []
    for a in agents or []:
        sid = getattr(a, "session_id", None)
        if sid and sid not in out:
            out.append(sid)
    return out


def tool_results(session_ids: list[str], db_path: Optional[Path] = None) -> list[str]:
    """Every tool result of the sessions and of any session that continued them (compaction child)."""
    if not session_ids:
        return []
    db = sqlite3.connect(f"file:{db_path or _home() / 'state.db'}?mode=ro", uri=True, timeout=5)
    try:
        ids, frontier = list(session_ids), list(session_ids)
        while frontier:
            q = ",".join("?" * len(frontier))
            kids = [r[0] for r in db.execute(
                f"select id from sessions where parent_session_id in ({q})", frontier) if r[0] not in ids]
            ids += kids
            frontier = kids
        q = ",".join("?" * len(ids))
        return [r[0] or "" for r in db.execute(
            f"select content from messages where role='tool' and session_id in ({q}) order by id", ids)]
    finally:
        db.close()


def assess(results: list[str]) -> Optional[dict]:
    lost = [r for r in results if any(m in r for m in LOST_MARKERS)]
    if not lost:
        return None
    if len(lost) < MIN_LOST and len(lost) < MIN_SHARE * max(len(results), 1):
        return None
    return {"tool_results": len(results), "lost": len(lost),
            "samples": [r[:160] for r in lost[:3]]}


def host_degraded_path(home: Optional[Path] = None) -> Path:
    """mend 11: the host guard (``~/.hermes/bin/host_guard.py``, run by the investor watchdog every 5 min)
    keeps this file while an episode lasts: internal disk under 5 GB free, or Docker not answering."""
    h = home or _home()
    root = h.parent.parent if h.parent.name == "profiles" else h
    return root / "host_degraded.json"


def host_episode(home: Optional[Path] = None) -> Optional[dict]:
    try:
        return json.loads(host_degraded_path(home).read_text())
    except (OSError, ValueError):
        return None


def _identity_token(home: Path) -> str:
    try:
        for line in (home / ".env").read_text().splitlines():
            if line.startswith("IDENTITY_TOKEN_HERMES="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def _send_notice(seat: str, request: str, known: str, home: Path) -> str:
    tok = _identity_token(home)
    if not tok:
        return "no identity key in this profile"
    sid, n = None, 0

    def rpc(method, params=None, notify=False):
        nonlocal sid, n
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            n += 1
            body["id"] = n
        h = {"Authorization": "Bearer " + tok, "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if sid:
            h["Mcp-Session-Id"] = sid
        with urllib.request.urlopen(urllib.request.Request(IDENTITY_URL, json.dumps(body).encode(), h),
                                    timeout=20) as r:
            sid = r.headers.get("Mcp-Session-Id") or sid
            raw = r.read().decode()
        for line in raw.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:])
        return json.loads(raw) if raw.strip() else None

    rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "hermes-cron-run-audit", "version": "1"}})
    rpc("notifications/initialized", notify=True)
    r = rpc("tools/call", {"name": "inbox_send", "arguments": {
        "from_agent": f"hermes-{home.name if home.name != '.hermes' else 'default'} cron",
        "to_seat": seat, "request": request, "known": known,
        "done_when": "The run's lost work is redone or its cause is fixed, and you say which.",
        "by_when": "1d", "if_late": "The job keeps running on its schedule; this run's work stays undone.",
        "answer_to": "This job.",
        "limits": "Do not message Alex for this. Do not start the scheduled job by hand.",
    }})
    text = "".join(c.get("text", "") for c in ((r or {}).get("result") or {}).get("content", []))
    return text[:200] or "sent"


def audit_completed_run(d, agents: Iterable) -> None:
    """Called after a run produced its answer and before its status is booked. Marks ``d`` incomplete
    (d.audit_status / d.error) and sends one notice per job per day. Never raises."""
    try:
        if not d.success or d.job.get("no_agent"):
            return
        found = assess(tool_results(_session_ids(agents)))
        episode = host_episode()
        # Only a Docker-down episode costs a run its tools; low disk alone is a warning (notice only).
        if episode and not any("docker" in r for r in episode.get("reasons") or []):
            episode = None
        if episode and not found:
            found = {"tool_results": None, "lost": 0, "samples": [],
                     "host": episode.get("reasons"), "host_since": episode.get("since")}
        if not found:
            return
        job, home = d.job, _home()
        d.audit_status = INCOMPLETE
        if found.get("host") and not found["lost"]:
            d.error = (f"Run incomplete: the host was degraded during it ({'; '.join(found['host'])}, since "
                       f"{found['host_since']}); its tools may have been missing.")
        else:
            d.error = (f"Run incomplete: {found['lost']} of {found['tool_results']} tool calls were refused "
                       "(tools lost mid-run); its answer may lack the work the job is for.")
        found["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        seat = OWNER_SEATS.get(home.name, DEFAULT_SEAT)
        stamp = home / "cron" / f".audit_notice_{job['id']}"
        today = time.strftime("%Y-%m-%d")
        if stamp.exists() and stamp.read_text().strip() == today:
            found["notice"] = "already sent today"
        else:
            try:
                found["notice"] = _send_notice(
                    seat,
                    f"Scheduled job '{job.get('name')}' ({job['id']}, profile {home.name}) ran incomplete: "
                    + (d.error if found.get("host") and not found["lost"] else
                       f"{found['lost']} of {found['tool_results']} tool calls were refused mid-run."),
                    "Hermes cron run audit (cron/run_audit.py). Samples of the refusals: "
                    + " | ".join(found["samples"]), home)
                stamp.write_text(today)
            except Exception as e:  # the notice must never break bookkeeping
                found["notice"] = f"notice failed: {type(e).__name__}: {e}"[:200]
        found["seat"] = seat
        d.audit = found
        logger.warning("Cron job '%s' booked %s: %s (notice to %s: %s)", job.get("name"), INCOMPLETE,
                       d.error, seat, found.get("notice"))
    except Exception as e:
        logger.warning("cron run audit skipped for %s: %s", getattr(d, "job", {}).get("id"), e)
