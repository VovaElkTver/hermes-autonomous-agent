"""progress-reminder: open-questions injection — ON-EVENT (ETI matrix).

v0.2: the per-turn (always) injection is MUTED by default (every_turn=false).
Open questions are injected on events:
  - pre_verify: agent edited code, about to verify/finish -> questions + alternatives
  - (gates/agency are handled by the gate-injection plugin, not here)

Settings (plugins.entries.progress-reminder.settings):
    enabled: true
    log_only: false
    state_dir: ~/.hermes/state/open-questions
    max_questions: 10
    every_turn: false   # legacy always-mode; keep false unless explicitly debugging
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ctx = None
_DEFAULT_STATE_DIR = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")) / "state" / "open-questions"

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
    out = {"enabled": True, "log_only": False, "state_dir": str(_DEFAULT_STATE_DIR),
           "max_questions": 10, "every_turn": False}
    get = getattr(_ctx, "get_config", None)
    if not callable(get):
        return out
    for key, default in list(out.items()):
        try:
            val = get(key, default)
            if val is not None:
                out[key] = val
        except Exception:
            pass
    return out


def _sid(kw: dict) -> str:
    return kw.get("session_id") or ""


def _load_questions(s: dict, sid: str) -> list[str]:
    if not sid:
        return []
    path = Path(s["state_dir"]) / f"{_self_identity()}--{sid}.md"
    if not path.exists():
        legacy = Path(s["state_dir"]) / f"{sid}.md"
        if legacy.exists():
            path = legacy
    if not path.exists():
        return []
    try:
        lines = path.read_text().splitlines()
        questions = [line[2:].strip() for line in lines if line.startswith("- ")]
        return questions[: s["max_questions"]]
    except Exception as exc:
        logger.warning("progress-reminder: failed to load %s: %s", path, exc)
        return []


def _questions_note(s: dict, sid: str) -> str:
    questions = _load_questions(s, sid)
    if not questions:
        return ""
    return "[open-questions] Unresolved questions this session:\n" + "\n".join(f"- {q}" for q in questions)


def _pre_llm_call(**kw):
    """Legacy always-mode; muted by default (every_turn=false)."""
    s = _settings()
    if not s["enabled"] or not s.get("every_turn", False):
        return {}
    note = _questions_note(s, _sid(kw))
    if not note:
        return {}
    if s["log_only"]:
        logger.info("progress-reminder: would inject questions (log_only)")
    return {"context": note}


def _pre_verify(**kw):
    """Before verify/finish after code edits: open questions + alternatives.

    Self-throttle: nudge only on the first verify attempt (attempt=*** — the fork's
    turn_stop_gates retries pre_verify on later attempts; a question nudge must not
    loop the turn.
    """
    s = _settings()
    if not s["enabled"]:
        return None
    try:
        attempt = int(kw.get("attempt") or 0)
    except (TypeError, ValueError):
        attempt = 0
    if attempt > 0:
        return None  # throttled: one nudge per turn
    note = _questions_note(s, _sid(kw))
    if not note:
        return None
    return {"action": "continue",
            "message": "[pre-verify] Before finishing, check open items:\n" + note}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", _pre_llm_call)
    ctx.register_hook("pre_verify", _pre_verify)