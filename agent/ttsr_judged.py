"""TTSR judged gate (question rules).

Policy-only, like claim_verify: this module never executes anything.
At the stop point it inspects the candidate answer and, if any question
rules match, makes ONE judge call to decide whether to nudge the model.

Judged layer is model-based (uses auxiliary judge model), unlike the
deterministic regex layer. Budget: one follow-up per turn per gate.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("agent.ttsr_judged")


@dataclass
class JudgedGateDecision:
    """Decision from the judged gate."""

    should_nudge: bool
    matched_rules: list[str]
    judge_response: str | None = None
    error: str | None = None


class TtsrJudgedGate:
    """Judged gate for TTSR question rules.

    Checks question rules after model stops with text response.
    Makes one judge call to evaluate all candidate rules.
    """

    def __init__(
        self,
        ttsr_registry,
        judge_client=None,  # auxiliary judge client (or None to use parent model)
        model: str | None = None,
    ):
        """Initialize judged gate.

        Args:
            ttsr_registry: TtsrRegistry instance.
            judge_client: Auxiliary client for judge model (optional).
            model: Model name for judge (optional).
        """
        self._registry = ttsr_registry
        self._judge_client = judge_client
        self._model = model

    def check(
        self,
        final_text: str,
        turn: int,
        conversation_history: list[dict] | None = None,
    ) -> JudgedGateDecision:
        """Check question rules against final text.

        Args:
            final_text: The model's final text response.
            turn: Current turn number.
            conversation_history: Optional conversation context.

        Returns:
            JudgedGateDecision with nudge decision.
        """
        # Get enabled question rules
        question_rules = [
            rule for rule in self._registry.enabled_rules()
            if rule.question and self._registry.can_inject(rule.name, turn)
        ]

        if not question_rules:
            # No question rules to check
            return JudgedGateDecision(should_nudge=False, matched_rules=[])

        # Prefilter: check if any rule's condition matches (optional)
        candidate_rules = []
        for rule in question_rules:
            if rule.condition:
                # Optional prefilter using regex
                from agent.ttsr_engine import get_engine
                engine = get_engine()
                result = engine.safe_match(rule.condition, final_text, use_prefilter=True)
                if result.matched:
                    candidate_rules.append(rule)
            else:
                # No condition = always candidate
                candidate_rules.append(rule)

        if not candidate_rules:
            # No candidates after prefilter
            return JudgedGateDecision(should_nudge=False, matched_rules=[])

        # Make judge call
        try:
            judge_response = self._call_judge(
                final_text=final_text,
                questions=[rule.question for rule in candidate_rules],
                conversation_history=conversation_history,
            )

            # Parse judge response
            matched_rules = self._parse_judge_response(judge_response, candidate_rules)

            if matched_rules:
                # At least one rule matched - should nudge
                return JudgedGateDecision(
                    should_nudge=True,
                    matched_rules=matched_rules,
                    judge_response=judge_response,
                )
            else:
                # Judge said no rules matched
                return JudgedGateDecision(
                    should_nudge=False,
                    matched_rules=[],
                    judge_response=judge_response,
                )

        except Exception as e:
            # Judge failed - fail open (no nudge)
            logger.error(f"TTSR judged gate error: {e}")
            return JudgedGateDecision(
                should_nudge=False,
                matched_rules=[],
                error=str(e),
            )

    def _call_judge(
        self,
        final_text: str,
        questions: list[str],
        conversation_history: list[dict] | None = None,
    ) -> str:
        """Call judge model to evaluate questions.

        Args:
            final_text: The model's final response.
            questions: List of questions to evaluate.
            conversation_history: Optional context.

        Returns:
            Judge response (JSON or text).
        """
        # Build judge prompt
        questions_text = "\n".join(f"- {q}" for q in questions)

        prompt = f"""Evaluate the following response against these questions:

Response:
{final_text}

Questions:
{questions_text}

For each question, answer YES or NO based on whether the response violates it.
Return a JSON object with question index (0-based) as key and "yes"/"no" as value.

Example: {{"0": "yes", "1": "no"}}
"""

        # If judge client provided, use it
        if self._judge_client:
            # TODO: implement actual judge client call
            # For now, return mock response
            logger.warning("Judge client not implemented, using mock")
            return json.dumps({str(i): "no" for i in range(len(questions))})

        # Fallback: use parent model (not implemented in this phase)
        logger.warning("No judge client available, skipping judged gate")
        return json.dumps({str(i): "no" for i in range(len(questions))})

    def _parse_judge_response(
        self,
        judge_response: str,
        candidate_rules: list,
    ) -> list[str]:
        """Parse judge response and return matched rule names.

        Args:
            judge_response: Judge model response.
            candidate_rules: List of candidate rules.

        Returns:
            List of rule names that matched (yes verdict).
        """
        try:
            # Try JSON parse
            verdicts = json.loads(judge_response)

            matched = []
            for i, rule in enumerate(candidate_rules):
                verdict = verdicts.get(str(i), "no")
                if verdict.lower() in ("yes", "true", "1"):
                    matched.append(rule.name)

            return matched

        except json.JSONDecodeError:
            # Fallback: look for YES/NO patterns in text
            logger.warning(f"Judge response not JSON: {judge_response[:100]}")

            # Simple heuristic: count YES occurrences
            yes_count = judge_response.lower().count("yes")
            if yes_count > 0:
                # Return first N rules where N = yes_count
                return [rule.name for rule in candidate_rules[:yes_count]]

            return []

    def build_nudge_message(self, matched_rules: list[str]) -> str:
        """Build nudge message for matched rules.

        Args:
            matched_rules: List of matched rule names.

        Returns:
            Nudge message text.
        """
        rules_text = ", ".join(matched_rules)
        return (
            f"[TTSR judged gate: rules {rules_text} triggered. "
            f"Review your response and ensure compliance with these rules.]"
        )