"""Steering rule registry core (level B phase 1).

Declarative soft-steering rules — ``condition(state) -> text`` — evaluated in
two existing seams (post-tool-batch finalize and pre-API iteration prep), with
a per-agent cooldown/once-per-state ledger and a hard per-evaluation budget
(``MAX_INSERTS_PER_TURN`` / ``MAX_TOKENS_PER_TURN`` in ``agent/context_steer.py``)
so re-injection can never scale with tool-call count (issue #32057 lesson).

Row formatting goes through the level-A channel only: ``context_steer.steer_row``
(``[hermes-steer …]`` marker first line, wrapped in ``<system-reminder>`` when
``steering_reminders_enabled`` is on). No new message format is introduced.

Fail-closed: with ``steering.enabled`` off (the default) no seam calls into this
module, seed rules keep their legacy direct paths, and messages are
byte-identical to the pre-registry behavior.

Level C hardening: a per-phase cap of one soft insert (losers are logged and
buffered as ``suppressed``), optional per-rule fact fingerprints
(``Rule.signature``) keying the ledger so a NEW fact can fire before an older
one's cooldown expires, ``Rule.survives_compaction=False`` rules getting their
ledger entries dropped after a compaction pass, and a per-turn observability
buffer ``agent._steering`` surfaced as ``result["steering"]``.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Callable

from agent import context_steer

logger = logging.getLogger(__name__)

SCOPE_TOOL_BATCH = "tool_batch"
SCOPE_PRE_API = "pre_api"

# Ledger slot recording the last firing of a rule in ANY state; used for the
# plain cooldown check. Once-per-state dedup uses the real state hash instead.
COOLDOWN_KEY = ""


@dataclass(frozen=True)
class Rule:
    """One soft steering rule. ``when``/``text`` must be pure reads of the state
    view — rules never mutate messages or agent counters."""

    id: str
    kind: str
    scope: str  # SCOPE_TOOL_BATCH | SCOPE_PRE_API
    when: Callable[[SteeringState], bool]
    # None only for deliver-style migrated latches (see ``deliver``).
    text: Callable[[SteeringState], str | None] | None = None
    # Marker spelling from context_steer.LEVELS ("trusted" | "user-attested").
    level: str = "trusted"
    priority: int = 100
    cooldown_turns: int = 0
    once_per_state: bool = False
    # Provenance, e.g. "seed-migrated:agent.steer_repeat".
    origin: str | None = None
    # Custom delivery for migrated latch-shaped features whose insertion channel
    # differs from a standalone steer row (appends to the newest tool-row). The
    # callable returns True when it fired; condition/text/append/latch stay in
    # the original function so migrated behavior cannot drift.
    deliver: Callable[[SteeringState], bool] | None = None
    # Natural fact fingerprint: when set, the ledger is keyed by
    # ``(id, signature(state))`` instead of the raw state hash, so a NEW fact
    # (e.g. a fresh failure streak) fires before an older fact's cooldown expires.
    signature: Callable[[SteeringState], str] | None = None
    # False: this rule's inserts are expected to die in compaction; after a
    # compression pass its ledger entries are dropped so it may fire again.
    survives_compaction: bool = True


class SteeringState:
    """Read-only view over ``messages`` and the agent's existing counters.

    Failure streaks are read straight from the guardrails controller (its
    ``exact_failure_streaks()`` already returns a copy); the iteration counter is
    the agent's API-call count. Nothing here writes through.
    """

    def __init__(self, agent: Any, messages: list):
        self.agent = agent
        self.messages = messages

    @property
    def iteration(self) -> int:
        return int(getattr(self.agent, "_api_call_count", 0) or 0)

    def failure_streaks(self) -> dict:
        guardrails = getattr(self.agent, "_tool_guardrails", None)
        if guardrails is None:
            return {}
        return dict(guardrails.exact_failure_streaks())

    def last_tool_results(self, n: int = 5) -> list[str]:
        """The newest *n* tool-result contents, oldest first."""
        out: list[str] = []
        for msg in reversed(self.messages):
            if isinstance(msg, dict) and msg.get("role") == "tool":
                out.append(msg.get("content") or "")
                if len(out) >= n:
                    break
        out.reverse()
        return out


def state_hash(rule: Rule, text: str) -> str:
    """sha1 over the rule identity plus the relevant payload (the formatted text;
    deliver-style rules hash their id only)."""
    return hashlib.sha1(f"{rule.id}\x00{text}".encode()).hexdigest()


def master_enabled() -> bool:
    """``steering.enabled`` — registry master gate, default OFF, fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("steering") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable the registry
        return False


def rule_overrides(rule_id: str) -> dict:
    """Optional per-rule override block ``steering.rules[rule_id]``."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        rules = (cfg.get("steering") or {}).get("rules") or {}
        override = rules.get(rule_id) or {}
        return override if isinstance(override, dict) else {}
    except Exception:  # health: allow BLE001 -- fail-closed config boundary
        return {}


def _ledger(agent: Any) -> dict:
    ledger = getattr(agent, "_steering_ledger", None)
    if not isinstance(ledger, dict):
        ledger = {}
        agent._steering_ledger = ledger
    return ledger


def evaluate_and_format(rules: list[Rule], state: SteeringState) -> list[tuple[Rule, str]]:
    """Select the rules that may fire now: priority-sorted (stable — ties keep
    registration order), capped by the per-phase soft-insert cap and the
    per-turn insert and token budgets.

    Pure selection: the ledger is consulted here but written only on actual
    insertion (a firing skipped by the seam's alternation guard must not consume
    its cooldown). Deliver-style rules are returned with text ``None``.
    """
    return _select(rules, state)[0]


def _select(
    rules: list[Rule], state: SteeringState
) -> tuple[list[tuple[Rule, str]], list[Rule]]:
    """Selection core of :func:`evaluate_and_format`; also returns the soft rules
    suppressed by the phase cap (C1) so callers can log/buffer them."""
    ledger = _ledger(state.agent)
    iteration = state.iteration
    candidates: list[tuple[Rule, str | None]] = []
    for rule in sorted(rules, key=lambda r: -r.priority):
        overrides = rule_overrides(rule.id)
        if overrides.get("enabled") is False:
            continue
        try:
            if not rule.when(state):
                continue
        except Exception:  # health: allow BLE001 -- a broken rule predicate must never break the turn
            logger.debug("steer rule %s: when() raised, skipping", rule.id, exc_info=True)
            continue
        # Fact fingerprint (C2): when the rule declares one, cooldown and
        # once-per-state gate per fact, so a new fact fires immediately.
        fingerprint: str | None = None
        if rule.signature is not None:
            try:
                fingerprint = rule.signature(state)
            except Exception:  # health: allow BLE001 -- a broken signature must never break the turn
                logger.debug("steer rule %s: signature() raised, skipping", rule.id, exc_info=True)
                continue
        cooldown = overrides.get("cooldown_turns", rule.cooldown_turns)
        if isinstance(cooldown, int) and cooldown > 0:
            gate_key = (rule.id, COOLDOWN_KEY) if fingerprint is None else (rule.id, fingerprint)
            last_any = ledger.get(gate_key)
            if last_any is not None and iteration - last_any < cooldown:
                continue
        if rule.deliver is not None:
            candidates.append((rule, None))
            continue
        try:
            text = rule.text(state) if rule.text is not None else None
        except Exception:  # health: allow BLE001 -- a broken rule text must never break the turn
            logger.debug("steer rule %s: text() raised, skipping", rule.id, exc_info=True)
            continue
        if not text:
            continue
        dedup_key = (rule.id, state_hash(rule, text)) if fingerprint is None else (rule.id, fingerprint)
        if rule.once_per_state and dedup_key in ledger:
            continue
        candidates.append((rule, text))

    selected: list[tuple[Rule, str]] = []
    suppressed: list[Rule] = []
    soft_left = context_steer.MAX_SOFT_INSERTS_PER_PHASE
    tokens_left = context_steer.MAX_TOKENS_PER_TURN
    for rule, text in candidates[: context_steer.MAX_INSERTS_PER_TURN]:
        if text is None:  # deliver-style: cost bounded by its own append logic
            selected.append((rule, ""))
            continue
        if soft_left <= 0:
            suppressed.append(rule)
            continue
        cost = (len(text) + 3) // 4
        if cost > tokens_left:
            continue
        tokens_left -= cost
        soft_left -= 1
        selected.append((rule, text))
    return selected, suppressed


def reset_after_compaction(agent: Any) -> int:
    """SteeringLedger post-compaction reset (C3): rules declared
    ``survives_compaction=False`` had their inserts summarized away by the
    compression pass just committed, so their ledger entries (cooldown and fact
    keys alike) are dropped and they may fire again immediately.

    Returns the number of dropped entries; ``0`` when there is nothing to reset
    (no ledger, or every known rule survives compaction).
    """
    from agent.steering_rules_registry import SEED_RULES
    doomed = {rule.id for rule in SEED_RULES if not rule.survives_compaction}
    if not doomed:
        return 0
    ledger = getattr(agent, "_steering_ledger", None) if agent is not None else None
    if not isinstance(ledger, dict):
        return 0
    stale = [key for key in ledger if key[0] in doomed]
    for key in stale:
        del ledger[key]
    return len(stale)


def _record(agent: Any, rule: Rule, text: str, iteration: int, state: SteeringState) -> None:
    ledger = _ledger(agent)
    h = state_hash(rule, text)
    if rule.signature is None:
        ledger[(rule.id, COOLDOWN_KEY)] = iteration
        ledger[(rule.id, h)] = iteration
        fact_key = h
    else:
        # Fingerprinted rule: the fact key IS the cooldown slot (C2); no plain
        # last-fired entry — refiring is gated per fact only.
        try:
            fact_key = rule.signature(state)
        except Exception:  # health: allow BLE001 -- unrecordable fingerprint degrades to the hash key
            fact_key = h
        ledger[(rule.id, fact_key)] = iteration
    logger.info(
        "steer rule %s fired iter=%d chars=%d state=%s",
        rule.id, iteration, len(text), fact_key[:8],
    )


def _apply(
    agent: Any, messages: list, firings: list[tuple[Rule, str]], state: SteeringState
) -> list[Rule]:
    """Insert the selected firings. Standalone user rows go after the last
    tool-row (level-A seam decision); if the tail is already a user row, the
    steer-row firings are skipped whole — the cooldown re-fires later. Deliver-
    style rules append to tool-row content and do not touch alternation.

    Returns the rules actually applied (inserted / delivered)."""
    last = messages[-1] if messages else None
    tail_allows_user_row = not (isinstance(last, dict) and last.get("role") == "user")
    iteration = state.iteration
    applied: list[Rule] = []
    for rule, text in firings:
        if rule.deliver is not None:
            if rule.deliver(state):
                _record(agent, rule, "", iteration, state)
                applied.append(rule)
            continue
        if not tail_allows_user_row:
            continue
        messages.append(context_steer.steer_row(text, rule.level, rule.kind))
        _record(agent, rule, text, iteration, state)
        applied.append(rule)
    return applied


def _evaluate(agent: Any, messages: list, scope: str) -> None:
    from agent.steering_rules_registry import rules_for_scope
    state = SteeringState(agent, messages)
    firings, suppressed = _select(rules_for_scope(scope), state)
    applied = _apply(agent, messages, firings, state) if firings else []
    if not suppressed and not applied:
        return
    events = _events(agent)
    iteration = state.iteration
    for rule in applied:
        events.append({"rule": rule.id, "phase": scope, "action": "fired",
                       "iter": iteration, "kind": rule.kind})
    for rule in suppressed:
        logger.info("steering: suppressed rule=%s phase=%s reason=phase-cap", rule.id, scope)
        events.append({"rule": rule.id, "phase": scope, "action": "suppressed",
                       "iter": iteration, "kind": rule.kind})


def _events(agent: Any) -> list:
    """Per-turn observability buffer (C4), read by turn_finalizer as
    ``result["steering"]`` and cleared there for the next turn."""
    events = getattr(agent, "_steering", None)
    if not isinstance(events, list):
        events = []
        agent._steering = events
    return events


def evaluate_tool_batch(agent: Any, messages: list) -> None:
    """Seam entry for ``_finalize_tool_batch`` (post-tool-batch rules)."""
    if not master_enabled():
        return
    _evaluate(agent, messages, SCOPE_TOOL_BATCH)


def evaluate_pre_api(agent: Any, messages: list) -> None:
    """Seam entry for ``prepare_iteration`` (pre-API rules)."""
    if not master_enabled():
        return
    _evaluate(agent, messages, SCOPE_PRE_API)
