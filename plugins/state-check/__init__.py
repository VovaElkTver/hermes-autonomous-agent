"""state-check: world-state drift snapshot — ON delegation-return (ETI matrix).

v0.2: silent except after delegate_task returns (post_tool_call sets a one-shot flag;
next pre_llm_call runs the full drift check: git + files + services). Rationale: drift
matters when returning from delegated work; per-turn checks are noise.

Settings (plugins.entries.state-check.settings):
    enabled: true
    log_only: false
    check_git: true
    check_files: true
    check_services: false  # opt-in (subprocess overhead)
    services: []  # list of systemd unit names to check
    file_paths: []  # list of paths to check mtime
    file_window_s: 3600  # how recent counts as "changed"
    git_repo: ""  # repo path for dirty check
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ctx = None
_DEFAULT_STATE_DIR = Path(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")) / "state" / "state-check"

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
    out = {"enabled": True, "log_only": False, "check_git": True, "check_files": True,
           "check_services": False, "services": [], "file_paths": [], "file_window_s": 3600,
           "git_repo": "", "state_dir": str(_DEFAULT_STATE_DIR)}
    get = getattr(_ctx, "get_config", None)
    if not callable(get):
        return out
    for key in ("enabled", "log_only", "check_git", "check_files", "check_services",
                "services", "file_paths", "file_window_s", "git_repo", "state_dir"):
        try:
            val = get(key, out[key])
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
    """Set one-shot flag when delegate_task returns."""
    if (kw.get("tool_name") or "") != "delegate_task":
        return {}
    sid = _sid(kw)
    if not sid:
        return {}
    p = _flag_path(_settings(), sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        p.write_text(json.dumps({"ts": time.time()}))
    except Exception as exc:
        logger.warning("state-check: flag write failed: %s", exc)
    return {}


def _consume_flag(s: dict, sid: str) -> bool:
    if not sid:
        return False
    p = _flag_path(s, sid)
    if not p.exists():
        return False
    try:
        p.unlink()
        return True
    except Exception:
        return False


def _check_git(s: dict) -> str | None:
    """Check if the configured git repo is dirty. Silent when no repo configured."""
    repo = s.get("git_repo") or ""
    if not repo:
        return None  # nothing to check — stay silent, not "clean"
    try:
        r = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo, capture_output=True, text=True, timeout=5, check=False
        )
        if r.returncode != 0:
            return None
        if r.stdout.strip():
            return f"git: {len(r.stdout.strip().splitlines())} dirty files in {repo}"
        return None  # clean = no drift = no injection
    except Exception:
        return None


def _check_files(s: dict) -> str | None:
    """Check if any watched files changed recently."""
    paths = s["file_paths"]
    if not paths:
        return None
    window = s["file_window_s"]
    cutoff = time.time() - window
    changed = []
    for p in paths:
        try:
            if Path(p).stat().st_mtime > cutoff:
                changed.append(p)
        except Exception:
            pass
    if changed:
        return f"files: {len(changed)} changed in last {window}s"
    return None


def _check_services(s: dict) -> str | None:
    """Check if systemd services are active."""
    services = s["services"]
    if not services:
        return None
    active = []
    for svc in services:
        try:
            r = subprocess.run(
                ["systemctl", "--user", "is-active", svc],
                capture_output=True, text=True, timeout=3, check=False
            )
            if r.stdout.strip() == "active":
                active.append(svc)
        except Exception:
            pass
    if len(active) < len(services):
        missing = [s for s in services if s not in active]
        return f"services: {len(active)}/{len(services)} active (missing: {', '.join(missing)})"
    return None


def pre_llm_call(**kw):
    """Inject world-state snapshot only after delegation-return (one-shot flag)."""
    s = _settings()
    if not s["enabled"]:
        return {}
    if not _consume_flag(s, _sid(kw)):
        return {}  # silent unless delegate_task just returned

    parts = []
    if s["check_git"]:
        git_status = _check_git(s)
        if git_status:
            parts.append(git_status)
    if s["check_files"]:
        file_status = _check_files(s)
        if file_status:
            parts.append(file_status)
    if s["check_services"]:
        svc_status = _check_services(s)
        if svc_status:
            parts.append(svc_status)

    if not parts:
        return {}

    note = "[state-check] World state:\n" + "\n".join(parts)

    if s["log_only"]:
        logger.info("state-check: would inject state snapshot (log_only)")
    else:
        logger.debug("state-check: injected state snapshot")

    return {"context": note}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_tool_call", _post_tool_call)