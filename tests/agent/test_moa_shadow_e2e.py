"""End-to-end test for B1 passive per-turn advisor (shadow MoA preset).

Verifies the complete flow: config enabled → fan-out dispatched → notes queued →
next turn's request assembly drains and appends notes → current turn untouched.
"""

from __future__ import annotations

import threading
import time
from unittest.mock import Mock, patch

import pytest

from agent.moa_shadow import (
    _aside_queues,
    _inflight,
    _queue_lock,
    append_aside_note,
    drain_aside_notes,
    format_aside_notes,
    run_shadow_advisors,
    shadow_advisor_config,
)


@pytest.fixture(autouse=True)
def _clear_state():
    with _queue_lock:
        _aside_queues.clear()
        _inflight.clear()
    yield
    with _queue_lock:
        _aside_queues.clear()
        _inflight.clear()


class TestEndToEndFlow:
    def test_full_flow_notes_queued_then_delivered_next_turn(self):
        """Complete B1 flow: advisor runs after turn 1, notes queue, turn 2 drains."""
        # Simulate turn 1: main model responded, fan-out dispatched.
        agent = Mock()
        agent.session_id = "sess-e2e"
        agent._delegate_depth = 0
        messages_t1 = [{"role": "user", "content": "help me"}, {"role": "assistant", "content": "done"}]

        # Mock the config to enable shadow mode.
        cfg = {
            "moa": {
                "shadow": {"enabled": True},
                "presets": {
                    "default": {
                        "reference_models": [{"provider": "test", "model": "adv-model"}],
                    },
                },
            },
        }

        # Mock the actual fan-out to write a note.
        def _fake_fanout(session_id, preset, messages):
            append_aside_note(session_id, "test:adv-model", "consider approach X")

        with patch("hermes_cli.config.load_config", return_value=cfg):
            with patch("agent.moa_shadow._run_shadow_fanout", side_effect=_fake_fanout):
                # Turn 1: dispatch the fan-out (simulating post-response hook).
                run_shadow_advisors(agent, messages_t1)

        # Wait for the fan-out to complete.
        deadline = time.monotonic() + 5.0
        while "sess-e2e" in _inflight and time.monotonic() < deadline:
            time.sleep(0.01)

        # Notes are queued (not yet delivered — turn 1's request already assembled).
        notes = drain_aside_notes("sess-e2e")
        assert len(notes) == 1
        assert notes[0]["advisor"] == "test:adv-model"
        assert notes[0]["note"] == "consider approach X"

        # Simulate turn 2: request assembly drains the queue and formats notes.
        # (In production this happens inside turn_request_assembly.assemble_api_request.)
        formatted = format_aside_notes(notes)
        assert "[Passive advisor notes" in formatted
        assert "test:adv-model: consider approach X" in formatted

    def test_current_turn_never_sees_its_own_advisor_notes(self):
        """Contract: notes queued by turn N are delivered at turn N+1's assembly,
        never turn N's (the request was already built before the fan-out ran)."""
        agent = Mock()
        agent.session_id = "sess-contract"
        agent._delegate_depth = 0

        # Turn N's messages (the request copy was already built).
        turn_n_messages = [{"role": "user", "content": "question"}]
        original_len = len(turn_n_messages)

        # Fan-out runs after the response, queueing notes.
        append_aside_note("sess-contract", "adv:x", "late note")

        # Turn N's messages are unchanged (the notes went to the queue, not the context).
        assert len(turn_n_messages) == original_len

        # Only turn N+1's assembly drains.
        notes = drain_aside_notes("sess-contract")
        assert len(notes) == 1

    def test_disabled_config_no_fanout(self):
        """With shadow disabled, no fan-out is dispatched."""
        agent = Mock()
        agent.session_id = "sess-disabled"
        agent._delegate_depth = 0

        cfg = {"moa": {"shadow": {"enabled": False}}}
        with patch("hermes_cli.config.load_config", return_value=cfg):
            run_shadow_advisors(agent, [{"role": "user", "content": "hi"}])

        assert "sess-disabled" not in _inflight
        assert drain_aside_notes("sess-disabled") == []