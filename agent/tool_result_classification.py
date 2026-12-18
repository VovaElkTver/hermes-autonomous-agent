"""Shared helpers for classifying tool result payloads."""

from __future__ import annotations

import json
import re
from typing import Any, Optional
from utils import safe_json_loads


FILE_MUTATING_TOOL_NAMES = frozenset({"write_file", "patch"})


# Tools whose interrupted/dangling execution is safe to discard because they
# cannot mutate either external state or Hermes session state. Unknown/plugin/
# MCP tools stay effect-capable by default.
NO_EFFECT_TOOL_NAMES = frozenset({
    "read_file", "search_files", "session_search", "skill_view", "skills_list",
    "web_extract", "web_search", "vision_analyze", "browser_snapshot",
    "browser_get_images", "browser_console", "read_terminal",
    # Tier L3 (TZ-tinyhumansai) coverage: lazy-catalog readers and the CCR blob
    # reader re-run cleanly after an interrupted turn — no external state involved.
    "tool_search", "tool_describe", "ccr_retrieve",
})


def tool_may_have_side_effect(tool_name: str) -> bool:
    return tool_name not in NO_EFFECT_TOOL_NAMES


# Set by a tool that REFUSED a call the harness judged redundant (repeated identical
# read/search). The body still carries ``"error"`` so the model reads it as a stop
# signal, but nothing failed: failure classifiers must not count it, or the cheap
# refusal feeds the streak that fires ``repeated_exact_failure_block``.
GUARDRAIL_REFUSAL_KEY = "guardrail_refusal"


def is_guardrail_refusal(result: Any) -> bool:
    """Return True when ``result`` (JSON string or parsed dict) is a harness refusal."""
    data = result
    if isinstance(result, str):
        try:
            data = json.loads(result.strip())
        except Exception:
            return False
    return isinstance(data, dict) and data.get(GUARDRAIL_REFUSAL_KEY) is True


# A quoted "error"/"failed" in a result's head marks it failed UNLESS it is a key whose value is
# empty: success payloads routinely carry ``"error": null`` per item (web_extract) or a
# ``"failed": 0`` count, and a bare substring test flagged every one of them.
_FAILURE_MARKER_RE = re.compile(
    r'"(?:error|failed)"(?!\s*:\s*(?:null|false|0|""|\[\]|\{\})\s*(?:[,}\]]|$))', re.IGNORECASE)


def has_failure_marker(result: str) -> bool:
    """Last-resort text test for a failed tool result: a non-empty ``"error"``/``"failed"``
    STARTING in the first 500 chars, or a body starting with ``Error``. The value is read past
    the cut, so an ``"error": null`` straddling char 500 is not mistaken for a truncated one."""
    head = result[:600]
    return any(m.start() < 500 for m in _FAILURE_MARKER_RE.finditer(head)) or result.startswith("Error")


# ``timeout`` is deliberately absent: process(wait) returns it for a still-running job.
_FAILED_STATUSES = frozenset({"failed", "error"})

_RATE_LIMIT_RE = re.compile(r"rate[\s_-]?limit|too many requests|\b429\b", re.IGNORECASE)
_RETRY_AFTER_KEYS = ("retry_after", "retryAfter", "retry_after_seconds", "retry_after_ms")


def is_rate_limited(result: Any) -> bool:
    """True when a FAILED result says the backend throttled the call (a ``retry_after`` field, a 429
    status, or rate-limit wording in its error). Only meaningful for results already judged failed:
    a successful page can mention rate limits in its content."""
    data = result
    if isinstance(result, str):
        try:
            data = json.loads(result.strip())
        except ValueError:
            return bool(_RATE_LIMIT_RE.search(result[:500]))
    if not isinstance(data, dict):
        return False
    if any(data.get(k) for k in _RETRY_AFTER_KEYS) or 429 in (data.get("status"), data.get("status_code"), data.get("code")):
        return True
    error = data.get("error")
    text = error.get("message") or error.get("code") if isinstance(error, dict) else error
    return isinstance(text, str) and bool(_RATE_LIMIT_RE.search(text))


def shape_failure_error(data: dict) -> str | None:
    """Error text when a JSON-object result failed by SHAPE rather than by its top-level
    ``error``: a ``status`` of failed/error, or a ``results`` batch where EVERY item carries an
    error (delegate_task with all children interrupted, a connector batch with every call
    refused). None for a clean or partial result. Top-level JSON objects skip the substring
    scan, so this is what keeps those failures counted."""
    if str(data.get("status", "")).lower() in _FAILED_STATUSES:
        return str(data.get("status"))
    items = data.get("results")
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
        return None
    errors = [i.get("error") for i in items]
    if not all(errors):
        return None
    first = errors[0]
    return str(first.get("message") or first) if isinstance(first, dict) else str(first)


def file_mutation_result_landed(tool_name: str, result: Any) -> bool:
    """Return True when a file mutation result proves the write landed."""
    if tool_name not in FILE_MUTATING_TOOL_NAMES or not isinstance(result, str):
        return False
    try:
        data = json.loads(result.strip())
    except Exception:
        return False
    if not isinstance(data, dict) or data.get("error"):
        return False
    if tool_name == "write_file":
        return "bytes_written" in data
    if tool_name == "patch":
        return data.get("success") is True
    return False


# Machine-readable error preamble: one compact JSON line the executor prepends to a failed
# tool result so the model reads the failure class in a single pass instead of parsing the
# body. ``retryable: false`` marks outcomes where an unchanged retry is structurally futile
# (harness blocks, non-consent); the hint tells the model what to change instead.
_TIMEOUT_HINT_RE = re.compile(r"timed out after", re.IGNORECASE)

# error_type -> (retryable, cause_hint, suggestion)
_ERROR_PREAMBLE_CLASSES: dict[str, tuple[bool, str, str]] = {
    "tool_blocked": (False, "the harness blocked the call", "do not retry; follow the block message"),
    "guardrail_block": (False, "harness guardrail policy blocked the call",
                        "do not retry unchanged; change strategy or explain the blocker"),
    "tool_scope_block": (False, "tool is outside this session's scope",
                         "tool_search for an in-scope tool instead"),
    "plugin_block": (False, "a plugin pre-hook blocked the call", "do not retry; follow the block message"),
    "suspected_pruned_tool_arguments": (False, "arguments carried a context-compression artifact",
                                        "recover the exact content from its durable source, then issue a complete new call"),
    "approval_denied": (False, "the user did not consent",
                        "do not retry or rephrase; wait for the user"),
    "rate_limit": (True, "the backend throttled the call",
                   "retry after the reported retry-after window, with fewer calls"),
    "tool_timeout": (True, "the call exceeded its execution deadline",
                     "split the work or retry only if it can finish in time"),
    "command_failed": (True, "the command exited non-zero", "read the output; fix the command before retrying"),
    "tool_error": (True, "the tool reported failure",
                   "read the error; rephrase arguments or change approach before retrying"),
}


def _unblocked_error_class(result: Any) -> str:
    """Class of a result the executor already judged failed: approval non-consent shape,
    backend throttle, synthesized timeout, non-zero command exit, else generic tool_error."""
    data = result if isinstance(result, dict) else safe_json_loads(result) if isinstance(result, str) else None
    if isinstance(data, dict):
        if data.get("approved") is False or data.get("user_consent") is False:
            return "approval_denied"
        if is_rate_limited(data):
            return "rate_limit"
        exit_code = data.get("exit_code")
        if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
            return "command_failed"
        return "tool_error"
    if isinstance(result, str) and _TIMEOUT_HINT_RE.search(result[:200]):
        return "tool_timeout"
    return "tool_error"


def error_preamble(result: Any, *, blocked: bool = False, block_error_type: Optional[str] = None) -> str:
    """One compact JSON line (error_type/retryable/cause_hint/suggestion) classifying a
    failed tool result. Blocked calls carry the block type recorded at block time; every
    other class comes from the payload helpers above — never a second failure theory."""
    if blocked:
        error_type = block_error_type or "tool_blocked"
    else:
        error_type = _unblocked_error_class(result)
    retryable, cause_hint, suggestion = _ERROR_PREAMBLE_CLASSES.get(
        error_type, _ERROR_PREAMBLE_CLASSES["tool_error"])
    return json.dumps({"error_type": error_type, "retryable": retryable,
                       "cause_hint": cause_hint, "suggestion": suggestion},
                      ensure_ascii=False, separators=(",", ":"))
