"""decision-trace: iteration markers — ON-LOOP only (ETI matrix).

v0.2: the per-turn marker is replaced by loop suspicion. post_tool_call records a hash
of (tool_name + args); pre_llm_call injects ONLY when the last `loop_threshold` actions
are identical (the agent is repeating itself). The iteration counter still advances
(evidence for the trace file), but is not injected per turn.

Settings (plugins.entries.decision-trace.settings):
    enabled: true
    log_only: false
    state_dir: ~/.hermes/state/iteration-trace
    track_tool_calls: true
    loop_threshold: 3   # identical consecutive actions before injecting
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ctx = None
_DEFAULT_STATE_DIR = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")) / "state" / "iteration-trace"

# identity aliases now config-driven: plugin settings key `identity_aliases` (fallback = HERMES_HOME basename)


def _self_identity() -> str:
    home = os.path.realpath(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"))
    base = os.path.basename(home)
    aliases: dict[str, str] = {}
    try:
        _get = getattr(_ctx, "get_config", None)
        if callable(_get):
            _v = _get("identity_aliases", {})
            if isinstance(_v, dict):
                aliases = {str(k): str(v) for k, v in _v.items()}
    except Exception:
        pass
    return aliases.get(base, base)


def _settings() -> dict:
    """Hot-read settings subtree."""
    out = {"enabled": True, "log_only": False, "state_dir": str(_DEFAULT_STATE_DIR),
           "track_tool_calls": True, "loop_threshold": 3}
    get = getattr(_ctx, "get_config", None)
    if not callable(get):
        return out
    for key in ("enabled", "log_only", "state_dir", "track_tool_calls", "loop_threshold"):
        try:
            val = get(key, out[key])
            if val is not None:
                out[key] = val
        except Exception:
            pass
    return out


def _sid(kw: dict) -> str:
    return kw.get("session_id") or ""


def _trace_path(s: dict, sid: str) -> Path | None:
    if not sid:
        return None
    p = Path(s["state_dir"]) / f"{_self_identity()}--{sid}.json"
    if not p.exists():
        legacy = Path(s["state_dir"]) / f"{sid}.json"
        if legacy.exists():
            return legacy
    return p


def _load_trace(s: dict, sid: str) -> dict:
    """Load iteration trace for this session."""
    path = _trace_path(s, sid)
    if not path or not path.exists():
        return {"iteration": 0, "last_action": None, "history": []}
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("trace not a dict")
        data.setdefault("history", [])
        return data
    except Exception as exc:
        logger.warning("decision-trace: failed to load %s: %s", path, exc)
        return {"iteration": 0, "last_action": None, "history": []}


def _save_trace(s: dict, sid: str, trace: dict) -> None:
    """Save iteration trace."""
    path = _trace_path(s, sid)
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(trace, indent=2))
    except Exception as exc:
        logger.error("decision-trace: failed to save %s: %s", path, exc)


def _action_hash(tool_name: str, args: Any) -> str:
    try:
        blob = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        blob = str(args)
    return hashlib.sha1(f"{tool_name}:{blob}".encode()).hexdigest()[:12]


def pre_llm_call(**kw):
    """Increment iteration; inject ONLY on loop suspicion (identical recent actions)."""
    s = _settings()
    if not s["enabled"]:
        return {}
    sid = _sid(kw)
    trace = _load_trace(s, sid)
    iteration = trace.get("iteration", 0)

    # Counter advances every turn (evidence), injection is loop-gated.
    trace["iteration"] = iteration + 1
    _save_trace(s, sid, trace)

    history = trace.get("history") or []
    threshold = max(2, int(s.get("loop_threshold", 3)))
    recent = history[-threshold:]
    looped = len(recent) >= threshold and all(h == recent[0] for h in recent)
    if not looped:
        return {}

    last_action = trace.get("last_action") or recent[0]
    note = (f"[loop-suspected] Last {threshold} actions identical ({last_action}). "
            f"This step MUST differ: change tool, arguments, or approach — do not repeat.")

    if s["log_only"]:
        logger.info("decision-trace: would inject loop marker (log_only)")
    else:
        logger.debug("decision-trace: injected loop marker at iteration %d", iteration)

    return {"context": note}


def post_tool_call(**kw):
    """Record action hash for loop detection."""
    s = _settings()
    if not s["enabled"] or not s.get("track_tool_calls", True):
        return {}
    sid = _sid(kw)
    tool_name = kw.get("tool_name") or "unknown"
    h = _action_hash(tool_name, kw.get("args"))
    trace = _load_trace(s, sid)
    trace["last_action"] = tool_name
    history = trace.get("history") or []
    history.append(h)
    trace["history"] = history[-10:]  # bounded
    _save_trace(s, sid, trace)
    return {}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_tool_call", post_tool_call)