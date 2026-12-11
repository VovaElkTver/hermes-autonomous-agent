"""Passive per-turn advisor: the MoA ``shadow`` preset mode (B1).

When ``moa.shadow.enabled`` is on, the advisor fan-out runs passively: it reads the
transcript (the same advisory view normal MoA references see), the notes go to a
session-scoped ASIDE QUEUE instead of the acting model's prompt, and the queue is
delivered as a system note at the NEXT turn's request assembly. The acting model's
answer, its cached prefix and every API byte of the turn are untouched (A/B
acceptance: same turn with/without advisor → identical response).

Queue lifecycle per turn:
  1. ``run_shadow_advisors`` fires on the main model's response (post-API intake),
     fanning out the preset's ``reference_models`` in background threads.
  2. At the turn's stop point (``turn_stop_gates``) a still-running fan-out is
     detached; its notes still land in the queue and reach the NEXT turn's request.
  3. ``drain_aside_notes`` runs inside ``build_api_messages`` — after the request
     pressure measurement (a note can never trigger compression) — and appends the
     formatted notes to the request copy only, never to the durable transcript.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from agent.advisor_note_gate import validate_advisor_note

logger = logging.getLogger(__name__)

# One fan-out at a time per session: a streaming retry or a fast follow-up must not
# multiply advisor spend. ``_inflight[session_id]`` is the running executor's future.
_queue_lock = threading.Lock()
_aside_queues: dict[str, list[dict[str, Any]]] = {}
_inflight: dict[str, Any] = {}


def _queue(session_id: str) -> list[dict[str, Any]]:
    with _queue_lock:
        return _aside_queues.setdefault(session_id, [])


def append_aside_note(session_id: str, advisor_label: str, note: str) -> None:
    """Queue one advisor note for delivery at the next turn's request assembly.

    Content-gated (``agent.advisor_note_gate``): a degenerate note — raw tool-call
    text, broken/whole JSON, control-char mush, oversized dump — is dropped with a
    warning and never queued (10.12 live-tick incident). The delivery side gates
    again; this is the producer-side gate at queue entry.
    """
    if not session_id or not note:
        return
    ok, reason = validate_advisor_note(note)
    if not ok:
        logger.warning("advisor note from %s rejected (%s); not queued", advisor_label or "?", reason)
        return
    with _queue_lock:
        _aside_queues.setdefault(session_id, []).append(
            {"advisor": advisor_label, "note": note, "ts": time.time()}
        )


def drain_aside_notes(session_id: str) -> list[dict[str, Any]]:
    """Pop every queued note for this session (safe-point delivery)."""
    if not session_id:
        return []
    with _queue_lock:
        return _aside_queues.pop(session_id, [])


def format_aside_notes(notes: list[dict[str, Any]]) -> str:
    """Render queued notes as a system-note block appended to the request copy."""
    if not notes:
        return ""
    lines = [
        "[Passive advisor notes — gathered after your previous reply. They did NOT "
        "shape that reply; use them if relevant.]",
    ]
    for entry in notes:
        label = str(entry.get("advisor") or "advisor")
        text = str(entry.get("note") or "").strip()
        if text:
            lines.append(f"- {label}: {text}")
    return "\n".join(lines)


def shadow_advisor_config() -> tuple[bool, dict[str, Any]]:
    """``(enabled, preset)`` for the shadow fan-out.

    The preset is ``moa.presets.shadow`` when configured, else the default preset's
    ``reference_models``. Shadow mode only consumes references — an aggregator is
    meaningless when its guidance goes nowhere.
    """
    try:
        from hermes_cli.config import load_config
        from hermes_cli.moa_config import normalize_moa_config

        moa_raw = load_config().get("moa") or {}
        shadow_cfg = moa_raw.get("shadow") or {}
        if not shadow_cfg.get("enabled"):
            return False, {}
        cfg = normalize_moa_config(moa_raw)
        presets = cfg.get("presets") or {}
        name = str(shadow_cfg.get("preset") or "").strip() or "shadow"
        preset = presets.get(name) or presets.get("shadow")
        if preset is None:
            preset = presets.get(cfg.get("default_preset") or "default") or {}
        refs = [slot for slot in (preset.get("reference_models") or []) if slot.get("enabled", True)]
        return (True, {"reference_models": refs}) if refs else (False, {})
    except Exception as exc:  # never break a turn over advisor config
        logger.debug("shadow advisor config check failed: %s", exc)
        return False, {}


def _run_shadow_fanout(session_id: str, preset: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """Fan out the preset's reference models over the advisory view; notes to the queue."""
    from agent.moa_loop import (
        _reference_messages, _run_reference, _is_failed_reference, _redact_reference_text,
    )
    from hermes_cli.config import load_config

    moa_raw = load_config().get("moa") or {}
    privacy_mode = str(moa_raw.get("privacy_filter") or "")
    ref_messages = _reference_messages(messages)
    slots = [slot for slot in (preset.get("reference_models") or []) if slot.get("enabled", True)]
    temperature = preset.get("reference_temperature")
    timeout = preset.get("reference_timeout")

    def _one(slot: dict[str, Any]) -> None:
        try:
            label, text, _acct = _run_reference(
                slot, ref_messages,
                temperature=float(temperature) if temperature is not None else None,
                reference_timeout=float(timeout) if timeout else None,
            )
            if _is_failed_reference(text):
                return  # a [failed: …] note is not advice
            if privacy_mode:
                text = _redact_reference_text(text)
            append_aside_note(session_id, label, text)
        except Exception as exc:  # a dead advisor must never break the turn
            logger.debug("shadow advisor %s failed: %s", slot.get("model"), exc)

    try:
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(slots)))) as pool:
            futures = [pool.submit(_one, slot) for slot in slots]
            for future in futures:
                future.result()  # bounded by the executor's own threads
    except Exception as exc:
        logger.debug("shadow advisor fan-out failed: %s", exc)


def _on_fanout_done(session_id: str, future: Any, executor: Any) -> None:
    """Executor completion callback: clear the inflight marker, shut the pool down."""
    try:
        future.result()
    except Exception:  # pragma: no cover - _run_shadow_fanout never raises
        pass
    finally:
        executor.shutdown(wait=False)
        with _queue_lock:
            _inflight.pop(session_id, None)


def run_shadow_advisors(agent: Any, messages: list[dict[str, Any]]) -> None:
    """Start the passive advisor fan-out for ``agent``'s session (non-blocking).

    Called once per main model response while ``moa.shadow.enabled`` is on. Skips
    subagents (their notes have no consumer) and a session with a fan-out still
    running (cadence: one fan-out in flight per session).
    """
    try:
        enabled, preset = shadow_advisor_config()
        if not enabled:
            return
        session_id = str(getattr(agent, "session_id", "") or "")
        if not session_id or getattr(agent, "_delegate_depth", 0) > 0:
            return
        with _queue_lock:
            if _inflight.get(session_id) is not None:
                return  # cadence: a fan-out is already running for this session
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="moa-shadow")
            future = executor.submit(_run_shadow_fanout, session_id, preset, list(messages))
            _inflight[session_id] = future
        future.add_done_callback(lambda f: _on_fanout_done(session_id, f, executor))
    except Exception as exc:
        logger.debug("shadow advisor dispatch failed: %s", exc)


def detach_inflight_fanout(session_id: str) -> None:
    """Turn boundary: a running fan-out keeps running; its notes land in the queue
    and are delivered at the NEXT turn's request assembly."""
    with _queue_lock:
        _inflight.pop(session_id, None)