"""Seed rules for the steering registry (level B phase 1): migrations only.

Two seed rules are migrated from their pre-registry implementations WITHOUT
behavior change (PLAN-v2 §3: the registry's seed is a migration; everything new
arrives via the offline inductor, which is out of scope here):

* ``steer-repeat`` — the SteerRepeat injection (agent/steer_repeat.py). Its
  legacy call path in ``_finalize_tool_batch`` is kept verbatim and used
  whenever the registry master is off; under the master this rule reproduces
  the same row byte-for-byte (same threshold, same template, same pick of the
  lowest ``(tool_name, args_hash)`` streak at the threshold).
* ``budget-wrapup`` — the one-shot context-threshold nudge added in level A
  (A4; latch-shaped like conversation_loop's run-budget wrap-up). The rule
  delegates to the original injector, so condition, text, append channel and
  latch attribute cannot drift.

Each rule carries ``origin='seed-migrated:<module>'``.
"""

from __future__ import annotations

from agent import context_steer
from agent.steering_rules import Rule, SCOPE_PRE_API, SCOPE_TOOL_BATCH, SteeringState


# ── steer-repeat (seed-migrated: agent/steer_repeat.py) ─────────────────────

def _steer_repeat_when(state: SteeringState) -> bool:
    # Same gates as the legacy direct path: channel master AND feature flag.
    if not (context_steer.enabled() and _steer_repeat_enabled()):
        return False
    return _steer_repeat_pick(state) is not None


def _steer_repeat_enabled() -> bool:
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return bool((cfg.get("steer_repeat") or {}).get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary
        return False


def _steer_repeat_pick(state: SteeringState):
    """The deterministic legacy pick: lowest ``(tool_name, args_hash)`` among the
    signatures sitting exactly at the threshold (the ``==`` comparison IS the
    per-batch transition detector — see steer_repeat.maybe_inject)."""
    from agent.steer_repeat import THRESHOLD
    streaks = state.failure_streaks()
    triggered = sorted(
        (sig for sig, count in streaks.items() if count == THRESHOLD),
        key=lambda sig: (sig.tool_name, sig.args_hash),
    )
    return triggered[0] if triggered else None


def _steer_repeat_text(state: SteeringState) -> str | None:
    from agent.steer_repeat import THRESHOLD, remind_text
    sig = _steer_repeat_pick(state)
    if sig is None:
        return None
    return context_steer.trim_to_budget(remind_text(sig.tool_name, THRESHOLD))


def _steer_repeat_signature(state: SteeringState) -> str:
    """Fact fingerprint (C2): the deterministic pick's ``(tool_name, args_hash)``.
    A NEW streak reaching the threshold is a new fact and may fire before an
    older fact's cooldown expires."""
    pick = _steer_repeat_pick(state)
    return f"{pick.tool_name}:{pick.args_hash}" if pick is not None else ""


STEER_REPEAT_RULE = Rule(
    id="steer-repeat",
    kind="repeat-failure",
    scope=SCOPE_TOOL_BATCH,
    when=_steer_repeat_when,
    text=_steer_repeat_text,
    level="trusted",
    priority=100,
    signature=_steer_repeat_signature,
    origin="seed-migrated:agent.steer_repeat",
)


# ── budget-wrapup (seed-migrated: agent/turn_iteration_prep.py, A4 latch) ───

def _budget_wrapup_when(_state: SteeringState) -> bool:
    # Cheap pre-check only; condition/text/append/latch stay inside the original
    # injector, which ``deliver`` calls — zero drift by construction.
    return context_steer.steering_flag("steering_context_threshold_nudge")


def _budget_wrapup_deliver(state: SteeringState) -> bool:
    from agent.turn_iteration_prep import _maybe_inject_context_threshold_nudge
    return bool(_maybe_inject_context_threshold_nudge(state.agent, state.messages))


def _budget_wrapup_signature(_state: SteeringState) -> str:
    # Constant fact: "the context crossed its threshold". The A4 latch owns
    # once-per-conversation semantics; the fingerprint only names the fact.
    return "budget:80%"


BUDGET_WRAPUP_RULE = Rule(
    id="budget-wrapup",
    kind="context-threshold",
    scope=SCOPE_PRE_API,
    when=_budget_wrapup_when,
    text=None,
    deliver=_budget_wrapup_deliver,
    priority=100,
    signature=_budget_wrapup_signature,
    origin="seed-migrated:agent.turn_iteration_prep",
)


SEED_RULES: tuple[Rule, ...] = (STEER_REPEAT_RULE, BUDGET_WRAPUP_RULE)


def rules_for_scope(scope: str) -> list[Rule]:
    """Registry rules for one seam, in stable registration order."""
    return [rule for rule in SEED_RULES if rule.scope == scope]
