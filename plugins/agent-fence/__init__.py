"""agent-fence: directory-territory fence between fleet agents of one fork.

Problem (Вл 19.12): two agents of the same fork share one host; silent writes
into the other agent's exclusive roots (HERMES_HOME, checkout) are corruption
(precedent: foreign uncommitted diff in a shared checkout, 18-19.12).

Mechanism: each instance resolves its identity from HERMES_HOME (verified
distinct via systemd units), loads the ownership table (territories.yaml,
in-repo, editable without code change), and fences the OTHER agent's
exclusive roots:
  - write_file / patch: exact realpath match against foreign roots
  - terminal / execute_code: mutation-verb + foreign-root proximity scan
    (speed bump, not a sandbox — same honesty note as fork-guardrails)

Reads and shared surfaces (~/.hermes/state, agency DB, ~/projects docs) are
never fenced. v0.1 ships log-only (settings.enforce=false): violations go to
$HERMES_HOME/state/agent-fence/violations.log, nothing is blocked; flip
enforce=true after the observation week. Blocks reuse the plugin_block
error_type path, so gate-injection's discriminator explains them unchanged.

Fail-open on any internal error (log only) — a broken fence must not break
the gateway.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_FALLBACK = {
    "identity_by_hermes_home": {
        "/home/qwen/.hermes-dev": "rtx5000",
        "/home/qwen/.hermes": "rtx5090",
    },
    "exclusive_roots": {
        "rtx5000": ["/home/qwen/.hermes-dev", "/home/qwen/hermes-autonomous-agent-next"],
        "rtx5090": ["/home/qwen/.hermes", "/home/qwen/rtx5090-agent"],
    },
}
_MUTATION = re.compile(
    r"\b(?:cp|mv|rm|rmdir|rsync|tee|truncate|install|mkdir|chmod|chown|ln|touch|sed)\b"
    r"|\bgit\s+(?:add|commit|checkout|reset|clean|push|pull|merge|rebase|stash|cherry-pick|apply|am)\b"
    r"|>>?"
)
_FILE_TOOLS = {"write_file", "patch"}
_SHELL_TOOLS = {"terminal", "execute_code"}

_ctx = None


def _load_table() -> dict:
    try:
        import yaml
        with open(_HERE / "territories.yaml", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {
            "identity_by_hermes_home": {
                os.path.realpath(k): str(v)
                for k, v in (data.get("identity_by_hermes_home") or {}).items()
            },
            "exclusive_roots": {
                str(a): [os.path.realpath(p) for p in (roots or [])]
                for a, roots in (data.get("exclusive_roots") or {}).items()
            },
        }
    except Exception as exc:
        log.warning("agent-fence: territories.yaml unreadable (%s); fallback table", exc)
        return {
            "identity_by_hermes_home": dict(_FALLBACK["identity_by_hermes_home"]),
            "exclusive_roots": {
                a: [os.path.realpath(p) for p in roots]
                for a, roots in _FALLBACK["exclusive_roots"].items()
            },
        }


_TABLE = _load_table()


def _identity() -> str | None:
    home = os.environ.get("HERMES_HOME") or ""
    if not home:
        return None
    return _TABLE["identity_by_hermes_home"].get(os.path.realpath(home))


def _foreign_roots(me: str) -> list[str]:
    out: list[str] = []
    for agent, paths in _TABLE["exclusive_roots"].items():
        if agent != me:
            out.extend(paths)
    return out


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def _violation_path(p: str, roots: list[str]) -> str | None:
    rp = os.path.realpath(p) if p else ""
    if not rp:
        return None
    for root in roots:
        if _under(rp, root):
            return rp
    return None


def _enforce() -> bool:
    try:
        get = getattr(_ctx, "get_config", None)
        if callable(get):
            return bool(get("enforce", False))
    except Exception:
        pass
    return False


def _log_violation(agent: str, tool: str, target: str, mode: str, kw: dict) -> None:
    try:
        state = Path(os.environ.get("HERMES_HOME", "/tmp")) / "state" / "agent-fence"
        state.mkdir(parents=True, exist_ok=True)
        rec = {"ts": round(time.time(), 3), "agent": agent, "tool": tool,
               "target": target, "mode": mode, "sid": kw.get("session_id") or ""}
        with open(state / "violations.log", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        log.exception("agent-fence: violation log write failed")


def pre_tool_call(tool_name: str = "", args: dict | None = None, **kw):
    """Fence check. Returns None (allow, incl. log-only) or block dict (enforce)."""
    try:
        args = args if isinstance(args, dict) else {}
        me = _identity()
        if me is None:
            return None  # unknown identity: nothing fenced (fail-open)
        roots = _foreign_roots(me)
        if not roots:
            return None
        target = None
        if tool_name in _FILE_TOOLS:
            target = _violation_path(str(args.get("path") or ""), roots)
        elif tool_name in _SHELL_TOOLS:
            text = str(args.get("command") or args.get("code") or "")
            if text and _MUTATION.search(text):
                for root in roots:
                    if root in text:
                        target = root
                        break
        if target is None:
            return None
        mode = "enforce" if _enforce() else "log_only"
        _log_violation(me, tool_name, target, mode, kw)
        if mode == "enforce":
            return {"action": "block",
                    "message": (f"agent-fence: {tool_name} targets {target} — exclusive root "
                                f"of another fleet agent (this instance: {me}). "
                                f"Non-interference fence (Вл 19.12); reads stay allowed.")}
        return None
    except Exception:
        log.exception("agent-fence pre_tool_call failed (fail-open)")
        return None


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_tool_call", pre_tool_call)