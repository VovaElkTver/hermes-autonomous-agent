"""Content gate for advisor (aside) notes — rejection criteria with declared verdicts.

Every fixture carries its expected verdict (``id`` names the criterion). The gate sits
on both sides of the B1 aside queue: producer entry (``moa_shadow.append_aside_note``)
and delivery (``advisor_note_gate.filter_deliverable_notes``, called from
``turn_request_assembly``). It is content validation — the encoding sanitizers
(``_sanitize_api_messages`` / ``_sanitize_messages_surrogates``) are untouched by it.
"""

from __future__ import annotations

import logging

import pytest

from agent import moa_shadow
from agent.advisor_note_gate import (
    MAX_ADVISOR_NOTE_CHARS,
    filter_deliverable_notes,
    validate_advisor_note,
)
from agent.moa_shadow import _aside_queues, _queue_lock

# ── known-bad fixtures: (note, expected reason) ─────────────────────────────
BAD_FIXTURES = [
    # raw tool-call text (the 10.12 live-tick shape)
    pytest.param('<tool_call>{"name": "read_file", "arguments": {"path": "x.py"}}</tool_call>',
                 "tool-call-text", id="raw-tool-call-xml"),
    pytest.param("I will read the file now. <tool_call>read_file",
                 "tool-call-text", id="tool-call-wrapper-in-prose"),
    pytest.param('{"name": "search", "arguments": {"query": "hermes"}}',
                 "tool-call-text", id="call-envelope-json"),
    # broken / truncated JSON
    pytest.param('{"tip": "check the config", "items": [1, 2',
                 "broken-json", id="truncated-json-object"),
    pytest.param('{"advice": "keep the prefix stable"',
                 "broken-json", id="json-cut-mid-object"),
    pytest.param("[1, 2, 3",
                 "broken-json", id="truncated-json-array"),
    # whole JSON blob: machine artifact, not advice
    pytest.param('{"result": [{"ok": true}], "count": 1}',
                 "json-blob", id="parseable-json-blob"),
    # control characters
    pytest.param("advice\x00with NUL", "control-chars", id="nul-byte"),
    pytest.param("clean\x1ftext", "control-chars", id="unit-separator"),
    # excessive length
    pytest.param("a" * 50_000, "too-long", id="fifty-k-dump"),
    pytest.param("ab" * (MAX_ADVISOR_NOTE_CHARS + 1), "too-long", id="one-char-over-limit"),
    # empty / contraption junk
    pytest.param("", "empty", id="empty-string"),
    pytest.param("   \n\t ", "empty", id="whitespace-only"),
    pytest.param("!!! ??? ... ***", "no-content", id="punctuation-only"),
    pytest.param("a" * 100, "mush", id="single-char-repetition"),
    pytest.param("ab" * 30, "mush", id="two-char-repetition"),
    # non-text
    pytest.param(None, "not-text", id="none-note"),
    pytest.param(42, "not-text", id="int-note"),
]

# ── clean advisory notes: every one must pass ───────────────────────────────
CLEAN_FIXTURES = [
    pytest.param("Consider pinning the system-prompt prefix: advisor changes mid-conversation "
                 "break KV-cache reuse.", id="plain-prose-advice"),
    pytest.param("Two things to verify:\n- the fan-out cadence is per user turn\n"
                 "- degraded advisors are disclosed loudly", id="multiline-bullet-advice"),
    pytest.param('```json\n{"example": "a fenced code quote is advice-shaped text, not a JSON dump"}\n```',
                 id="fenced-json-quote"),
    pytest.param("The endpoint also serves glm-5.3-flash-dealign; switching is a one-constant "
                 "change in moa_config.", id="advice-naming-json-provider"),
    pytest.param('The model said: {"partial": true — but the advice stands: retry once, then '
                 "fall back to the local endpoint.", id="json-fragment-inside-prose"),
    pytest.param("ab" * (MAX_ADVISOR_NOTE_CHARS // 2 - 5) + "cd", id="at-limit-diverse-text"),
]


@pytest.mark.parametrize("note,reason", BAD_FIXTURES)
def test_bad_notes_rejected_with_declared_verdict(note, reason):
    ok, got = validate_advisor_note(note)
    assert not ok
    assert got == reason


@pytest.mark.parametrize("note", CLEAN_FIXTURES)
def test_clean_advisory_notes_pass(note):
    ok, reason = validate_advisor_note(note)
    assert ok, f"clean note rejected: {reason}"


@pytest.fixture(autouse=True)
def _clear_aside_queues():
    with _queue_lock:
        _aside_queues.clear()
    yield
    with _queue_lock:
        _aside_queues.clear()


class TestProducerGate:
    """moa_shadow.append_aside_note — the queue-entry gate."""

    def test_bad_note_never_queued_and_warns(self, caplog):
        with caplog.at_level(logging.WARNING, logger="agent.moa_shadow"):
            moa_shadow.append_aside_note("sess-gate", "adv:broken", '{"tip": [1, 2')
        assert moa_shadow.drain_aside_notes("sess-gate") == []
        assert any("rejected" in r.message and "broken-json" in r.message for r in caplog.records)

    def test_clean_note_queued(self):
        moa_shadow.append_aside_note("sess-gate", "adv:x", "Consider caching the prompt prefix.")
        notes = moa_shadow.drain_aside_notes("sess-gate")
        assert len(notes) == 1
        assert notes[0]["note"] == "Consider caching the prompt prefix."

    def test_rejection_warning_never_logs_note_content(self, caplog):
        """Notes can echo conversation PII (cf. moa.privacy_filter): the warning carries
        the label and reason code only."""
        secret = "PII-MARKER-9f3k"
        with caplog.at_level(logging.WARNING, logger="agent.moa_shadow"):
            moa_shadow.append_aside_note("sess-gate", "adv:x", f"<tool_call>{secret}</tool_call>")
        assert moa_shadow.drain_aside_notes("sess-gate") == []
        assert secret not in caplog.text


class TestDeliveryGate:
    """filter_deliverable_notes — the last gate before the request copy."""

    def test_mixed_queue_keeps_only_clean(self, caplog):
        notes = [
            {"advisor": "adv:bad", "note": "<tool_call>read_file</tool_call>"},
            {"advisor": "adv:good", "note": "Verify the aside queue drains at a safe point."},
            {"advisor": "adv:junk", "note": "   "},
            "not-a-dict-entry",
        ]
        with caplog.at_level(logging.WARNING, logger="agent.advisor_note_gate"):
            kept = filter_deliverable_notes(notes)
        assert [e["advisor"] for e in kept] == ["adv:good"]
        warnings = [r for r in caplog.records if "rejected at delivery" in r.message]
        assert len(warnings) == 3  # bad + junk + non-dict
        assert any("adv:bad" in r.message for r in warnings)
        assert "read_file" not in caplog.text  # reason codes and labels only, never content

    def test_all_bad_queue_delivers_nothing(self):
        notes = [{"advisor": "adv:x", "note": '{"broken": '}, {"advisor": "adv:y", "note": ""}]
        assert filter_deliverable_notes(notes) == []

    def test_empty_queue(self):
        assert filter_deliverable_notes([]) == []