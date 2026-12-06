"""Overnight run manifest: crash-resilient state of wake-driven long runs.

The manifest is NOT a scheduler (cron is banned as a scheduler of agent
steps, AGENTS.md): it only tracks the state of runs that were already started
by the wake seam — who owns the run (``process_pid``), where its event log
and review live, and whether it is Running / CancelRequested / Completed /
Failed. Division of labour with the neighbouring stores: ``hermes_events``
store/registry answer "what is due and in flight"; the manifest answers
"what happened to a long run, and did it survive the process that owned it".

Persistence: one JSON file per run under ``<hermes home>/overnight/`` written
through the shared ``utils.atomic_json_write`` (temp + fsync + replace), and
one append-only JSONL event log per run (``timestamp/run_id/kind/summary/
meaningful``, donor jcode-overnight-core shape). ``last_activity_at`` is
updated on a throttle window — every event would be write amplification —
while status changes always stamp it.

Recovery: ``recover_stale_manifests`` (boot-scan, also fed to the rescue
dossier) flips manifests still ``Running``/``CancelRequested`` whose owner pid
is dead to ``Failed`` and reports them; the rescue report then contains the
run_id instead of the run vanishing silently.

Import discipline (store.py sibling style): heavy neighbours (``utils``,
``hermes_cli.config``, ``gateway.status``) are imported inside functions so
the module stays import-safe for the rescue core and one-shot processes.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable

from hermes_events.clock import now as _default_now

log = logging.getLogger("hermes_events.manifest")

MANIFEST_VERSION = 1
OVERNIGHT_DIR_NAME = "overnight"

#: Throttle window for ``last_activity_at`` updates (seconds). Events inside
#: the window append to the event log only — the manifest JSON is rewritten on
#: status changes and on the first activity of a window, never per event.
DEFAULT_ACTIVITY_THROTTLE_S = 300.0


class OvernightRunStatus(StrEnum):
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    COMPLETED = "completed"
    FAILED = "failed"

    def label(self) -> str:
        return {
            OvernightRunStatus.RUNNING: "running",
            OvernightRunStatus.CANCEL_REQUESTED: "cancel requested",
            OvernightRunStatus.COMPLETED: "completed",
            OvernightRunStatus.FAILED: "failed",
        }[self]


@dataclass
class OvernightManifest:
    """Durable state of one overnight run. Frozen-ish: mutate through the
    tracker (or ``replace()``), then ``save()`` — never edit in place."""

    run_id: str
    parent_session_id: str
    started_at: float
    events_path: Path
    review_path: Path
    status: OvernightRunStatus = OvernightRunStatus.RUNNING
    version: int = MANIFEST_VERSION
    last_activity_at: float = 0.0
    process_pid: int = 0
    completed_at: float | None = None
    cancel_requested_at: float | None = None
    mission: str | None = None

    def __post_init__(self) -> None:
        self.events_path = Path(self.events_path)
        self.review_path = Path(self.review_path)
        self.status = OvernightRunStatus(self.status)
        if not self.run_id:
            self.run_id = str(uuid.uuid4())
        if not self.process_pid:
            self.process_pid = os.getpid()
        if not self.last_activity_at:
            self.last_activity_at = self.started_at

    # -- persistence ------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version": self.version,
            "run_id": self.run_id,
            "parent_session_id": self.parent_session_id,
            "started_at": self.started_at,
            "status": self.status.value,
            "events_path": str(self.events_path),
            "review_path": str(self.review_path),
            "last_activity_at": self.last_activity_at,
            "process_pid": self.process_pid,
        }
        for opt in ("completed_at", "cancel_requested_at", "mission"):
            value = getattr(self, opt)
            if value is not None:
                data[opt] = value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OvernightManifest:
        known = {f.name for f in cls.__dataclass_fields__.values()}
        kwargs = {k: v for k, v in data.items() if k in known}
        kwargs["events_path"] = Path(data.get("events_path", ""))
        kwargs["review_path"] = Path(data.get("review_path", ""))
        return cls(**kwargs)

    def save(self, path: Path) -> None:
        """Atomic write; one file per run, no partial states on disk."""
        from utils import atomic_json_write

        atomic_json_write(Path(path), self.to_dict())


def default_manifest_dir() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home() / OVERNIGHT_DIR_NAME


def manifest_path(run_id: str, home: Path | None = None) -> Path:
    base = Path(home) if home is not None else default_manifest_dir()
    return base / f"{run_id}.json"


def load_manifest(path: Path) -> OvernightManifest | None:
    """The manifest at *path*, or None when missing/corrupt/foreign.

    A corrupt or half-written file degrades to None — the recovery scan and
    the rescue dossier must survive seeing a broken world (inspect.py law).
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return OvernightManifest.from_dict(data)
    except (KeyError, TypeError, ValueError):
        return None


@dataclass
class OvernightEvent:
    """One append-only log line (donor ``OvernightEvent`` shape)."""

    timestamp: float
    run_id: str
    kind: str
    summary: str
    meaningful: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "timestamp": self.timestamp,
            "run_id": self.run_id,
            "kind": self.kind,
            "summary": self.summary,
            "details": self.details,
            "meaningful": self.meaningful,
        }
        if self.session_id is not None:
            data["session_id"] = self.session_id
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


def read_events(
    path: Path | None = None,
    *,
    manifest: OvernightManifest | None = None,
    meaningful_only: bool = False,
) -> list[OvernightEvent]:
    """Read an event log. A torn last line (crash mid-append) is dropped;
    every other line is kept — the log never loses events to the reader."""
    if manifest is not None:
        path = manifest.events_path
    if path is None:
        return []
    events: list[OvernightEvent] = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue  # torn line: keep the rest, never fail the read
        if not isinstance(data, dict):
            continue
        if meaningful_only and not data.get("meaningful"):
            continue
        events.append(OvernightEvent(
            timestamp=float(data.get("timestamp", 0.0)),
            run_id=str(data.get("run_id", "")),
            kind=str(data.get("kind", "")),
            summary=str(data.get("summary", "")),
            meaningful=bool(data.get("meaningful", False)),
            details=data.get("details") or {},
            session_id=data.get("session_id"),
        ))
    return events


def pid_alive(pid: int) -> bool:
    """Liveness check routed through the gateway's cross-platform probe
    (zombie-aware, never signals the target); conservative fallback locally."""
    if pid <= 0:
        return False
    try:
        from gateway.status import _pid_exists

        return bool(_pid_exists(pid))
    except Exception:  # health: allow BLE001 -- a foreign gateway module must not decide the verdict; probe locally instead
        log.warning("pid_alive: gateway probe unavailable, probing locally",
                    exc_info=True)
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:  # exists, owned by someone else
            return True


class OvernightRunTracker:
    """The write side of one run's manifest: register → events → terminal.

    Thread-safe (the processor's worker thread and handlers can touch one
    run); every mutation persists immediately. ``manifest_path`` is the JSON
    location — the event log and review paths live inside the manifest.
    """

    def __init__(
        self,
        manifest_path: Path | str,
        *,
        parent_session_id: str = "",
        now_fn: Callable[[], float] = _default_now,
        activity_throttle_s: float = DEFAULT_ACTIVITY_THROTTLE_S,
        mission: str | None = None,
    ) -> None:
        self.path = Path(manifest_path)
        self._parent_session_id = parent_session_id
        self._now = now_fn
        self._throttle_s = activity_throttle_s
        self._mission = mission
        self._lock = threading.Lock()
        self._manifest: OvernightManifest | None = None
        self._last_activity_write = 0.0

    # -- lifecycle ---------------------------------------------------------
    def register(
        self,
        parent_session_id: str | None = None,
        *,
        events_path: Path | None = None,
        review_path: Path | None = None,
        run_id: str | None = None,
    ) -> OvernightManifest:
        """Create the manifest (fresh run) and stamp the ``started`` event.

        Resuming an existing manifest file does not register again — it just
        loads it (idempotent entry for the processor seam)."""
        if load_manifest(self.path) is not None:
            self.manifest()
            return self._manifest  # type: ignore[return-value]
        parent = parent_session_id or self._parent_session_id
        base = self.path.parent
        manifest = OvernightManifest(
            run_id=run_id or str(uuid.uuid4()),
            parent_session_id=parent,
            started_at=self._now(),
            events_path=events_path or (base / f"{run_id or 'run'}-events.jsonl"),
            review_path=review_path or (base / f"{run_id or 'run'}-review.md"),
            mission=self._mission,
        )
        manifest.save(self.path)
        self._manifest = manifest
        self._last_activity_write = manifest.started_at
        self._append_event("started", f"run registered (pid {manifest.process_pid})",
                          meaningful=True)
        return manifest

    def manifest(self) -> OvernightManifest:
        if self._manifest is None:
            loaded = load_manifest(self.path)
            if loaded is None:
                raise RuntimeError(f"no overnight manifest at {self.path}")
            self._manifest = loaded
            # Lazy load: the throttle clock starts from the persisted stamp —
            # the first event after a restart lands inside the window, not
            # outside it (else every restart would rewrite the manifest).
            self._last_activity_write = loaded.last_activity_at
        return self._manifest

    def set_status(
        self, status: OvernightRunStatus, *, summary: str | None = None
    ) -> OvernightManifest:
        """Transition + persist. Idempotent per status: no churn event when
        the manifest already carries the status. Event kinds are the plain
        lifecycle words (``completed`` / ``failed`` / ``cancel_requested``)
        so logs stay readable without the status-* prefix."""
        with self._lock:
            manifest = self.manifest()
            if manifest.status is status:
                return manifest
            manifest.status = status
            if status is OvernightRunStatus.COMPLETED:
                manifest.completed_at = self._now()
            elif status is OvernightRunStatus.CANCEL_REQUESTED:
                manifest.cancel_requested_at = self._now()
            manifest.save(self.path)
            self._stamp_activity(force=True)
            self._append_event(status.value, summary or status.label(),
                               meaningful=True)
            return manifest

    def complete(self) -> OvernightManifest:
        return self.set_status(OvernightRunStatus.COMPLETED, summary="run completed")

    def fail(self, reason: str) -> OvernightManifest:
        return self.set_status(OvernightRunStatus.FAILED, summary=reason)

    def request_cancel(self) -> OvernightManifest:
        return self.set_status(OvernightRunStatus.CANCEL_REQUESTED,
                               summary="cancel requested")

    # -- events & activity ---------------------------------------------------
    def event(
        self,
        kind: str,
        summary: str,
        *,
        meaningful: bool = False,
        details: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> OvernightEvent:
        """Append one line to the event log; update ``last_activity_at`` on
        the throttle window — every event would be write amplification."""
        with self._lock:
            self.manifest()
            ev = self._append_event(
                kind, summary, meaningful=meaningful, details=details,
                session_id=session_id,
            )
            self._stamp_activity()
            return ev

    def mark_activity(self, *, at: float | None = None) -> None:
        """Force an activity stamp (external heartbeat of the run)."""
        with self._lock:
            self._last_activity_write = 0.0
            self._stamp_activity(force=True, at=at)

    def _stamp_activity(self, *, force: bool = False, at: float | None = None) -> None:
        """Caller holds ``_lock``. Throttled unless forced; the manifest JSON
        is rewritten only when the stamp actually moves."""
        manifest = self.manifest()
        stamp = self._now() if at is None else at
        if not force and stamp - self._last_activity_write < self._throttle_s:
            return
        if stamp <= manifest.last_activity_at and not force:
            return
        manifest.last_activity_at = stamp
        self._last_activity_write = stamp
        manifest.save(self.path)

    def _append_event(
        self,
        kind: str,
        summary: str,
        *,
        meaningful: bool = False,
        details: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> OvernightEvent:
        """Caller holds ``_lock``. Append-only JSONL: open in "a", one line,
        flush — a crash loses at most the line being written."""
        manifest = self.manifest()
        ev = OvernightEvent(
            timestamp=self._now(), run_id=manifest.run_id, kind=kind,
            summary=summary, meaningful=meaningful,
            details=details or {}, session_id=session_id,
        )
        manifest.events_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest.events_path.open("a", encoding="utf-8") as fh:
            fh.write(ev.to_json() + "\n")
            fh.flush()
        return ev


def _manifest_files(home: Path) -> Iterable[Path]:
    directory = home / OVERNIGHT_DIR_NAME
    try:
        return sorted(directory.glob("*.json"))
    except OSError:
        return []


def recover_stale_manifests(*, home: Path | None = None) -> list[OvernightManifest]:
    """Boot-scan: manifests whose owner pid is dead while still Running /
    CancelRequested are reaped to Failed (the run died with its owner —
    nobody will finish it) and reported.

    Returns the reaped manifests; ``report_text(reaped)`` renders them for
    the rescue report.
    """
    base = Path(home) if home is not None else default_manifest_dir()
    reaped: list[OvernightManifest] = []
    for path in _manifest_files(base):
        manifest = load_manifest(path)
        if manifest is None:
            continue
        if manifest.status not in (OvernightRunStatus.RUNNING,
                                   OvernightRunStatus.CANCEL_REQUESTED):
            continue
        if pid_alive(manifest.process_pid):
            continue
        tracker = OvernightRunTracker(path, now_fn=_default_now)
        tracker._manifest = manifest  # resume the same run, do not re-register
        tracker.fail("reaped: owner pid dead")
        reaped.append(manifest)
    return reaped


def report_text(reaped: Iterable[OvernightManifest]) -> str:
    """Report lines for reaped runs — the rescue report carries the run_id."""
    return "\n".join(
        f"overnight manifest reaped: {m.run_id} -> failed "
        f"(owner pid {m.process_pid} dead, started {m.started_at})"
        for m in reaped
    )


def manifest_enabled() -> bool:
    """``overnight.manifest.enabled`` (default **True** — shipped enabled).

    Flag lives in ``config.yaml`` only (no new HERMES_* env vars — AGENTS.md
    rubric); a broken config degrades to the shipped default."""
    try:
        from hermes_cli.config import load_config

        cfg = load_config() or {}
    except Exception:  # health: allow BLE001 -- an unreadable config cannot flip the shipped default
        log.warning("manifest flag: config unreadable, defaulting to enabled",
                    exc_info=True)
        return True
    section = cfg.get("overnight")
    if not isinstance(section, dict):
        return True
    val = section.get("manifest")
    if isinstance(val, dict):
        return val.get("enabled", True) is not False
    return True