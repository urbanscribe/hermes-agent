"""LOCAL PATCH 2026-12-28 mend 7 (pressure test 74ebaea29a6a): read a saved large tool answer.

A tool answer over its size limit is saved to ``$HERMES_HOME/cache/spillover/<name>.txt`` and the
model gets a preview. A profile without the ``file`` toolset (head) had no way to read the rest.
This tool reads that one folder only, in parts or by search. It cannot read anything else, write,
or run anything, so it gives no new file or shell access.
"""
from __future__ import annotations

import re
from pathlib import Path

from tools.registry import registry, tool_error, tool_result

TOOL_NAME = "read_saved_output"
_DEFAULT_LIMIT = 12_000
_MAX_LIMIT = 30_000
_MAX_MATCHES = 40
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

READ_SAVED_OUTPUT_SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Read or search a large tool answer that was saved to a file. It takes the 'Full output saved "
        "to:' path of a <persisted-output> notice; read-only, and only that saved-answer folder. Give `file` (the "
        "path or its file name) and either `offset`/`limit` (characters) to read a part, or `pattern` "
        "to search it: each match comes with its line, its character offset and the line's text. "
        "The answer says how many characters you have now seen and how many remain."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "The saved file's path or name, as the notice gives it."},
            "offset": {"type": "integer", "description": "Character offset to start reading at (default 0)."},
            "limit": {"type": "integer", "description": f"Characters to read (default {_DEFAULT_LIMIT}, at most {_MAX_LIMIT})."},
            "pattern": {"type": "string", "description": "Search instead of reading: a regular expression "
                        "(case-insensitive); a plain word works too."},
        },
        "required": ["file"],
    },
}


def _spill_dir() -> Path:
    from tools.tool_result_storage import get_spillover_dir
    return Path(get_spillover_dir()).resolve()


def _resolve(file: str) -> Path | None:
    name = Path(str(file or "").strip()).name
    if not name or not _NAME_RE.fullmatch(name):
        return None
    spill = _spill_dir()
    path = (spill / name).resolve()
    if path.parent != spill or not path.is_file():
        return None
    return path


def read_saved_output(file: str, offset: int = 0, limit: int = _DEFAULT_LIMIT, pattern: str | None = None) -> str:
    path = _resolve(file)
    if path is None:
        return tool_error(f"No saved answer named {Path(str(file or '')).name!r} in this profile's saved-answer "
                          "folder. Use the exact path from the 'Full output saved to:' line; the file may also "
                          "have expired with its session.")
    text = path.read_text(encoding="utf-8", errors="replace")
    total = len(text)
    if pattern:
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            rx = re.compile(re.escape(pattern), re.IGNORECASE)
        matches, pos = [], 0
        for n, line in enumerate(text.splitlines(keepends=True), 1):
            if rx.search(line):
                if len(matches) < _MAX_MATCHES:
                    matches.append({"line": n, "char_offset": pos, "text": line.rstrip("\n")[:400]})
                else:
                    matches.append(None)
            pos += len(line)
        found = [m for m in matches if m is not None]
        return tool_result({
            "file": path.name, "total_chars": total, "pattern": pattern, "match_count": len(matches),
            "matches": found,
            "note": (f"{len(matches) - len(found)} more matches not shown; narrow the pattern." if len(matches) > len(found)
                     else "Every match is shown.") + " Read around a match with offset=char_offset.",
        })
    try:
        offset = max(0, int(offset or 0))
        limit = min(_MAX_LIMIT, max(1, int(limit or _DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return tool_error("offset and limit must be whole numbers of characters")
    part = text[offset:offset + limit]
    end = offset + len(part)
    return tool_result({
        "file": path.name, "total_chars": total, "offset": offset, "shown_chars": len(part),
        "next_offset": end if end < total else None, "remaining_after_this": total - end,
        "note": ("This is the end of the saved answer." if end >= total else
                 f"You have now seen characters {offset}-{end} of {total}. Do not state a list or a count from "
                 "this answer until you have read or searched the rest."),
        "text": part,
    })


registry.register(
    name=TOOL_NAME, toolset="saved_output", schema=READ_SAVED_OUTPUT_SCHEMA,
    handler=lambda args, **kw: read_saved_output(args.get("file", ""), args.get("offset", 0),
                                                 args.get("limit", _DEFAULT_LIMIT), args.get("pattern")),
    check_fn=lambda: True, emoji="📄", max_result_size_chars=40_000)
