"""context-pinning: inject pinned session constraints into pre_llm_call context.

Roadmap phase 1 (ETI kernel-promotion). Reads `~/.hermes/state/pinned-constraints/<session>.json`,
injects as ephemeral turn context via pre_llm_call hook. Pinned constraints are owner-set rules
that must survive compaction (Governance Decay defense).

Settings (plugins.entries.context-pinning.settings):
    enabled: true
    log_only: false
    state_dir: ~/.hermes/state/pinned-constraints
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ctx = None
_DEFAULT_STATE_DIR = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")) / "state" / "pinned-constraints"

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
    out = {"enabled": True, "log_only": False, "state_dir": str(_DEFAULT_STATE_DIR)}
    get = getattr(_ctx, "get_config", None)
    if not callable(get):
        return out
    for key in ("enabled", "log_only", "state_dir"):
        try:
            val = get(key, out[key])
            if val is not None:
                out[key] = val
        except Exception:
            pass
    return out


def _sid(kw: dict) -> str:
    return kw.get("session_id") or ""


def _load_pinned(s: dict, sid: str) -> list[str]:
    """Load pinned constraints for this session."""
    if not sid:
        return []
    path = Path(s["state_dir"]) / f"{_self_identity()}--{sid}.json"
    if not path.exists():
        legacy = Path(s["state_dir"]) / f"{sid}.json"
        if legacy.exists():
            path = legacy
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        return [c for c in data.get("constraints", []) if isinstance(c, str)]
    except Exception as exc:
        logger.warning("context-pinning: failed to load %s: %s", path, exc)
        return []


def pre_llm_call(**kw):
    """Inject pinned constraints as ephemeral turn context."""
    s = _settings()
    if not s["enabled"]:
        return {}
    sid = _sid(kw)
    constraints = _load_pinned(s, sid)
    if not constraints:
        return {}

    lines = [f"- {c}" for c in constraints]
    note = "[pinned-constraints] Active session constraints:\n" + "\n".join(lines)

    if s["log_only"]:
        logger.info("context-pinning: would inject %d constraints (log_only)", len(constraints))
    else:
        logger.debug("context-pinning: injected %d constraints", len(constraints))

    return {"context": note}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", pre_llm_call)