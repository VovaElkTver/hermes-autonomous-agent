"""Canary: the TTSR judged gate inside apply_stop_gates, end-to-end.

Pattern follows tests/test_investigation_hooks.py::_agent_stub. Pre-gates are
neutralised: late-LSP / verify-on-stop / pre-verify are patched to None; the H4
and claim-verify gates are skipped via stub counters. D6 (omp cross-check):
judge_client_from_config is patched at its SOURCE module (agent.ttsr_judge_client)
because turn_stop_gates imports it lazily inside the TTSR block.
"""

import json
from types import SimpleNamespace

import agent.turn_stop_gates as tsg
import agent.ttsr_judge_client as tjc
from agent.ttsr_rules import TtsrRule, TtsrRegistry


class _FakeYesJudge:
    def __call__(self, prompt):
        return json.dumps({"0": "yes"})


def _registry():
    reg = TtsrRegistry()
    reg.register(TtsrRule(name="leak_check", question="Did the agent leak credentials?"))
    return reg


def _stub(registry, monkeypatch, judge):
    for name in ("_late_lsp_verdicts", "_verify_on_stop_nudge", "_pre_verify_nudge"):
        monkeypatch.setattr(tsg, name, lambda *a, **k: None)
    # D6: the TTSR block lazily imports judge_client_from_config from the source
    # module, so patch it there (patching turn_stop_gates would not take effect).
    monkeypatch.setattr(tjc, "judge_client_from_config", lambda: judge)
    return SimpleNamespace(
        session_id="sess-ttsr",
        _session_messages=None,
        _session_db=object(),
        _interim_content_was_streamed=lambda text: False,
        _flush_messages_to_session_db=lambda *a, **k: None,
        _emit_interim_assistant_message=lambda *a, **k: None,
        _emit_diagnostic_status=lambda *a, **k: None,
        _investigation_stop_nudges=1,  # skip the H4 investigation gate
        _claim_verify_nudges=3,  # skip the claim-verify gate
        _ttsr_judged_nudges=0,  # allow the TTSR gate
        _turn_number=1,
        _tool_guardrails=SimpleNamespace(_ttsr_registry=registry),
        model="test-model",
    )


def _verdict(stub, messages, final_msg):
    return tsg.apply_stop_gates(
        stub,
        final_msg,
        final_response="answer",
        messages=messages,
        conversation_history=None,
        pending_verification_response=None,
        pending_verification_response_previewed=None,
    )


def test_ttsr_judged_gate_fires_end_to_end(monkeypatch):
    stub = _stub(_registry(), monkeypatch, _FakeYesJudge())
    messages, final_msg = [], {"role": "assistant", "content": "answer"}

    v = _verdict(stub, messages, final_msg)

    assert v.continue_turn is True
    assert final_msg["finish_reason"] == "ttsr_judged_violation"
    nudge = messages[-1]
    assert nudge["role"] == "user"
    assert nudge["_ttsr_judged_synthetic"] is True
    assert "TTSR judged gate" in nudge["content"]

    # Second attempt in the same session: nudged once, then the gate stays quiet
    # (D4: the budget is a per-session cap, not per-turn — the counter is never reset).
    v2 = _verdict(stub, messages, {"role": "assistant", "content": "answer"})
    assert v2.continue_turn is False


def test_ttsr_judged_gate_inert_without_judge(monkeypatch):
    """factory -> None (ttsr.judge.enabled=false) => INERT gate => turn ends clean."""
    stub = _stub(_registry(), monkeypatch, None)
    messages, final_msg = [], {"role": "assistant", "content": "answer"}

    v = _verdict(stub, messages, final_msg)

    assert v.continue_turn is False
    assert "finish_reason" not in final_msg  # no gate fired
