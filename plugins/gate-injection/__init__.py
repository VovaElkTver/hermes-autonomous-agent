"""gate-injection: inject context when a gate blocks a tool call, or agency decisions pend.

Roadmap phase 1 (ETI kernel-promotion). Events:
  - post_tool_call status="blocked" (tool_scope_block / plugin_block / guardrail_block /
    suspected_pruned_tool_arguments) -> one-shot flag; next pre_llm_call injects a
    discriminator text by error_type. Cooldown: min_inject_gap_s per (session, msg hash).
  - agency pending decisions (tool_requests + positions, status='pending') -> polled
    read-only from agency-state.db, cached agency_poll_s seconds, fail-open (timeout 0.5s).

Human slash-confirm (gateway-level) has NO tool-call signal in the fork — that is a
kernel-promotion candidate, not covered here.

Settings (plugins.entries.gate-injection.settings):
    enabled: true
    log_only: false
    state_dir: ~/.hermes/state/gate-injection
    agency_db: ""            # path to agency-state.db (empty = skip agency poll)
    agency_poll_s: 60        # min seconds between agency DB reads
    agency_owner_filter: ""  # registered_by value; empty = count all pending (shared ledger)
    min_inject_gap_s: 60     # cooldown per (session, message hash)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ctx = None
_DEFAULT_STATE_DIR = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")) / "state" / "gate-injection"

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


def _default_agency_db() -> str:
    """Auto-detect agency-state.db from HERMES_HOME (env, else ~/.hermes)."""
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    p = Path(home) / "agency-state.db"
    return str(p) if p.exists() else ""


_agency_cache: dict[str, Any] = {"ts": 0.0, "n": 0}
_agency_last_noted: dict[str, int] = {}  # sid -> last pending count noted (edge trigger)
_inject_log: dict[str, float] = {}  # "sid:hash" -> ts

# error_type -> discriminator text (what the agent should do about the block)
_DISCRIMINATORS = {
    "tool_scope_block": "[gate-blocked: scope] The tool/scope policy blocked this call. "
                        "Reconsider: is this the right tool, or does the scope need an explicit grant?",
    "plugin_block": "[gate-blocked: plugin] A plugin hook blocked this call. "
                    "Read the block message; do not retry identical arguments.",
    "guardrail_block": "[gate-blocked: guardrail] Guardrail policy blocked this call. "
                       "Re-read the pinned constraints; adjust the approach, not the arguments.",
    "suspected_pruned_tool_arguments": "[gate-blocked: pruned-args] Arguments contained a compression "
                                       "artifact. Recover exact content from the durable source; "
                                       "do not retry these arguments.",
}
_DEFAULT_BLOCK = "[gate-blocked] A gate blocked this call. Read the block message before retrying."


def _settings() -> dict:
    out = {"enabled": True, "log_only": False, "state_dir": str(_DEFAULT_STATE_DIR),
           "agency_db": _default_agency_db(), "agency_poll_s": 60, "agency_owner_filter": "",
           "min_inject_gap_s": 60}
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


def _flag_path(s: dict, sid: str) -> Path:
    p = Path(s["state_dir"]) / "flags" / f"{_self_identity()}--{sid}.json"
    if not p.exists():
        legacy = Path(s["state_dir"]) / "flags" / f"{sid}.json"
        if legacy.exists():
            return legacy
    return p


def _post_tool_call(**kw):
    if kw.get("status") != "blocked":
        return {}
    s = _settings()
    if not s["enabled"]:
        return {}
    sid = _sid(kw)
    if not sid:
        return {}
    error_type = kw.get("error_type") or ""
    message = (kw.get("error_message") or "")[:200]
    payload = {"error_type": error_type, "message": message, "ts": time.time(),
               "tool": kw.get("tool_name") or ""}
    p = _flag_path(s, sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        p.write_text(json.dumps(payload))
    except Exception as exc:
        logger.warning("gate-injection: flag write failed: %s", exc)
    return {}


def _consume_flag(s: dict, sid: str) -> dict | None:
    p = _flag_path(s, sid)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        p.unlink()
        return data if isinstance(data, dict) else None
    except Exception:
        try:
            p.unlink()
        except Exception:
            pass
        return None


def _agency_pending(s: dict) -> int:
    db = s.get("agency_db") or ""
    if not db or not Path(db).exists():
        return 0
    now = time.time()
    if now - _agency_cache["ts"] < s.get("agency_poll_s", 60):
        return _agency_cache["n"]
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.5)
        try:
            owner = s.get("agency_owner_filter") or ""
            if owner:
                n_grants = conn.execute(
                    "SELECT COUNT(*) FROM tool_requests WHERE status='pending' "
                    "AND position_id IN (SELECT position_id FROM positions WHERE registered_by=?)",
                    (owner,)).fetchone()[0]
                n_pos = conn.execute(
                    "SELECT COUNT(*) FROM positions WHERE status='pending' AND registered_by=?",
                    (owner,)).fetchone()[0]
            else:
                n_grants = conn.execute(
                    "SELECT COUNT(*) FROM tool_requests WHERE status='pending'").fetchone()[0]
                n_pos = conn.execute(
                    "SELECT COUNT(*) FROM positions WHERE status='pending'").fetchone()[0]
        finally:
            conn.close()
        _agency_cache["ts"] = now
        _agency_cache["n"] = n_grants + n_pos
        return n_grants + n_pos
    except Exception as exc:
        logger.debug("gate-injection: agency poll failed (fail-open): %s", exc)
        return 0


def _pre_llm_call(**kw):
    s = _settings()
    if not s["enabled"]:
        return {}
    sid = _sid(kw)
    notes = []

    flag = _consume_flag(s, sid) if sid else None
    if flag:
        et = flag.get("error_type", "")
        text = _DISCRIMINATORS.get(et, _DEFAULT_BLOCK)
        msg = flag.get("message", "")
        if msg:
            text += f"\nBlock message: {msg}"
        # cooldown per (session, message hash)
        key = f"{sid}:{hashlib.sha1((et + msg).encode()).hexdigest()[:12]}"
        last = _inject_log.get(key, 0.0)
        if time.time() - last >= s.get("min_inject_gap_s", 60):
            _inject_log[key] = time.time()
            notes.append(text)
        else:
            logger.debug("gate-injection: cooldown, suppressed %s", key)

    pending = _agency_pending(s)
    # Edge trigger: note only when the pending count grew (or first sight > 0);
    # reset when it returns to 0. Prevents per-turn noise on a stalled ledger.
    sid_key = sid or "_"
    last = _agency_last_noted.get(sid_key, 0)
    if pending > 0 and pending > last:
        notes.append(f"[agency-pending] {pending} pending decision(s) in the agency ledger "
                     "(tool grants / position approvals). Check before proceeding.")
    _agency_last_noted[sid_key] = pending

    if not notes:
        return {}
    text = "\n\n".join(notes)
    if s["log_only"]:
        logger.info("gate-injection: would inject (log_only)")
    else:
        logger.debug("gate-injection: injected %d note(s)", len(notes))
    return {"context": text}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", _pre_llm_call)
    ctx.register_hook("post_tool_call", _post_tool_call)