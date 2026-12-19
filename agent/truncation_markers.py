"""Unified truncation marker (task 6b): one self-describing last line replacing the
per-path footer/marker forms when ``tool_markers.unified`` is ON.

OFF (default): every mint site keeps its legacy formatter byte-for-byte. ON: the 11
truncation paths emit ``[hermes-trunc kind=… shown=… total=… via=… more=… n=…]`` as the
last line of the result text (JSON-envelope paths: the marker replaces the note field's
text, sibling fields follow — positional invariant is asserted at field-text level).
Legacy formats are permanent: old history/state.db rows are never rewritten and both
formats stay readable, so every legacy consumer (``extract_persisted_path``, guardrails
via it, CCR idempotency, withhold marker detection, spillover prune/ownership regexes)
gets a unified-parse fallback IN ADDITION to its legacy check.

Authenticity: markers carry a per-process nonce (``n=``). Foreign content cannot forge a
valid marker (``parse`` rejects a foreign nonce even in footer position). The model
itself CANNOT distinguish a genuine marker from a well-formed forgery — the real
defenses are the untrusted-content wrap and that ``read_file`` on a forged path is just
an ordinary tool call; the nonce only raises the cost of casual forgery.

Never raises into the tool pipeline: every entry point degrades to passthrough/None.
"""
from __future__ import annotations

import os
import re
import secrets
from typing import Any, NamedTuple

KINDS = frozenset({"ccr", "file", "budget", "withheld", "elided"})
MARKER_PREFIX = "[hermes-trunc"

# via=read_file:<path> must point into a known cache root. The lexical segment form covers
# container shapes (~/.hermes/cache/…, /root/.hermes/cache/… that don't exist on this host);
# the realpath form covers local roots (no `..`, no symlinks).
_ROOT_SEGMENT_RE = re.compile(
    r"(?:^|[/\\])(?:cache[/\\](?:spillover|web|delegation|ccr|exec|terminal-output)"
    r"|hermes-results|hermes_kernel_[^/\\]+)(?:[/\\]|$)")

_MARKER_SHAPE_RE = re.compile(
    r"^\[hermes-trunc kind=(ccr|file|budget|withheld|elided)"
    r"(?: shown=(\S+))?"
    r"(?: total=(\d+))?"
    r'(?: via=("(?:\\.|[^"\\])*"|\S+))?'
    r"(?: more=([01]))?"
    r" n=([0-9a-f]{6})\]$")


class TruncationMarker(NamedTuple):
    kind: str
    shown: str | None
    total: int | None
    via: str | None
    more: bool | None


_nonce: str | None = None


def current_nonce() -> str:
    """Per-process nonce, lazily created and stable for the process lifetime (a marker
    in history stays parseable by the same process; a restart rotates it)."""
    global _nonce
    if _nonce is None:
        _nonce = secrets.token_hex(3)
    return _nonce


def _quote_via(via: str) -> str:
    """Quote when the value contains whitespace/quote/backslash/`]` (anything that would
    break the space-separated shape or the closing bracket); bare otherwise."""
    if any(c in via for c in ' \t\r\n"\\]'):
        return '"' + via.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return via


def render(kind: str, *, shown: int | str | None = None, total: int | None = None,
           via: str | None = None, more: bool | None = None,
           nonce: str | None = None) -> str:
    """One marker line. Fixed field order (kind shown total via more n); unknown fields
    are omitted. ``shown`` is a char count or an ``H+T`` window; ``via`` is a bare value
    (whitespace-free) or a quoted value."""
    if kind not in KINDS:
        raise ValueError(f"unknown truncation kind: {kind!r}")
    parts = [f"kind={kind}"]
    if shown is not None:
        parts.append(f"shown={shown}")
    if total is not None:
        parts.append(f"total={int(total)}")
    if via is not None:
        parts.append(f"via={_quote_via(str(via))}")
    if more is not None:
        parts.append("more=" + ("1" if more else "0"))
    parts.append(f"n={nonce if nonce is not None else current_nonce()}")
    return MARKER_PREFIX + " " + " ".join(parts) + "]"


def looks_like_marker(content: Any) -> bool:
    """Shape-only footer check (nonce NOT verified): last line is a well-formed
    truncation marker. For idempotency gates, where even a forged marker must suppress
    re-processing."""
    if not isinstance(content, str) or not content:
        return False
    return _MARKER_SHAPE_RE.match(content.splitlines()[-1].strip()) is not None


def _unquote_via(via: str) -> str:
    if len(via) >= 2 and via.startswith('"') and via.endswith('"'):
        body = via[1:-1]
        out: list[str] = []
        i = 0
        while i < len(body):
            if body[i] == "\\" and i + 1 < len(body):
                out.append(body[i + 1])
                i += 2
            else:
                out.append(body[i])
                i += 1
        return "".join(out)
    return via


def _is_cache_rooted(path: str) -> bool:
    if not path:
        return False
    # Normalize FIRST: `..` collapses before any check, so an escape cannot hide behind
    # a cache segment in the raw string.
    norm = os.path.normpath(os.path.expanduser(path))
    real = os.path.realpath(norm)
    try:
        from hermes_constants import get_hermes_home
        home = str(get_hermes_home() or "")
    except Exception:  # health: allow BLE001 -- unresolvable hermes home falls back to the default path; the marker check must never break a tool path
        home = os.path.expanduser("~/.hermes")  # health: allow HX001 -- last-resort fallback only when get_hermes_home is unimportable
    roots = [os.path.join(home, *sub.split("/")) for sub in
             ("cache/spillover", "cache/web", "cache/delegation", "cache/ccr",
              "cache/exec", "cache/terminal-output")]
    import tempfile
    roots.append(os.path.join(tempfile.gettempdir(), "hermes-results"))
    for root in roots:
        rroot = os.path.realpath(root)
        if real == rroot or real.startswith(rroot + os.sep):
            return True
    # Container shapes (paths that don't exist on this host): lexical segment match on
    # the normalized path.
    return bool(_ROOT_SEGMENT_RE.search(norm))


def parse(content: Any, *, nonce: str | None = None) -> TruncationMarker | None:
    """Footer-position unified marker parse. Last line ONLY; foreign nonce → None
    (content is not a marker); ``via=read_file:`` on kind file/budget pointing outside a
    cache root → None. Everything else — including legacy markers — is None: those keep
    their own parsers."""
    if not isinstance(content, str) or not content:
        return None
    m = _MARKER_SHAPE_RE.match(content.splitlines()[-1].strip())
    if not m:
        return None
    if m.group(6) != (nonce if nonce is not None else current_nonce()):
        return None
    kind = m.group(1)
    via = _unquote_via(m.group(4)) if m.group(4) else None
    if kind in ("file", "budget") and via is not None and via.startswith("read_file:"):
        if not _is_cache_rooted(via[len("read_file:"):]):
            return None
    return TruncationMarker(
        kind=kind,
        shown=m.group(2),
        total=int(m.group(3)) if m.group(3) is not None else None,
        via=via,
        more=(m.group(5) == "1") if m.group(5) is not None else None,
    )


def unified_enabled() -> bool:
    """The ``tool_markers.unified`` flag. Fail-open False: any config trouble keeps the
    legacy format (the flag only changes how NEW markers are written; it never rewrites
    history)."""
    try:
        from hermes_cli.config import load_config_readonly as _load
        data = _load() or {}
        block = data.get("tool_markers")
        return bool(block.get("unified")) if isinstance(block, dict) else False
    except Exception:  # health: allow BLE001 -- fail-open False: config trouble keeps the flag OFF (old behavior)
        return False