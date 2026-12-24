"""Fleet-notes notification: surface "what changed" to agents after an update.

On ``hermes update`` completion, compare the running checkout's HEAD against the
stamp left by the previous run; when it moved, print the newest section of
``FLEET-FEATURES.md`` into the same stream the updating agent reads. Best-effort
everywhere: any failure is swallowed — the update itself must never degrade.

The stamp lives in ``$HERMES_HOME/.fleet-notes-head`` so per-profile homes each
get their own first-notice-after-update.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

STAMP_FILENAME = ".fleet-notes-head"
NOTES_FILENAME = "FLEET-FEATURES.md"


def _newest_section(notes_path: Path, max_lines: int = 14) -> str | None:
    """Newest `## …` section of the notes file, or None when absent/empty."""
    try:
        lines = notes_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    start: Optional[int] = None
    for i, line in enumerate(lines):
        if line.startswith("## "):
            start = i
            break
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    section = "\n".join(lines[start:end]).strip()
    if not section:
        return None
    shown = section.splitlines()[:max_lines]
    if len(shown) < len(section.splitlines()):
        shown.append("…")
    return "\n".join(shown)


def maybe_print_fleet_notes(
    root: Optional[Path] = None,
    home: Optional[Path] = None,
    log: Optional[Any] = None,
) -> bool:
    """Print the newest FLEET-FEATURES.md section when the checkout HEAD moved
    since the last call. Returns True when something was printed."""
    from hermes_cli.config import get_hermes_home

    root = Path(root) if root else _repo_root()
    home = Path(home) if home else Path(get_hermes_home())
    emit = log or (lambda message: print(message))

    head = _git_short_head(root)
    if not head:
        return False
    stamp = home / STAMP_FILENAME
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8", errors="replace").strip() == head:
            return False
    except OSError:
        pass

    notes = _newest_section(root / NOTES_FILENAME)
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(head, encoding="utf-8")
    except OSError as exc:
        logger.debug("fleet-notes stamp write failed: %s", exc)

    if notes:
        emit(f"Fleet notes — what's new in this checkout ({head}):")
        emit(notes)
        emit(f"Full file: {root / NOTES_FILENAME}")
        return True
    return False


def _git_short_head(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root), capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]
