"""Read-only inspection of the main node. Never raises: every probe degrades
to an error string in the dossier — the rescue core must survive seeing a
broken world."""
from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import time
from pathlib import Path

from .config import RescueConfig

logger = logging.getLogger("hermes_rescue.inspect")


def _sh(cmd: list[str], timeout: int = 10) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (p.stdout or p.stderr).strip()
    except Exception as exc:
        return f"<probe failed: {exc}>"


def _unit_state(cfg: RescueConfig) -> dict:
    out = _sh(["systemctl", "--user", "show", cfg.main_unit,
               "-p", "ActiveState", "-p", "SubState", "-p", "MainPID",
               "-p", "NRestarts", "-p", "ExecMainStartTimestamp", "--no-pager"])
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return props


def _journal_tail(cfg: RescueConfig) -> str:
    return _sh(["journalctl", "--user", "-u", cfg.main_unit, "-n", "40",
                "--no-pager", "-o", "cat"])


def _db_probe(path: Path) -> dict:
    info: dict = {"path": str(path)}
    try:
        info["size_mb"] = round(path.stat().st_size / 1e6, 1)
    except OSError as exc:
        return {**info, "error": str(exc)}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        try:
            info["integrity"] = con.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            con.close()
    except Exception as exc:
        info["error"] = f"open/quick_check: {exc}"
    return info


def probe_overnight_manifests(cfg: RescueConfig) -> dict:
    """Boot-scan of overnight run manifests (plan item 5).

    Read-mostly by design: manifests still ``Running``/``CancelRequested``
    whose owner pid is dead are reaped to ``Failed`` here — the rescue core
    is the only survivor that can tell the world a run died with its owner.
    Never raises: a broken manifest world degrades to an error string."""
    from hermes_events.manifest import (
        OVERNIGHT_DIR_NAME, load_manifest, recover_stale_manifests, report_text,
    )

    home = cfg.hermes_home
    try:
        directory = home / OVERNIGHT_DIR_NAME
        reaped = recover_stale_manifests(home=home)
        manifests = {}
        for path in sorted(directory.glob("*.json")) if directory.exists() else []:
            manifest = load_manifest(path)
            if manifest is not None:
                manifests[manifest.run_id] = {
                    "status": manifest.status.value,
                    "parent_session_id": manifest.parent_session_id,
                    "process_pid": manifest.process_pid,
                    "started_at": manifest.started_at,
                }
        return {
            "dir": str(directory),
            "stale_failed": [m.run_id for m in reaped],
            "report": report_text(reaped),
            "manifests": manifests,
        }
    except Exception as exc:  # health: allow BLE001 -- the dossier law: every probe degrades to an error string
        logger.warning("overnight manifest probe failed", exc_info=True)
        return {"error": str(exc)}


def inspect_main(cfg: RescueConfig) -> dict:
    """Full dossier of the main node, JSON-serializable, read-only."""
    dossier: dict = {"ts": time.time()}
    dossier["unit"] = _unit_state(cfg)
    hb = cfg.hermes_home / "gateway-heartbeat"
    try:
        pid, epoch = hb.read_text().split()
        dossier["heartbeat"] = {"age_s": round(time.time() - float(epoch)), "pid": pid}
    except Exception as exc:
        dossier["heartbeat"] = {"error": str(exc)}
    dossier["estop"] = (cfg.hermes_home / "ESTOP").exists()
    dossier["state_db"] = _db_probe(cfg.hermes_home / "state.db")
    # code pointer: release model first, dev repo as a fallback fact
    if cfg.current_link.exists():
        dossier["live_code"] = {"current": str(Path(cfg.current_link).resolve()),
                                "releases": sorted(p.name for p in cfg.releases_dir.iterdir())
                                if cfg.releases_dir.exists() else []}
    else:
        head = _sh(["git", "-C", str(cfg.repo_dir), "rev-parse", "--short", "HEAD"])
        dirty = _sh(["git", "-C", str(cfg.repo_dir), "status", "--porcelain"]) != ""
        dossier["live_code"] = {"mode": "dev-repo (release model not installed)",
                                "head": head, "dirty_worktree": dirty}
    dossier["watchdog_tail"] = _tail_file(cfg.hermes_home / "logs" / "gateway-gateway-watchdog.log", 15)
    dossier["journal_tail"] = _journal_tail(cfg)
    dossier["overnight_manifests"] = probe_overnight_manifests(cfg)
    return dossier


def _tail_file(path: Path, n: int) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except OSError as exc:
        return f"<unreadable: {exc}>"


def dossier_text(dossier: dict) -> str:
    return json.dumps(dossier, indent=1, ensure_ascii=False, default=str)
