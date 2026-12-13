"""Generation/build marker recorded in state.db at gateway startup (Вл 13.12).

Purpose: correlate behaviour metrics with the agent generation and build hash
in effect, so fleet-wide generation transitions (docs/identity-map.md Part 3)
are trackable against observed behaviour. One-row latest-state table
(``generation_meta``, id=1); the updater does NOT bump generation — the bump
stays a config/directive decision (``identity.generation`` in config.yaml).

Never raises: a missing marker must not block gateway startup.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def build_sha() -> str:
    """Short git SHA of the checkout this code runs from; '' when unavailable."""
    try:
        root = Path(__file__).resolve().parents[1]
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        sha = out.stdout.strip()
        return sha if out.returncode == 0 and sha else "unknown"
    except Exception:
        return "unknown"


def _db_path() -> str:
    home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
    return os.path.join(home, "state.db")


def record_generation_meta(db_path: str | None = None) -> None:
    """Upsert the current generation/identity/build marker into state.db.

    Writes a single short-lived connection (CREATE IF NOT EXISTS + INSERT OR
    REPLACE) and closes it — no pooled writer, no long lock on state.db.
    """
    path = db_path or _db_path()
    try:
        from hermes_cli.identity import identity_generation, identity_id
        gen = identity_generation()
        ident = identity_id() or ""
    except Exception:
        gen, ident = 0, ""
    sha = build_sha()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS generation_meta (
                id INTEGER PRIMARY KEY,
                generation INTEGER NOT NULL DEFAULT 0,
                identity_id TEXT NOT NULL DEFAULT '',
                build_sha TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL DEFAULT ''
            )"""
        )
        conn.execute(
            """INSERT OR REPLACE INTO generation_meta
               (id, generation, identity_id, build_sha, recorded_at)
               VALUES (1, ?, ?, ?, ?)""",
            (gen, ident, sha, now),
        )
        conn.commit()
        logger.info(
            "generation_meta recorded: gen=%s id=%s build=%s", gen, ident or "-", sha
        )
    except Exception as exc:
        logger.warning("generation_meta recording failed (non-blocking): %s", exc)
    finally:
        conn.close()