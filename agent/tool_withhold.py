"""Withhold-large-output gate (PLAN-jcode-changes-v1.md item 4).

Donor pattern (read, not copied):
  * ``jcode-tool-core/src/lib.rs:19`` — ``ACCEPT_LARGE_OUTPUT_KEY`` lives outside every
    tool schema (one more property is paid on every request); the refusal message names
    it instead.
  * ``jcode-app-core/src/tool/mod.rs:276`` — ``accepts_large_output`` accepts only a real
    JSON ``true`` or the string ``"true"`` (models routinely stringify booleans); ``1`` /
    ``"yes"`` / anything else counts as absent — spending the context window must take an
    unambiguous yes.
  * ``jcode-app-core/src/tool/mod.rs:287,300`` — ``OUTPUT_WITHHELD_MARKER`` prefix and the
    per-session ring of withheld calls (donor count 8): strict-schema providers can never
    send the undeclared key, so an immediate identical repeat is the fallback consent.
  * ``jcode-app-core/src/tool/withheld_identity.rs`` — the key is stripped from wire params
    before the request goes out.

The gate is a separate layer that runs BEFORE the result is inserted into the context:
existing truncation/persist (``tool_executor.py`` 100K/200K defaults) stays untouched.
Config: ``tools.withhold_large_output`` (``enabled`` default True, ``threshold_chars``
default 50_000). Any error falls back to the pre-gate behaviour (fail-open).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from typing import Any, Literal, TypedDict, Union

logger = logging.getLogger(__name__)

# The key is deliberately absent from every tool schema: one more property on every
# tool is paid on every request, while the refusal message that names it is only
# shown when it is relevant. (Donor: jcode-tool-core/src/lib.rs:16-19.)
ACCEPT_LARGE_OUTPUT_KEY = "accept_large_output"

# Leading text of the message that replaces a withheld result (donor mod.rs:287).
OUTPUT_WITHHELD_MARKER = "⚠️ OUTPUT WITHHELD"

# Withheld calls remembered per session (donor mod.rs:300: WITHHELD_CALLS_PER_SESSION=8).
WITHHELD_CALLS_PER_SESSION = 8

# Bound on remembered sessions so abandoned ones cannot grow the map without limit
# (donor remember_withheld_call: clear at 4096 entries).
_MAX_SESSIONS = 4096

DEFAULT_THRESHOLD_CHARS = 50_000

# ── typed result content (donor jcode-provider-anthropic/src/lib.rs:851-874) ──


class TextBlock(TypedDict):
    kind: Literal["text"]
    text: str


class ImageBlock(TypedDict):
    kind: Literal["image"]
    source: dict[str, Any]  # {"type": "base64", "media_type": ..., "data": ...}


class ToolReferenceBlock(TypedDict):
    kind: Literal["tool_reference"]
    tool_name: str


ToolResultContentBlock = TextBlock | ImageBlock | ToolReferenceBlock
ToolResultContent = str | list[ToolResultContentBlock]


# ── config ──────────────────────────────────────────────────────────────────


def _cfg() -> dict:
    try:
        from hermes_cli.config import load_config_readonly as _load
        data = _load() or {}
        block = data.get("tools")
        value = block.get("withhold_large_output") if isinstance(block, dict) else None
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def enabled() -> bool:
    return bool(_cfg().get("enabled", True))


def threshold_chars() -> int:
    raw = _cfg().get("threshold_chars", DEFAULT_THRESHOLD_CHARS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD_CHARS
    return value if value > 0 else DEFAULT_THRESHOLD_CHARS


# ── donor strict-bool acceptance rule ───────────────────────────────────────


def accepts_large_output(args: Any) -> bool:
    """True only for a real JSON ``true`` or the string ``"true"`` (case-insensitive,
    trimmed — models routinely stringify booleans). ``1``, ``"yes"``, ``None`` and
    everything else count as absent. Read straight off raw args: no tool declares the
    key, so every tool honors the flag without typed-args plumbing."""
    if not isinstance(args, dict):
        return False
    value = args.get(ACCEPT_LARGE_OUTPUT_KEY)
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


# ── repeat-call identity (donor withheld_identity.rs) ───────────────────────

# Keys excluded from the identity: the flag itself (its presence must not change
# identity, or the repeat-with-flag trick would mint a new key) and ``intent``
# (a freely reworded display label, not part of call identity).
_IDENTITY_EXCLUDED_KEYS = frozenset({ACCEPT_LARGE_OUTPUT_KEY, "intent"})


def withheld_call_key(tool_name: str, args: Any) -> str:
    """Stable identity of one call: tool name + args minus the excluded keys.

    Canonical JSON serialization keeps the key order-independent; nested nulls and
    metadata remain identity-bearing (donor: only the top level is filtered)."""
    if isinstance(args, dict):
        filtered = {k: v for k, v in args.items() if k not in _IDENTITY_EXCLUDED_KEYS}
        try:
            serialized = json.dumps(filtered, sort_keys=True, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            serialized = repr(filtered)
    else:
        serialized = repr(args)
    digest = hashlib.sha256(f"{tool_name}\x00{serialized}".encode("utf-8", errors="replace")).hexdigest()
    return digest[:16]


class _WithheldRing:
    """Per-session ring of recently withheld calls (donor: WITHHELD_CALLS ring).

    ``remember`` appends (dropping a re-remembered key, FIFO-evicting past the
    donor count); ``take`` consumes one entry — each refusal buys exactly one
    accepted repeat."""

    def __init__(self, per_session: int = WITHHELD_CALLS_PER_SESSION) -> None:
        self._per_session = per_session
        self._lock = threading.Lock()
        self._calls: dict[str, list[str]] = {}

    def remember(self, session_id: str, key: str) -> None:
        with self._lock:
            if len(self._calls) >= _MAX_SESSIONS and session_id not in self._calls:
                self._calls.clear()
            keys = self._calls.setdefault(session_id, [])
            if key in keys:
                keys.remove(key)
            if len(keys) >= self._per_session:
                keys.pop(0)
            keys.append(key)

    def take(self, session_id: str, key: str) -> bool:
        with self._lock:
            keys = self._calls.get(session_id)
            if not keys or key not in keys:
                return False
            keys.remove(key)
            if not keys:
                self._calls.pop(session_id, None)
            return True


_withheld_ring = _WithheldRing()


def remember_withheld_call(session_id: str, key: str) -> None:
    _withheld_ring.remember(session_id, key)


def take_repeated_withheld_call(session_id: str, key: str) -> bool:
    return _withheld_ring.take(session_id, key)


# ── wire strip (donor withheld_identity.rs: strip before the request goes out) ──


def strip_accept_large_output(value: Any) -> Any:
    """Return ``value`` with ``accept_large_output`` removed — copies, never mutates
    (the transcript keeps the original). Handles the three shapes that reach the wire:
    plain tool args (dict), an OpenAI-format tool_call dict, and an Anthropic wire
    tool_use dict."""
    if not isinstance(value, dict):
        return value
    # Anthropic tool_use: the key lives in ``input``.
    if isinstance(value.get("input"), dict) and ACCEPT_LARGE_OUTPUT_KEY in value["input"]:
        return {**value, "input": {k: v for k, v in value["input"].items() if k != ACCEPT_LARGE_OUTPUT_KEY}}
    # OpenAI tool_call: the key lives in ``function.arguments`` (JSON string or dict).
    if isinstance(value.get("function"), dict):
        fn = value["function"]
        arguments = fn.get("arguments")
        if isinstance(arguments, str) and ACCEPT_LARGE_OUTPUT_KEY in arguments:
            try:
                parsed = json.loads(arguments)
            except (json.JSONDecodeError, ValueError):
                parsed = None
            if isinstance(parsed, dict) and ACCEPT_LARGE_OUTPUT_KEY in parsed:
                stripped = {k: v for k, v in parsed.items() if k != ACCEPT_LARGE_OUTPUT_KEY}
                new_fn = dict(fn)
                new_fn["arguments"] = json.dumps(stripped, separators=(",", ":"), default=str)
                return {**value, "function": new_fn}
        if isinstance(arguments, dict) and ACCEPT_LARGE_OUTPUT_KEY in arguments:
            new_fn = dict(fn)
            new_fn["arguments"] = {k: v for k, v in arguments.items() if k != ACCEPT_LARGE_OUTPUT_KEY}
            return {**value, "function": new_fn}
    # Plain args dict.
    if ACCEPT_LARGE_OUTPUT_KEY in value:
        return {k: v for k, v in value.items() if k != ACCEPT_LARGE_OUTPUT_KEY}
    return value


def strip_accept_key_from_tool_inputs(blocks: Any) -> list:
    """Strip the key from every ``tool_use`` block's ``input`` in a converted request."""
    if not isinstance(blocks, list):
        return blocks or []
    out = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("input"), dict) \
                and ACCEPT_LARGE_OUTPUT_KEY in block["input"]:
            block = {**block, "input": {k: v for k, v in block["input"].items() if k != ACCEPT_LARGE_OUTPUT_KEY}}
        out.append(block)
    return out


def ensure_no_accept_key_in_schema(tools: Any) -> bool:
    """Token-cost invariant: no tool schema may declare the key (donor lib.rs:16-19).
    True when clean — used by tests and as a guard rail, never a mutator."""
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        schema = tool.get("input_schema") or (tool.get("function") or {}).get("parameters")
        properties = (schema or {}).get("properties") if isinstance(schema, dict) else None
        if isinstance(properties, dict) and ACCEPT_LARGE_OUTPUT_KEY in properties:
            return False
    return True


# ── the gate ────────────────────────────────────────────────────────────────


def _refusal_message(output_chars: int, tool_name: str = "") -> str:
    """Marker + the two opt-ins named in the message itself (donor oversized_output_refusal:
    the key is not in any schema, so the refusal message is where the model learns it)."""
    from agent.truncation_markers import render as _render, unified_enabled as _unified
    if _unified():
        # ON: the marker IS the whole message (design: withheld = marker only); the via
        # carries the consent contract (repeat the same call with the accept key).
        return _render("withheld", total=output_chars,
                       via=f"repeat:{tool_name}+{ACCEPT_LARGE_OUTPUT_KEY}", more=False)
    return (
        f"{OUTPUT_WITHHELD_MARKER}: this result is {output_chars:,} characters, above the "
        f"{threshold_chars():,}-character withhold threshold, so it was not returned. "
        f"Nothing was added to the context except this message.\n\n"
        f"Narrow the request first: add or tighten `path`, `glob`, or `type`, use "
        f"`max_files`/`max_regions`, or read a specific line range. A targeted query is "
        f"almost always the better answer than a truncated dump.\n\n"
        f"If you genuinely need this output and accept the token cost, repeat the same "
        f'call unchanged as your next call (or add "{ACCEPT_LARGE_OUTPUT_KEY}": true to '
        f"its arguments). That returns the full output and spends it from this session's "
        f"context."
    )


def _is_marker_text(value: Any) -> bool:
    if isinstance(value, str) and value.startswith(OUTPUT_WITHHELD_MARKER):
        return True
    if not isinstance(value, str):
        return False
    from agent.truncation_markers import MARKER_PREFIX, looks_like_marker, unified_enabled
    return unified_enabled() and MARKER_PREFIX in value and looks_like_marker(value)


def text_view(content: ToolResultContent) -> str:
    """Plain-text view of a withheld result (logging, token_estimate)."""
    if isinstance(content, str):
        return content
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("kind") == "text"]
    return "\n".join(parts)


def token_estimate(content: ToolResultContent) -> int:
    """Coarse token estimate (≈4 chars/token, the repo's CHARS_PER_TOKEN convention)."""
    return max(1, len(text_view(content)) // 4)


def maybe_withhold(agent, tool_name: str, args: Any, result: Any, *, is_error: bool = False) -> Any:
    """Return ``result`` unchanged, or the refusal marker text when the result is
    withheld. The gate runs BEFORE the result is inserted into the context; existing
    truncation/persist stays downstream. Fail-open: any error returns ``result``.

    Consent paths (donor order): explicit ``accept_large_output`` flag (strict bool /
    "true") OR an identical repeat of a call withheld earlier this session. The repeat
    slot is consumed on use, and each refusal records its call for exactly one such
    repeat."""
    try:
        if not enabled() or is_error or _is_marker_text(result):
            return result
        if not isinstance(result, str) or len(result) <= threshold_chars():
            return result
        session_id = str(getattr(agent, "session_id", "") or "")
        key = withheld_call_key(tool_name, args)
        if accepts_large_output(args) or take_repeated_withheld_call(session_id, key):
            return result
        remember_withheld_call(session_id, key)
        logger.info(
            "withheld oversized tool result: %s (%d chars > %d threshold)",
            tool_name, len(result), threshold_chars(),
        )
        return _refusal_message(len(result), tool_name)
    except Exception as exc:  # fail-open: a broken gate must never break the tool path
        logger.debug("withhold gate skipped for %s: %s", tool_name, exc)
        return result