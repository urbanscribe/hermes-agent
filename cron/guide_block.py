"""Mend 10 (2026-12-28): code opens the desk's guide, not the model.

A scheduled job listed in ``$HERMES_HOME/cron/guides.json`` gets the guide it needs fetched LIVE from the
profile's ANF MCP server (``research_process_get``) and placed at the very top of its first message.
Never a stored copy: every run asks the server again. If the fetch fails, one line says so and why, and
the run goes on.

guides.json: ``{"<job name>": ["core", "reports"], ...}``. "core" = research_process_get() (the
Investment Research North Star); "reports" = research_process_get(doc="reports") (how anything Alex reads
is written). A job not listed gets nothing (plumbing jobs).
"""
from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DOCS = {
    "core": ({}, "THE INVESTMENT RESEARCH NORTH STAR (core)", "research_process_get()"),
    "reports": ({"doc": "reports"}, "THE RESEARCH REPORTS NORTH STAR", 'research_process_get(doc="reports")'),
}
ANF_SERVER_NAMES = ("finance", "alex_newfinance", "alex-newfinance")
TIMEOUT = 25


def _home() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home())


def job_docs(job: dict, home: Optional[Path] = None) -> list:
    try:
        f = (home or _home()) / "cron" / "guides.json"
        if not f.exists():
            return []
        m = json.loads(f.read_text())
        want = m.get(str(job.get("name") or "")) or m.get(str(job.get("id") or "")) or []
        return [d for d in want if d in DOCS]
    except Exception as e:  # never break a run
        logger.warning("guide_block: guides.json unreadable: %s", e)
        return []


def _anf_server(home: Path):
    import yaml
    cfg = yaml.safe_load((home / "config.yaml").read_text()) or {}
    servers = cfg.get("mcp_servers") or {}
    env = _profile_env(home)
    def expand(v):
        import os, re
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}",
                      lambda m: env.get(m.group(1), os.environ.get(m.group(1), "")), str(v))
    for name in ANF_SERVER_NAMES:
        s = servers.get(name)
        if s and s.get("url") and s.get("enabled", True):
            return name, expand(s["url"]), {k: expand(v) for k, v in (s.get("headers") or {}).items()}
    return None, None, {}


def _profile_env(home: Path) -> dict:
    """This profile's own .env (the gateway process serves several profiles, so os.environ may not hold it)."""
    out = {}
    try:
        for ln in (home / ".env").read_text().splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k] = v
    except Exception:
        pass
    return out


def _post(url, headers, body, sid=None):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers}
    if sid:
        h["Mcp-Session-Id"] = sid
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read().decode("utf-8", "replace")
        new_sid = r.headers.get("Mcp-Session-Id") or sid
    if raw.lstrip().startswith("{"):
        return json.loads(raw), new_sid
    data = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
    for d in reversed(data):
        try:
            return json.loads(d), new_sid
        except Exception:
            continue
    return {}, new_sid


def fetch(doc: str, home: Optional[Path] = None) -> tuple:
    """Return (ok, text_or_reason)."""
    home = home or _home()
    args, _title, _call = DOCS[doc]
    try:
        name, url, headers = _anf_server(home)
        if not url:
            return False, "no ANF finance server in this profile's config"
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "hermes-cron-guide", "version": "1"}}}
        _r, sid = _post(url, headers, init)
        try:
            _post(url, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
        except Exception:
            pass
        res, _ = _post(url, headers, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                      "params": {"name": "research_process_get", "arguments": args}}, sid)
        if res.get("error"):
            return False, f"server error: {str(res['error'])[:160]}"
        result = res.get("result") or {}
        texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
        body = "\n".join(texts).strip()
        if result.get("isError"):
            return False, f"tool error: {body[:160]}"
        # The tool answers JSON with the page in a text field; take the page itself when it does.
        try:
            j = json.loads(body)
            d = j.get("data") if isinstance(j, dict) and isinstance(j.get("data"), dict) else j
            if isinstance(d, dict) and isinstance(d.get("content"), str) and len(d["content"]) > 200:
                body = (f"(file {d.get('path', '?')}, sha256 {str(d.get('sha256', ''))[:12]}, "
                        f"{d.get('bytes', len(d['content'])):,} bytes)\n" + d["content"])
        except Exception:
            pass
        if len(body) < 200:
            return False, f"answer too short ({len(body)} characters)"
        return True, body
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"


def render(docs: list, home: Optional[Path] = None) -> str:
    """The block for the top of the first message; '' when the job needs no guide."""
    out = []
    home = home or _home()
    try:
        srv = _anf_server(home)[0]
    except Exception:
        srv = None
    tool = f"mcp__{srv.replace('-', '_')}__research_process_get" if srv else "research_process_get"
    for d in docs:
        _a, title, _call = DOCS[d]
        arg = '{"doc": "reports"}' if d == "reports" else "{}"
        call = f"{tool} with arguments {arg}"
        ok, text = fetch(d, home)
        if ok:
            out.append(f"=== {title}: read live for this run with {call}; it comes first: where anything "
                       f"below differs, this wins ===\n{text}\n=== END OF {title} ===\n")
        else:
            logger.warning("guide_block: %s not read: %s", d, text)
            out.append(f"GUIDE NOT READ: {call} could not be read for this run ({text}). "
                       f"Call it yourself before you judge or write (with tool_search: tool_call, name {tool}).\n")
    return ("\n".join(out) + "\n") if out else ""


def block_for_job(job: dict) -> str:
    try:
        docs = job_docs(job)
        return render(docs) if docs else ""
    except Exception as e:
        logger.warning("guide_block failed: %s", e)
        return ""
