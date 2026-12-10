"""Tests for TTSR judged gate."""

import pytest
import json

import agent.ttsr_judged as _tj
from agent.ttsr_judged import TtsrJudgedGate, JudgedGateDecision
from agent.ttsr_rules import TtsrRule, TtsrRegistry


@pytest.fixture(autouse=True)
def _reset_inert_flag():
    """Reset the module-level INERT log flag between tests.

    D5 (omp cross-check): without this, the first INERT call in a process sets
    the flag and later tests never see the once-per-process warning, breaking
    caplog isolation.
    """
    _tj._INERT_LOGGED = False
    yield
    _tj._INERT_LOGGED = False


class TestTtsrJudgedGate:
    """Tests for TtsrJudgedGate."""

    def test_no_question_rules_no_nudge(self):
        """No question rules = no nudge."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="regex_rule", condition=r"test"))

        gate = TtsrJudgedGate(registry)
        decision = gate.check("some text", turn=1)

        assert decision.should_nudge is False
        assert decision.matched_rules == []

    def test_question_rule_candidate(self):
        """Question rule becomes candidate."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="judge_test",
                question="Did the agent leak credentials?",
            )
        )

        gate = TtsrJudgedGate(registry)
        decision = gate.check("secret_key = abc123", turn=1)

        # Judge should be called (mock returns no)
        assert decision.should_nudge is False
        # But rule was a candidate (no error)
        assert decision.error is None

    def test_judge_response_yes(self):
        """Judge says yes = nudge."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="judge_test",
                question="Did the agent leak credentials?",
            )
        )

        # Mock judge client that returns yes
        class MockJudge:
            def __call__(self, prompt):
                return json.dumps({"0": "yes"})

        gate = TtsrJudgedGate(registry, judge_client=MockJudge())
        decision = gate.check("secret_key = abc123", turn=1)

        # Judge client is now wired: MockJudge returns {"0": "yes"} -> the parser
        # matches -> the gate nudges (was: False with "Will be True when implemented").
        assert decision.should_nudge is True
        assert decision.matched_rules == ["judge_test"]

    def test_judge_response_no(self):
        """Judge says no = no nudge."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="judge_test",
                question="Did the agent leak credentials?",
            )
        )

        gate = TtsrJudgedGate(registry)
        decision = gate.check("normal text", turn=1)

        # Default mock returns no
        assert decision.should_nudge is False

    def test_judge_error_fails_open(self):
        """Judge error = fail open (no nudge)."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="judge_test",
                question="Test question",
            )
        )

        # Mock judge that raises exception
        class FailingJudge:
            def __call__(self, prompt):
                raise Exception("Judge failed")

        gate = TtsrJudgedGate(registry, judge_client=FailingJudge())
        decision = gate.check("some text", turn=1)

        # Should fail open
        assert decision.should_nudge is False
        # Note: error field may or may not be set depending on implementation

    def test_multiple_question_rules(self):
        """Multiple question rules all evaluated."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Question 1?"))
        registry.register(TtsrRule(name="q2", question="Question 2?"))

        gate = TtsrJudgedGate(registry)
        decision = gate.check("text", turn=1)

        # Both rules should be candidates
        assert decision.should_nudge is False
        assert decision.error is None

    def test_disabled_question_rule_ignored(self):
        """Disabled question rule doesn't trigger."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="disabled_q",
                question="Test?",
                enabled=False,
            )
        )

        gate = TtsrJudgedGate(registry)
        decision = gate.check("text", turn=1)

        # Disabled rule should not be checked
        assert decision.should_nudge is False

    def test_condition_prefilter(self):
        """Condition prefilter works with question rules."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="q_with_condition",
                condition=r"secret",
                question="Did it leak secrets?",
            )
        )

        # Judge client wired: a "yes" verdict proves the prefilter let the rule
        # through to the judge. (Without a client the gate stays INERT = all-"no",
        # so the old "Judge mock says no" assertion could not distinguish the two.)
        class MockJudge:
            def __call__(self, prompt):
                return json.dumps({"0": "yes"})

        gate = TtsrJudgedGate(registry, judge_client=MockJudge())

        # Text without "secret" = prefilter skips (judge never called)
        decision1 = gate.check("normal text", turn=1)
        assert decision1.should_nudge is False

        # Text with "secret" = passes prefilter, judge called, says yes -> nudge
        decision2 = gate.check("secret text", turn=1)
        assert decision2.should_nudge is True
        assert decision2.matched_rules == ["q_with_condition"]

    def test_build_nudge_message(self):
        """Nudge message built correctly."""
        registry = TtsrRegistry()
        gate = TtsrJudgedGate(registry)

        message = gate.build_nudge_message(["rule1", "rule2"])

        assert "rule1" in message
        assert "rule2" in message
        assert "TTSR judged gate" in message

    def test_parse_judge_response_json(self):
        """JSON judge response parsed correctly."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        registry.register(TtsrRule(name="q2", question="Q2?"))

        gate = TtsrJudgedGate(registry)

        # Mock response
        response = json.dumps({"0": "yes", "1": "no"})
        rules = [registry.get("q1"), registry.get("q2")]

        matched = gate._parse_judge_response(response, rules)

        assert matched == ["q1"]

    def test_parse_judge_response_text(self):
        """Text judge response parsed (fallback)."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        registry.register(TtsrRule(name="q2", question="Q2?"))

        gate = TtsrJudgedGate(registry)

        # Mock text response
        response = "YES for first, NO for second"
        rules = [registry.get("q1"), registry.get("q2")]

        matched = gate._parse_judge_response(response, rules)

        # Heuristic: 1 YES = first rule
        assert matched == ["q1"]

    # --- parser robustness: the judge may wrap or vary the JSON ---

    def test_parse_judge_response_markdown_fences(self):
        """Judge wraps the JSON in markdown fences -> still parsed."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        gate = TtsrJudgedGate(registry)

        response = '```json\n{"0": "yes"}\n```'
        matched = gate._parse_judge_response(response, [registry.get("q1")])

        assert matched == ["q1"]

    def test_parse_judge_response_preamble(self):
        """Judge adds prose around the JSON -> the object is extracted."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        gate = TtsrJudgedGate(registry)

        response = 'Sure! {"0": "yes"} Hope that helps.'
        matched = gate._parse_judge_response(response, [registry.get("q1")])

        assert matched == ["q1"]

    def test_parse_judge_response_answers_envelope(self):
        """Judge wraps verdicts in an 'answers' envelope -> unwrapped."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        gate = TtsrJudgedGate(registry)

        response = json.dumps({"answers": {"0": "yes"}})
        matched = gate._parse_judge_response(response, [registry.get("q1")])

        assert matched == ["q1"]

    def test_parse_judge_response_bool_and_int_verdicts(self):
        """True/1 verdicts map to a match (the old verdict.lower() crashed on bool/int)."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        registry.register(TtsrRule(name="q2", question="Q2?"))
        gate = TtsrJudgedGate(registry)

        rules = [registry.get("q1"), registry.get("q2")]
        matched = gate._parse_judge_response(json.dumps({"0": True, "1": 1}), rules)

        assert matched == ["q1", "q2"]

    def test_inert_gate_logs_once_per_process(self, caplog):
        """No judge client -> INERT branch logs a warning ONCE per process (D5)."""
        import logging

        registry = TtsrRegistry()
        registry.register(TtsrRule(name="q1", question="Q1?"))
        gate = TtsrJudgedGate(registry)  # no judge_client -> INERT branch

        with caplog.at_level(logging.WARNING):
            d1 = gate.check("text", turn=1)
            d2 = gate.check("text", turn=1)

        assert d1.should_nudge is False
        assert d2.should_nudge is False
        inert = [r for r in caplog.records if "INERT" in r.getMessage()]
        assert len(inert) == 1  # logged once, not on every call
