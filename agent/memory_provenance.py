"""Task 8b: structural provenance labels for built-in memory entries (MEMORY.md/USER.md).

Contract (tests/agent/test_memory_provenance.py):
- Flag ``memory_provenance.enabled`` default OFF (INERT), fail-closed: every seam is a
  zero-work passthrough — store files byte-identical, no label lines, no metadata fields.
- ON: each entry is ``"[hermes-memory origin=<o> by=<c>]\\n<body>"``. The parser is a
  byte-exact first-line pin (:data:`LABEL_RE`): case, zero-width chars, soft hyphens and
  multiline near-misses are inert content, never a label. Writes neutralize the ASCII
  token inside content (:func:`neutralize_label_token`, P6), so the only byte-exact
  labels in a store are harness-rendered.
- Trust rank: user_explicit(2) > agent_inferred(1) > external_derived(0); ``unknown``
  (unreviewed legacy) is the conservative floor that wins any merge. Every merge takes
  the MINIMUM — no operation raises trust (P4/P7).
- ``user_explicit`` / ``by=user`` is written ONLY by the interactive human channel
  (P1/P3: ``hermes memory trust promote`` behind a TTY gate + confirmation). Tool and
  agent paths can never write it.
- External window (P2): harness-observed external tool results (baseline/З5 untrusted
  wrap, З5b label with a known source, delegate tool_trace with a non-unknown category)
  open ``agent._memory_external_window``; new content resolves external_derived until
  the next HUMAN message clears the window (:func:`clear_external_window`).
- Labels are charged to the char budget (P5) — the store accounts full entry strings.
"""
from __future__ import annotations

import contextvars
import re
import sys
from typing import Any, Optional

PROVENANCE_PREFIX = "[hermes-memory"
ORIGINS = ("user_explicit", "agent_inferred", "external_derived", "unknown")
# Writer domain (what a live write can attribute itself to); "user"/"unrecorded" are
# label-only values written by the human channel and by the unlabeled-legacy parser.
WRITER_DOMAIN = ("assistant_tool", "background_review", "curator", "side_question")
CREATED_BY_DOMAIN = WRITER_DOMAIN + ("user", "unrecorded")
_ORIGIN_RANK = {"user_explicit": 2, "agent_inferred": 1, "external_derived": 0, "unknown": 0}

LABEL_RE = re.compile(
    r"^\[hermes-memory origin=(user_explicit|agent_inferred|external_derived|unknown)"
    r" by=(assistant_tool|background_review|curator|side_question|user|unrecorded)\]$")


def enabled() -> bool:
    """``memory_provenance.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("memory_provenance") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently ENABLE provenance tracking; default OFF is the safe state
        return False


def render_label(origin: str, created_by: str) -> str:
    if origin not in ORIGINS or created_by not in CREATED_BY_DOMAIN:
        raise ValueError(f"invalid provenance label: origin={origin!r} by={created_by!r}")
    return f"{PROVENANCE_PREFIX} origin={origin} by={created_by}]"


def split_entry(entry: Any) -> tuple[str, str, str]:
    """``(origin, created_by, body)``. The label must be the exact first line (LABEL_RE);
    anything else — missing, malformed, off-first-line — parses as unlabeled content."""
    if not isinstance(entry, str):
        return "unknown", "unrecorded", entry
    first, sep, rest = entry.partition("\n")
    if sep and (m := LABEL_RE.match(first)):
        return m.group(1), m.group(2), rest
    return "unknown", "unrecorded", entry


def min_origin(*origins: str) -> str:
    """Minimum trust of the constituents; unknown (unreviewed legacy) is the floor."""
    if not origins:
        return "unknown"
    if "unknown" in origins:
        return "unknown"
    return min(origins, key=lambda o: _ORIGIN_RANK[o])


# ── P6: label forgery is inert ─────────────────────────────────────────────
# The parser accepts ONE byte-exact first-line shape, so case/zero-width/soft-hyphen/
# multiline near-misses never parse. What they cannot do is ride in as content that a
# LATER byte-exact write could complete: every write neutralizes the token itself (soft
# hyphen + zero-width runners removed), so no byte-exact forged label ever enters the
# store from model content. Pattern modeled on tool_dispatch_helpers._neutralize_delimiters.

_ZW = "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_LABEL_TOKEN_RE = re.compile(
    r"\[" + f"[{_ZW}]" + r"*hermes" + f"[{_ZW}]" + r"*[" + re.escape(_DASHES) + r"]"
    + f"[{_ZW}]" + r"*memory",
    re.IGNORECASE)


def neutralize_label_token(text: str) -> str:
    """Defang ``[hermes-memory`` tokens inside written content: soft hyphen replaces the
    hyphen, zero-width runners are dropped — readable, non-matching, unparseable."""
    def _sub(m: re.Match) -> str:
        core = re.sub(f"[{_ZW}]", "", m.group(0))
        for d in _DASHES:
            core = core.replace(d, "\u2011")
        return core
    return _LABEL_TOKEN_RE.sub(_sub, text)


# ── P2: external window ────────────────────────────────────────────────────

_PROV_LABEL_RE = re.compile(r"\[hermes-provenance producer=\w+ source=([\w,]+) n=[0-9a-f]{6}\]")
_TOOL_NAME_RE = re.compile(r'"tool"\s*:\s*"(\w+)"')


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(item["text"] for item in content
                         if isinstance(item, dict) and isinstance(item.get("text"), str))
    return ""


def has_external_marker(content: Any) -> bool:
    """Structural external signals in a tool result — harness-written structure only,
    never prose meaning: baseline/З5 untrusted wrap, З5b label with a known source,
    delegate tool_trace with a non-unknown category."""
    text = _result_text(content)
    if not text:
        return False
    if "<untrusted_tool_result" in text:
        return True
    if (m := _PROV_LABEL_RE.search(text)) and m.group(1) != "unknown":
        return True
    if '"tool_trace"' in text:
        from agent.result_provenance import categorize_tool_names
        if categorize_tool_names(_TOOL_NAME_RE.findall(text)) != "unknown":
            return True
    return False


_turn_agent: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "memory_provenance_turn_agent", default=None)


def bind_turn_agent(agent: Any) -> None:
    """Bind the turn agent for :func:`note_external_signal` (turn start seam)."""
    _turn_agent.set(agent)


def note_external_signal(content: Any) -> None:
    """Mark the bound turn agent's external window on a structural external signal.
    Zero-work when the flag is OFF or no agent is bound; doubt marks the window
    (P2: when in doubt, external_derived)."""
    if not enabled():
        return
    agent = _turn_agent.get()
    if agent is None:
        return
    try:
        if has_external_marker(content):
            agent._memory_external_window = True
    except Exception:  # health: allow BLE001 -- P2 fail-closed: an error while marking the external window must itself mark the window (doubt ⇒ external)
        agent._memory_external_window = True  # P2: doubt ⇒ external (fail-closed)


def clear_external_window(agent: Any, turn_author: Optional[dict]) -> None:
    """P2: the window survives bot-to-bot chains; a HUMAN message clears it."""
    if isinstance(turn_author, dict) and turn_author.get("is_bot"):
        return
    try:
        agent._memory_external_window = False
    except Exception:  # health: allow BLE001 -- defensive: a bound object that refuses the attribute must never crash the turn seam
        return


class MemoryProvenance:
    """Store hook (wired only when the flag is ON): resolves origin/created_by for
    every write. ``new_content_origin`` reads the external window; ``created_by`` the
    write-origin attribute the turn/fork set (assistant_tool default)."""

    def __init__(self, agent: Any):
        self._agent = agent

    def new_content_origin(self) -> str:
        try:
            if getattr(self._agent, "_memory_external_window", False):
                return "external_derived"
            return "agent_inferred"
        except Exception:  # health: allow BLE001 -- fail-closed: an unreadable window attribute resolves to external (P2 doubt ⇒ external)
            return "external_derived"  # P2: doubt ⇒ external (fail-closed)

    def created_by(self) -> str:
        try:
            by = getattr(self._agent, "_memory_write_origin", "") or "assistant_tool"
        except Exception:  # health: allow BLE001 -- fail-closed: an unreadable write-origin attribute resolves to the default writer domain
            by = "assistant_tool"
        return by if by in WRITER_DOMAIN else "assistant_tool"


def store_provenance_hook(agent: Any) -> Any:
    """MemoryStore hook factory: ``None`` when the flag is OFF — the legacy byte-identical
    path. Fail-closed: an error while wiring the hook never breaks agent init."""
    try:
        return MemoryProvenance(agent) if enabled() else None
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: provenance wiring must never break agent init; None keeps the legacy path
        return None


# ── P1/P3: the human review channel ────────────────────────────────────────

def list_unreviewed(target: str) -> list[dict[str, Any]]:
    """Unlabeled (legacy) entries — index + truncated body: the human review queue."""
    from tools.memory_tool_store import MemoryStore
    path = MemoryStore._path_for(target)
    with MemoryStore._file_lock(path):
        entries = MemoryStore._read_file(path)
    rows: list[dict[str, Any]] = []
    for i, e in enumerate(entries):
        origin, _, body = split_entry(e)
        if origin == "unknown":
            rows.append({"index": i, "label": "unlabeled", "body": body[:120]})
    return rows


def promote_entries(target: str, match: str, *, caller_tty: Optional[bool] = None) -> dict[str, Any]:
    """P1 gate: ``user_explicit`` is written ONLY from an interactive human terminal.
    Matches by body substring (the body space the store matcher uses); relabels every
    match. Refuses without a TTY — agent/tool contexts are never interactive."""
    if not enabled():
        return {"success": False, "promoted": 0, "error": "memory_provenance.enabled is OFF"}
    tty = sys.stdin.isatty() if caller_tty is None else caller_tty
    if not tty:
        return {"success": False, "promoted": 0,
                "error": "promotion requires an interactive human terminal (agent/tool writes can never promote)"}
    from tools.memory_tool_store import MemoryStore
    path = MemoryStore._path_for(target)
    with MemoryStore._file_lock(path):
        raw, read_ok = MemoryStore._read_raw_checked(path)
        if not read_ok:
            return {"success": False, "promoted": 0, "error": "memory file unreadable"}
        entries = MemoryStore._parse_entries(raw)
        out, promoted = [], 0
        for e in entries:
            _, _, body = split_entry(e)
            if match in body:
                out.append(render_label("user_explicit", "user") + "\n" + body)
                promoted += 1
            else:
                out.append(e)
        if promoted:
            MemoryStore._write_file(path, out)
    return {"success": True, "promoted": promoted}