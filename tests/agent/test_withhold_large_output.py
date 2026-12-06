"""Withhold-large-output gate (PLAN-jcode-changes-v1.md item 4).

Donor pattern (read, not copied):
  * ``jcode-tool-core/src/lib.rs:19`` — ACCEPT_LARGE_OUTPUT_KEY lives outside every
    tool schema (token-cost); the refusal message names it instead.
  * ``jcode-app-core/src/tool/mod.rs:276`` — ``accepts_large_output`` accepts only a
    real JSON ``true`` or the string ``"true"`` (models routinely stringify booleans);
    ``1`` / ``"yes"`` / anything else is absent.
  * ``jcode-app-core/src/tool/mod.rs:287,300`` — OUTPUT_WITHHELD_MARKER prefix;
    WITHHELD_CALLS_PER_SESSION=8 identical-repeat ring (strict-schema providers can
    never send the undeclared key, so an immediate identical repeat is the fallback
    consent).
  * ``jcode-app-core/src/tool/withheld_identity.rs`` — the key is stripped from wire
    params before the request goes out.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.tool_withhold import (
    ACCEPT_LARGE_OUTPUT_KEY,
    OUTPUT_WITHHELD_MARKER,
    WITHHELD_CALLS_PER_SESSION,
    accepts_large_output,
    maybe_withhold,
    strip_accept_large_output,
    token_estimate,
    withheld_call_key,
)

_BIG = "x" * 200_000
_CFG_ON = {"tools": {"withhold_large_output": {"enabled": True, "threshold_chars": 50_000}}}


# ── donor strict-bool rule ────────────────────────────────────────────────


class TestAcceptsLargeOutput:
    @pytest.mark.parametrize("value", [True, "true", " true "])
    def test_real_true_and_stringified_true_accepted(self, value):
        assert accepts_large_output({ACCEPT_LARGE_OUTPUT_KEY: value}) is True

    @pytest.mark.parametrize("value", [1, "yes", "True!", None, False, "false", 0, [], {}])
    def test_everything_else_is_absent(self, value):
        assert accepts_large_output({ACCEPT_LARGE_OUTPUT_KEY: value}) is False

    def test_missing_key_is_absent(self):
        assert accepts_large_output({"path": "x"}) is False

    def test_reads_straight_off_raw_args(self):
        # No typed-args plumbing: the key is inert for the tool itself, read off raw args.
        assert accepts_large_output(json.loads('{"path": "x", "accept_large_output": true}')) is True


class TestWithheldCallKey:
    def test_identity_ignores_the_flag_and_intent(self):
        base = {"path": "src/", "glob": "*.py"}
        assert withheld_call_key("read_file", base) == withheld_call_key(
            "read_file", {**base, ACCEPT_LARGE_OUTPUT_KEY: True}
        )
        assert withheld_call_key("read_file", base) == withheld_call_key("read_file", {**base, "intent": "show me"})

    def test_identity_sees_nested_and_null_values(self):
        assert withheld_call_key("t", {"a": None}) != withheld_call_key("t", {})
        assert withheld_call_key("t", {"a": {"b": 1}}) != withheld_call_key("t", {"a": {"b": 2}})

    def test_tool_name_participates(self):
        assert withheld_call_key("read_file", {"p": 1}) != withheld_call_key("grep", {"p": 1})

    def test_ring_bounded_at_donor_count(self):
        assert WITHHELD_CALLS_PER_SESSION == 8


class TestStripAcceptLargeOutput:
    def test_strips_from_dict_args(self):
        args = {"path": "x", ACCEPT_LARGE_OUTPUT_KEY: True, "glob": "*.py"}
        out = strip_accept_large_output(args)
        assert out == {"path": "x", "glob": "*.py"}
        # Never mutates the caller's dict (the transcript keeps the original).
        assert ACCEPT_LARGE_OUTPUT_KEY in args

    def test_absent_key_returns_same_dict(self):
        args = {"path": "x"}
        assert strip_accept_large_output(args) is args

    def test_non_dict_passes_through(self):
        assert strip_accept_large_output(["not", "a", "dict"]) == ["not", "a", "dict"]

    def test_strips_from_tool_call_wire_form(self):
        # OpenAI-format tool_call with function.arguments as JSON string.
        args = {"path": "x", ACCEPT_LARGE_OUTPUT_KEY: True}
        tc = {
            "id": "c1",
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps(args)},
        }
        out = strip_accept_large_output(tc)
        # The key is gone from the JSON-encoded arguments.
        decoded = json.loads(out["function"]["arguments"])
        assert decoded == {"path": "x"}
        # Original is untouched.
        assert json.loads(tc["function"]["arguments"]) == args

    def test_strips_from_tool_use_input_form(self):
        # Anthropic-format tool_use block with input as dict.
        block = {
            "type": "tool_use",
            "id": "tu1",
            "name": "read_file",
            "input": {"path": "x", ACCEPT_LARGE_OUTPUT_KEY: True},
        }
        out = strip_accept_large_output(block)
        assert out["input"] == {"path": "x"}
        # Original untouched.
        assert ACCEPT_LARGE_OUTPUT_KEY in block["input"]


# ── the gate itself (maybe_withhold) ──────────────────────────────────────


class TestWithholdGate:
    def test_oversized_output_withheld(self):
        agent = SimpleNamespace(session_id="sess-1")
        result = maybe_withhold(agent, "big_reader", {"path": "src"}, _BIG)
        assert isinstance(result, str)
        assert result.startswith(OUTPUT_WITHHELD_MARKER)
        assert ACCEPT_LARGE_OUTPUT_KEY in result  # marker names the opt-in
        assert _BIG not in result
        assert len(result) < 2_000

    def test_small_output_never_withheld(self):
        agent = SimpleNamespace(session_id="sess-2")
        result = maybe_withhold(agent, "reader", {"path": "src"}, "small result")
        assert result == "small result"

    def test_flag_accepts_full_output(self):
        agent = SimpleNamespace(session_id="sess-3")
        args = {"path": "src", ACCEPT_LARGE_OUTPUT_KEY: True}
        result = maybe_withhold(agent, "big_reader", args, _BIG)
        assert result is _BIG  # exact same object, no copy

    def test_stringified_flag_accepted(self):
        agent = SimpleNamespace(session_id="sess-4")
        args = {"path": "src", ACCEPT_LARGE_OUTPUT_KEY: "true"}
        result = maybe_withhold(agent, "big_reader", args, _BIG)
        assert result is _BIG

    def test_identical_repeat_accepts_full_output(self):
        agent = SimpleNamespace(session_id="sess-5")
        args = {"path": "src"}
        # First call: withheld.
        result1 = maybe_withhold(agent, "big_reader", args, _BIG)
        assert result1.startswith(OUTPUT_WITHHELD_MARKER)
        # Identical repeat (no flag) — implicit consent, full output flows.
        result2 = maybe_withhold(agent, "big_reader", args, _BIG)
        assert result2 is _BIG

    def test_disabled_flag_passthrough(self):
        import agent.tool_withhold as tw
        agent = SimpleNamespace(session_id="sess-6")
        with patch.object(tw, "enabled", lambda: False):
            result = maybe_withhold(agent, "big_reader", {"path": "src"}, _BIG)
        assert result is _BIG

    def test_withheld_result_is_not_re_withheld(self):
        # Idempotency: a result that is already the marker text is never re-wrapped.
        agent = SimpleNamespace(session_id="sess-7")
        marker_result = f"{OUTPUT_WITHHELD_MARKER}: already withheld"
        result = maybe_withhold(agent, "big_reader", {"path": "src"}, marker_result)
        assert result is marker_result

    def test_is_error_bypasses_gate(self):
        agent = SimpleNamespace(session_id="sess-8")
        result = maybe_withhold(agent, "big_reader", {"path": "src"}, _BIG, is_error=True)
        assert result is _BIG


class TestTokenEstimate:
    def test_short_text(self):
        assert token_estimate("hello") == 1  # max(1, 5//4)

    def test_big_text(self):
        assert token_estimate(_BIG) > 0

    def test_multimodal_content(self):
        content = [{"kind": "text", "text": _BIG}]
        assert token_estimate(content) > 0


# ── wire strip integration (converters) ──────────────────────────────────


class TestWireStrip:
    def test_accept_key_never_reaches_anthropic_wire(self):
        from agent.anthropic_message_convert import convert_messages_to_anthropic

        messages = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "big_reader",
                            "arguments": json.dumps({"path": "x", ACCEPT_LARGE_OUTPUT_KEY: True}),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "big_reader",
                "content": "ok",
            },
        ]
        _system, converted = convert_messages_to_anthropic(messages, base_url="https://api.anthropic.com")
        # Find the tool_use block in the converted messages.
        tool_use = None
        for msg in converted:
            if isinstance(msg.get("content"), list):
                for block in msg["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_use = block
                        break
        assert tool_use is not None
        assert ACCEPT_LARGE_OUTPUT_KEY not in tool_use["input"]
        assert tool_use["input"] == {"path": "x"}

    def test_accept_key_never_reaches_tool_schemas(self):
        # Token-cost rule: the key is absent from every schema (donor lib.rs:16-19).
        from agent.anthropic_message_convert import convert_tools_to_anthropic
        from agent.tool_withhold import ensure_no_accept_key_in_schema

        schemas = [
            {
                "type": "function",
                "function": {
                    "name": "big_reader",
                    "description": "d",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ]
        converted = convert_tools_to_anthropic(schemas)
        assert ensure_no_accept_key_in_schema(converted) is True