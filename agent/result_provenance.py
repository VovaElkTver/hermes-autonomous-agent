"""Task 5b: structural provenance labels for second-order tool results.

delegate_task, execute_code and session_search hand the model results that may
carry externally sourced content: a subagent that read an injected web page, code
that fetched a URL, a session summary distilled from injected text. Without a
label such results reach the parent model looking like first-party output, and
the injection is laundered through a second level.

The label is a metadata field computed from harness observations — never parsed
from result text — so neither laundering (a child cannot make its summary look
"local" by writing text) nor forgery (an embedded header-like line is data) can
move it. Header format (one line, fixed field order, Z6 nonce discipline):

    [hermes-provenance producer=<delegate_task|execute_code|session_search> source=<csv|unknown> n=<nonce6>]

``producer`` names the tool whose result the model is reading; ``source`` names
the input source categories the harness observed (web, browser, mcp, files,
terminal, code, history, delegation). Missing observations ⇒ ``unknown`` —
absence of observations is never ``local``/``trusted``. No content, paths or
session ids appear in the header (categories only).

Flag: ``result_provenance.enabled`` (default False, fail-closed). OFF ⇒ every
seam is a zero-work passthrough: byte-identical output, no label field, no new
state records.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Optional

from agent.truncation_markers import current_nonce

PROVENANCE_PREFIX = "[hermes-provenance"
PRODUCERS = frozenset({"delegate_task", "execute_code", "session_search"})
UNKNOWN = "unknown"

# Tool name prefix -> observed source category. Deliberately coarse: the header
# carries categories, never paths/content/ids. Names outside this table (patch,
# write_file, skills, …) contribute nothing — a category the harness never
# observed is never claimed.
_CATEGORY_BY_PREFIX = (
    ("web_", "web"),
    ("browser_", "browser"),
    ("mcp_", "mcp"),
    ("read_file", "files"),
    ("search_files", "files"),
    ("terminal", "terminal"),
    ("execute_code", "code"),
    ("session_search", "history"),
    ("delegate_task", "delegation"),
)

_LABEL_RE = re.compile(
    r"\[hermes-provenance producer=(\w+) source=([\w,]+) n=([0-9a-f]{6})\]")


def enabled() -> bool:
    """``result_provenance.enabled`` — default OFF (inert), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("result_provenance") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable labeling
        return False


def render(producer: str, source: str, *, nonce: Optional[str] = None) -> str:
    """One label line; fixed field order producer, source, n."""
    return f"{PROVENANCE_PREFIX} producer={producer} source={source} n={nonce or current_nonce()}]"


def parse(text: str, *, nonce: Optional[str] = None) -> Optional[str]:
    """The source string iff *text* is exactly a label line carrying the expected
    nonce; None otherwise. Embedded or foreign-nonce text is data, never a label."""
    if not isinstance(text, str):
        return None
    m = _LABEL_RE.fullmatch(text.strip())
    if not m or m.group(1) not in PRODUCERS:
        return None
    if m.group(3) != (nonce or current_nonce()):
        return None
    return m.group(2)


def categorize_tool_names(names: Iterable[str]) -> str:
    """Observed source categories (sorted csv) for a set of tool names;
    ``unknown`` when nothing was observed — absence of observations is never a claim."""
    categories: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        for prefix, category in _CATEGORY_BY_PREFIX:
            if name.startswith(prefix):
                categories.add(category)
                break
    return ",".join(sorted(categories)) if categories else UNKNOWN


def label(producer: str, source: str) -> Optional[str]:
    """The label line, or None when the flag is OFF (seams then add nothing)."""
    return render(producer, source) if enabled() else None


def stamp_json_result(text: str, producer: str, source: str) -> str:
    """Add the label to a JSON-object result and re-serialize. OFF (or non-object
    JSON) passes through unchanged — byte-identical, zero work."""
    if not enabled():
        return text
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return text
    if not isinstance(payload, dict):
        return text
    payload["provenance"] = render(producer, source)
    return json.dumps(payload, ensure_ascii=False)