"""Ephemeral-layer manifest records (fork task 2, step 4).

``state_meta`` rows under ``eph_manifest:<session_id>:<time_ns>`` holding a
digest-only JSON payload (``{block_name: sha256}``, produced by
``agent/ephemeral_manifest.py``). Bounded per session: each write prunes rows
beyond the newest ``KEEP``. Read back by the resume-parity harness to compare
live vs resumed layers after the fact. No schema change — state_meta is the kv
store for exactly this (see ``hermes_state_prompt_refresh.py`` for the pattern).
"""
from __future__ import annotations

import time

from hermes_state_common import escape_like

_PREFIX = "eph_manifest:"
_KEEP = 20


class SessionManifestMixin:
    """Durable manifest records; mixed into the SessionDB facade (hermes_state.py)."""

    def log_ephemeral_manifest(self, session_id: str, digests_json: str) -> None:
        """Record one manifest snapshot; prune beyond ``_KEEP`` newest per session."""
        if not session_id or not digests_json:
            return
        prefix = _PREFIX + session_id + ":"

        def _apply(conn):
            conn.execute(
                "INSERT INTO state_meta (key, value) VALUES (?, ?)",
                (prefix + str(time.time_ns()), digests_json),
            )
            rows = [
                row[0] for row in conn.execute(
                    "SELECT key FROM state_meta WHERE key LIKE ? ESCAPE '\\' ORDER BY key",
                    (escape_like(prefix) + "%",),
                )
            ]
            for stale in rows[:-_KEEP]:
                conn.execute("DELETE FROM state_meta WHERE key = ?", (stale,))

        self._execute_write(_apply)

    def recent_ephemeral_manifests(self, session_id: str, limit: int = 10) -> list[str]:
        """Newest-first digest payloads for one session (parity harness read path)."""
        if not session_id:
            return []
        rows = self._read_all(
            "SELECT value FROM state_meta WHERE key LIKE ? ESCAPE '\\' ORDER BY key DESC LIMIT ?",
            (escape_like(_PREFIX + session_id + ":") + "%", max(1, int(limit))),
        )
        return [row[0] for row in rows]