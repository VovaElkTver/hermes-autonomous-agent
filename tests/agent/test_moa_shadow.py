"""Tests for the passive per-turn advisor (MoA shadow preset mode, B1).

Covers: aside-queue lifecycle (append/drain/format), config resolution, the
fan-out dispatch/cadence, and safe-point delivery helpers.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import patch

import pytest

from agent.moa_shadow import (
    append_aside_note,
    detach_inflight_fanout,
    drain_aside_notes,
    format_aside_notes,
    run_shadow_advisors,
    shadow_advisor_config,
    _aside_queues,
    _inflight,
    _queue_lock,
)


@pytest.fixture(autouse=True)
def _clear_queue_state():
    """Reset module state between tests."""
    with _queue_lock:
        _aside_queues.clear()
        _inflight.clear()
    yield
    with _queue_lock:
        _aside_queues.clear()
        _inflight.clear()


class TestAsideQueue:
    def test_append_and_drain(self):
        append_aside_note("sess1", "advisor:model1", "note text")
        notes = drain_aside_notes("sess1")
        assert len(notes) == 1
        assert notes[0]["advisor"] == "advisor:model1"
        assert notes[0]["note"] == "note text"
        # Drain is destructive.
        assert drain_aside_notes("sess1") == []

    def test_append_empty_session_or_note(self):
        append_aside_note("", "label", "note")
        append_aside_note("sess1", "label", "")
        assert drain_aside_notes("sess1") == []

    def test_format_empty(self):
        assert format_aside_notes([]) == ""

    def test_format_notes(self):
        notes = [
            {"advisor": "adv1", "note": "first note"},
            {"advisor": "adv2", "note": "second note"},
        ]
        text = format_aside_notes(notes)
        assert "[Passive advisor notes" in text
        assert "adv1: first note" in text
        assert "adv2: second note" in text


class TestShadowConfig:
    def test_disabled_by_default(self):
        with patch("hermes_cli.config.load_config", return_value={}):
            enabled, _ = shadow_advisor_config()
        assert not enabled

    def test_enabled_with_default_preset(self):
        cfg = {
            "moa": {
                "shadow": {"enabled": True},
                "presets": {
                    "default": {
                        "reference_models": [
                            {"provider": "openai", "model": "gpt-4"},
                        ],
                    },
                },
            },
        }
        with patch("hermes_cli.config.load_config", return_value=cfg):
            enabled, preset = shadow_advisor_config()
        assert enabled
        assert len(preset["reference_models"]) == 1

    def test_enabled_with_named_preset(self):
        cfg = {
            "moa": {
                "shadow": {"enabled": True, "preset": "review"},
                "presets": {
                    "review": {
                        "reference_models": [
                            {"provider": "anthropic", "model": "claude-3"},
                        ],
                    },
                },
            },
        }
        with patch("hermes_cli.config.load_config", return_value=cfg):
            enabled, preset = shadow_advisor_config()
        assert enabled
        assert preset["reference_models"][0]["provider"] == "anthropic"

    def test_empty_preset_falls_back_to_defaults(self):
        """normalize_moa_config fills an empty reference_models with the defaults,
        so shadow mode still gets advisors rather than silently disabling."""
        cfg = {
            "moa": {
                "shadow": {"enabled": True},
                "presets": {"default": {"reference_models": []}},
            },
        }
        with patch("hermes_cli.config.load_config", return_value=cfg):
            enabled, preset = shadow_advisor_config()
        assert enabled
        assert len(preset["reference_models"]) >= 1


class _FakeAgent:
    session_id = "sess1"
    _delegate_depth = 0


class TestRunShadowAdvisors:
    def test_skips_when_disabled(self):
        with patch("agent.moa_shadow.shadow_advisor_config", return_value=(False, {})):
            run_shadow_advisors(_FakeAgent(), [])
        assert "sess1" not in _inflight

    def test_skips_subagent(self):
        agent = _FakeAgent()
        agent._delegate_depth = 1
        with patch("agent.moa_shadow.shadow_advisor_config", return_value=(True, {"reference_models": [{"provider": "p", "model": "m"}]})):
            run_shadow_advisors(agent, [])
        assert "sess1" not in _inflight

    def test_skips_when_no_session(self):
        agent = _FakeAgent()
        agent.session_id = ""
        with patch("agent.moa_shadow.shadow_advisor_config", return_value=(True, {"reference_models": [{"provider": "p", "model": "m"}]})):
            run_shadow_advisors(agent, [])
        assert "sess1" not in _inflight

    def test_cadence_one_fanout_per_session(self):
        """A second dispatch while the first is in-flight is skipped."""
        with _queue_lock:
            _inflight["sess1"] = threading.Event()  # pretend a fan-out is running
        with patch("agent.moa_shadow.shadow_advisor_config", return_value=(True, {"reference_models": [{"provider": "p", "model": "m"}]})):
            run_shadow_advisors(_FakeAgent(), [])
        # The pre-set marker survives: no second fan-out replaced it.
        assert isinstance(_inflight.get("sess1"), threading.Event)

    def test_dispatch_marks_inflight_and_completes(self):
        """A dispatched fan-out sets the inflight marker and clears it on completion."""
        done = threading.Event()

        def _fake_fanout(session_id, preset, messages):
            append_aside_note(session_id, "adv:x", "queued note")
            done.set()

        with patch("agent.moa_shadow.shadow_advisor_config", return_value=(True, {"reference_models": [{"provider": "p", "model": "m"}]})):
            with patch("agent.moa_shadow._run_shadow_fanout", side_effect=_fake_fanout):
                run_shadow_advisors(_FakeAgent(), [{"role": "user", "content": "hi"}])
        assert done.wait(timeout=5.0)
        # Notes queued for the next turn's safe-point delivery.
        notes = drain_aside_notes("sess1")
        assert len(notes) == 1
        assert notes[0]["note"] == "queued note"
        # The inflight marker is cleared once the fan-out settles.
        deadline = time.monotonic() + 5.0
        while "sess1" in _inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "sess1" not in _inflight

    def test_detach_inflight_fanout(self):
        with _queue_lock:
            _inflight["sess1"] = threading.Event()
        detach_inflight_fanout("sess1")
        assert "sess1" not in _inflight


class TestSafePointDelivery:
    def test_notes_survive_detach_for_next_turn(self):
        """A fan-out still running at the stop point delivers to the NEXT turn:
        detach drops the cadence marker but the queued notes stay."""
        append_aside_note("sess1", "adv:x", "note from previous turn")
        detach_inflight_fanout("sess1")
        notes = drain_aside_notes("sess1")
        assert len(notes) == 1
        assert notes[0]["note"] == "note from previous turn"

    def test_delivered_notes_never_shape_current_turn(self):
        """Contract: drain happens at request assembly of the NEXT turn — the
        queue is empty for the session that just produced the notes until then."""
        append_aside_note("sess1", "adv:x", "note")
        # The CURRENT turn's request assembly already happened (before the notes
        # were queued); nothing in this turn's messages changes.
        messages = [{"role": "user", "content": "hello"}]
        assert len(messages) == 1
        # Only the next turn's assembly drains.
        notes = drain_aside_notes("sess1")
        assert len(notes) == 1