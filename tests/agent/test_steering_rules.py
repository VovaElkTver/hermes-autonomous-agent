"""Level-B steering rule registry tests.

Contract under test:

* with ``steering.enabled`` off (the default) neither seam entry touches
  messages — byte-identical behavior, seed rules keep their legacy paths;
* ``cooldown_turns`` gates refiring: a rule with cooldown=2 fires at most once
  per 2 iterations while its condition stays true;
* ``once_per_state`` dedups by state hash: identical relevant state yields ONE
  insertion, changed state re-fires;
* the per-evaluation budget holds: many firing rules ⇒ at most
  ``MAX_INSERTS_PER_TURN`` rows per evaluation (anti issue-#32057);
* migrate-parity: the registry-routed SteerRepeat row is byte-equal to the
  legacy direct-path row for the same inputs;
* priority ordering is stable and over-budget low-priority rules are dropped,
  never deferred;
* level C: at most one soft insert per seam evaluation (phase cap, losers
  logged as ``suppressed``), per-rule fact fingerprints keying the ledger,
  ``reset_after_compaction`` letting non-surviving rules re-fire, and the
  per-turn ``result["steering"]`` observability buffer.
"""

from types import SimpleNamespace

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG


def _set_config(monkeypatch, **blocks):
    """Point the readonly config loader at a dict of config blocks."""
    import hermes_cli.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "load_config_readonly", lambda: dict(blocks))


def _sig(tool="read_file", args_hash="h1"):
    from agent.tool_guardrails import ToolCallSignature
    return ToolCallSignature(tool_name=tool, args_hash=args_hash)


def _agent(streaks=None, iteration=7):
    return SimpleNamespace(
        _tool_guardrails=SimpleNamespace(exact_failure_streaks=lambda: dict(streaks or {})),
        _api_call_count=iteration,
        # No-op: the /steer drain has nothing queued in these tests.
        _apply_pending_steer_to_tool_results=lambda messages, num_tools: None,
    )


def _tool_tail(n=1, content="ok"):
    return [
        *( {"role": "tool", "tool_call_id": f"t{i}", "content": content} for i in range(n) )
    ]


def _rule(rule_id="r", *, fired=None, priority=100, cooldown=0, once=False, text="advice",
          survives=True, signature=None):
    """Always-true rule recording its firings into ``fired``. ``text`` may be a
    string or a ``(state) -> str`` callable."""
    from agent.steering_rules import Rule, SCOPE_PRE_API
    fired = fired if fired is not None else []
    text_fn = text if callable(text) else (lambda state, _t=text: _t)
    return Rule(
        id=rule_id, kind="test-kind", scope=SCOPE_PRE_API,
        when=lambda state: True,
        text=text_fn,
        priority=priority, cooldown_turns=cooldown, once_per_state=once,
        signature=signature, survives_compaction=survives,
        origin="test",
    ), fired


# ── master OFF ⇒ byte-identical ──────────────────────────────────────────────


class TestMasterOff:
    def test_default_config_steering_off(self):
        assert DEFAULT_CONFIG["steering"]["enabled"] is False
        assert DEFAULT_CONFIG["steering"]["rules"] == {}

    def test_seam_entries_inert_with_master_off(self, monkeypatch):
        _set_config(monkeypatch)  # no steering block → master off
        from agent.steering_rules import evaluate_pre_api, evaluate_tool_batch

        def build():
            return [{"role": "tool", "tool_call_id": "t1", "content": "ok"}]

        golden = build()
        agent = _agent()
        messages = build()
        evaluate_tool_batch(agent, messages)
        evaluate_pre_api(agent, messages)
        assert messages == golden
        # No ledger state is created on the agent either.
        assert not hasattr(agent, "_steering_ledger")
        # Nor the level-C observability buffer ⇒ finalize_turn adds no key.
        assert not hasattr(agent, "_steering")

    def test_master_off_no_registry_consult(self, monkeypatch):
        """With the master off the registry module must not even be imported by
        the seam entries (fail-closed: no rule code runs)."""
        _set_config(monkeypatch)
        import sys
        from agent.steering_rules import evaluate_pre_api
        evaluate_pre_api(_agent(), _tool_tail())
        assert "agent.steering_rules_registry" not in sys.modules


# ── cooldown ─────────────────────────────────────────────────────────────────


class TestCooldown:
    def test_cooldown_two_fires_every_second_iteration(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, evaluate_and_format

        rule, fired = _rule(cooldown=2)
        agent = _agent(iteration=1)
        for iteration in range(1, 8):
            agent._api_call_count = iteration
            firings = evaluate_and_format([rule], SteeringState(agent, []))
            if firings:
                from agent.steering_rules import _apply
                _apply(agent, [], firings, SteeringState(agent, []))
                fired.append(iteration)
        assert fired == [1, 3, 5, 7]

    def test_override_can_raise_cooldown(self, monkeypatch):
        _set_config(monkeypatch, steering={"enabled": True, "rules": {"r": {"cooldown_turns": 10}}})
        from agent.steering_rules import SteeringState, _apply, evaluate_and_format

        rule, _ = _rule(cooldown=0)
        agent = _agent(iteration=5)
        # First fire records the ledger slot; the override then gates refiring.
        assert len(evaluate_and_format([rule], SteeringState(agent, []))) == 1
        _apply(agent, [], [(rule, "advice")], SteeringState(agent, []))
        agent._api_call_count = 8  # 8 - 5 < 10 ⇒ blocked
        assert evaluate_and_format([rule], SteeringState(agent, [])) == []
        agent._api_call_count = 15  # 15 - 5 >= 10 ⇒ fires
        assert len(evaluate_and_format([rule], SteeringState(agent, []))) == 1


# ── once_per_state ───────────────────────────────────────────────────────────


class TestOncePerState:
    def _evaluate(self, monkeypatch, rule, agent):
        import agent.steering_rules_registry as reg
        monkeypatch.setattr(reg, "SEED_RULES", (rule,))
        from agent.steering_rules import evaluate_pre_api
        messages = _tool_tail(1)
        evaluate_pre_api(agent, messages)
        return messages

    def test_same_state_fires_once(self, monkeypatch):
        _set_config(monkeypatch, steering={"enabled": True})
        rule, _ = _rule(once=True, text="same advice")
        agent = _agent()
        first = self._evaluate(monkeypatch, rule, agent)
        second = self._evaluate(monkeypatch, rule, agent)
        assert len(first) == 2
        # Fresh message list: only the tool row — the identical state is deduped.
        assert len(second) == 1

    def test_changed_state_refires(self, monkeypatch):
        _set_config(monkeypatch, steering={"enabled": True})
        holder = ["advice v1"]
        rule, _ = _rule(once=True, text=lambda state: holder[0])
        agent = _agent()
        first = self._evaluate(monkeypatch, rule, agent)
        holder[0] = "advice v2"
        second = self._evaluate(monkeypatch, rule, agent)
        assert len(first) == 2
        assert len(second) == 2  # fresh list: tool row + the re-fired steer row
        assert "advice v1" in first[-1]["content"]
        assert "advice v2" in second[-1]["content"]


# ── per-turn budget (anti issue-#32057) ──────────────────────────────────────


class TestPerTurnBudget:
    def test_thirty_batches_never_exceed_budget_per_evaluation(self, monkeypatch):
        _set_config(monkeypatch)
        from agent import context_steer
        from agent.steering_rules import evaluate_tool_batch

        rules = [_rule(f"r{i}", priority=100 - i)[0] for i in range(5)]
        import agent.steering_rules_registry as reg
        monkeypatch.setattr(reg, "SEED_RULES", tuple(rules))

        agent = _agent()
        messages = _tool_tail(1)
        for call in range(30):
            messages.append({"role": "tool", "tool_call_id": f"c{call}", "content": "ok"})
            before = len(messages)
            evaluate_tool_batch(agent, messages)
            assert len(messages) - before <= context_steer.MAX_INSERTS_PER_TURN

    def test_over_budget_drops_lowest_priority_without_deferral(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, evaluate_and_format

        rules = [_rule(f"r{i}", priority=priority)[0] for i, priority in enumerate([10, 50, 100, 200, 1])]
        # Level-C phase cap: only the top soft candidate of the evaluation fires;
        # lower-priority ones are suppressed (see TestPhaseCap), never deferred.
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        assert [rule.id for rule, _ in firings] == ["r3"]

    def test_ties_keep_registration_order(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, evaluate_and_format

        rules = [_rule("first", priority=5)[0], _rule("second", priority=5)[0]]
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        assert [rule.id for rule, _ in firings] == ["first"]  # registration order picks the winner

    def test_token_budget_truncates_selection(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.context_steer import MAX_TOKENS_PER_TURN
        from agent.steering_rules import SteeringState, evaluate_and_format

        too_big = "x" * (MAX_TOKENS_PER_TURN * 4 + 8)  # cost > the whole per-turn token budget
        big = "x" * (MAX_TOKENS_PER_TURN * 4 // 2)  # half the per-turn token budget
        rules = [_rule("huge", priority=10, text=too_big)[0], _rule("big1", priority=9, text=big)[0],
                 _rule("small", priority=1, text="tiny")[0]]
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        # The over-budget head is dropped (never deferred); the cheaper next
        # candidate still fires and the phase cap then stops the rest.
        assert [rule.id for rule, _ in firings] == ["big1"]


# ── migrate-parity: steer-repeat through the registry ────────────────────────


class TestSteerRepeatMigrationParity:
    @staticmethod
    def _flags_on(monkeypatch, **extra):
        blocks = {"context_steer": {"enabled": True}, "steer_repeat": {"enabled": True},
                  "steering_reminders_enabled": extra.pop("reminders", False)}
        blocks.update(extra)
        _set_config(monkeypatch, **blocks)

    def _streak_agent(self):
        return _agent(streaks={_sig("read_file", "h1"): 3})

    def _legacy_row(self, monkeypatch, reminders):
        self._flags_on(monkeypatch, reminders=reminders)
        from agent.steer_repeat import maybe_inject
        messages = _tool_tail(1, content="Error: boom")
        maybe_inject(self._streak_agent(), messages)
        return messages

    def _registry_row(self, monkeypatch, reminders):
        self._flags_on(monkeypatch, reminders=reminders, steering={"enabled": True})
        from agent.steering_rules import evaluate_tool_batch
        messages = _tool_tail(1, content="Error: boom")
        evaluate_tool_batch(self._streak_agent(), messages)
        return messages

    @pytest.mark.parametrize("reminders", [False, True], ids=["untagged", "tagged"])
    def test_registry_row_byte_equals_legacy_row(self, monkeypatch, reminders):
        legacy = self._legacy_row(monkeypatch, reminders)
        registry = self._registry_row(monkeypatch, reminders)
        assert len(legacy) == len(registry) == 2
        assert registry[-1]["content"] == legacy[-1]["content"]
        assert registry[-1]["display_kind"] == legacy[-1]["display_kind"] == "context_steer"

    def test_legacy_path_used_when_master_off(self, monkeypatch):
        """Master off ⇒ the seam runs the legacy direct path (row appears with
        only the channel flags on, no steering block at all)."""
        self._flags_on(monkeypatch)
        from agent.tool_executor import _finalize_tool_batch
        agent = self._streak_agent()
        messages = [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "Error: boom"},
        ]
        from tools.budget_config import BudgetConfig
        _finalize_tool_batch(agent, messages, effective_task_id="", num_tools=1,
                             budget=BudgetConfig())
        assert len(messages) == 3
        assert "[hermes-steer level=trusted kind=repeat-failure]" in messages[-1]["content"]

    def test_registry_path_skips_legacy_direct_call(self, monkeypatch):
        """Master on ⇒ exactly one repeat-failure row (no double injection from
        the legacy path also running)."""
        self._flags_on(monkeypatch, steering={"enabled": True})
        from agent.tool_executor import _finalize_tool_batch
        agent = self._streak_agent()
        messages = [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "Error: boom"},
        ]
        from tools.budget_config import BudgetConfig
        _finalize_tool_batch(agent, messages, effective_task_id="", num_tools=1,
                             budget=BudgetConfig())
        repeats = [m for m in messages[2:] if "kind=repeat-failure" in str(m.get("content"))]
        assert len(repeats) == 1


# ── pre-API seam + logging shape ─────────────────────────────────────────────


class TestPreApiSeam:
    def test_pre_api_rule_inserts_user_row_after_tool_row(self, monkeypatch):
        _set_config(monkeypatch, steering={"enabled": True})
        import agent.steering_rules_registry as reg
        rule, _ = _rule("pre")
        monkeypatch.setattr(reg, "SEED_RULES", (rule,))
        from agent.steering_rules import evaluate_pre_api

        messages = _tool_tail(1)
        evaluate_pre_api(_agent(iteration=3), messages)
        assert len(messages) == 2
        assert messages[1]["role"] == "user"
        assert messages[1]["content"].startswith("<system-reminder>") is False  # tag off
        assert messages[1]["content"].startswith("[hermes-steer level=trusted kind=test-kind]")

    def test_firing_logged_with_iteration_chars_state(self, monkeypatch, caplog):
        _set_config(monkeypatch, steering={"enabled": True})
        import agent.steering_rules_registry as reg
        rule, _ = _rule("logged")
        monkeypatch.setattr(reg, "SEED_RULES", (rule,))
        from agent.steering_rules import evaluate_pre_api

        with caplog.at_level("INFO", logger="agent.steering_rules"):
            evaluate_pre_api(_agent(iteration=4), _tool_tail())
        record = next(r for r in caplog.records if "fired" in r.message)
        message = record.getMessage()
        prefix = f"steer rule logged fired iter=4 chars={len('advice')} state="
        assert message.startswith(prefix) and message[len(prefix):] and \
            all(c in "0123456789abcdef" for c in message[len(prefix):])

    def test_budget_wrapup_seed_rule_delegates_to_latch(self, monkeypatch):
        """The migrated A4 latch fires through the registry exactly like the
        direct call: appended to newest tool-row, latched once."""
        _set_config(monkeypatch, steering={"enabled": True},
                    steering_context_threshold_nudge=True)
        import agent.steering_rules_registry as reg
        monkeypatch.setattr(reg, "SEED_RULES", (reg.BUDGET_WRAPUP_RULE,))
        from agent.steering_rules import evaluate_pre_api

        compressor = SimpleNamespace(threshold_tokens=1)
        agent = SimpleNamespace(
            _api_call_count=2, context_compressor=compressor,
            _pressure_with_real_floor=None,
        )
        messages = [{"role": "user", "content": "go"},
                    {"role": "tool", "tool_call_id": "t1", "content": "out"}]
        with pytest.MonkeyPatch.context() as mp:
            from agent import conversation_loop
            mp.setattr(conversation_loop, "_pressure_with_real_floor",
                       lambda compressor, tokens: 999)
            evaluate_pre_api(agent, messages)
        assert any("CONTEXT_THRESHOLD_NUDGE" in str(m.get("content")) or
                   "compaction threshold" in str(m.get("content")) for m in messages)
        assert agent._context_threshold_nudge_injected is True


# ── level C1: phase cap — one soft insert per seam evaluation ────────────────


class TestPhaseCap:
    def test_only_top_soft_rule_fires_other_suppressed(self, monkeypatch, caplog):
        _set_config(monkeypatch, steering={"enabled": True})
        import agent.steering_rules_registry as reg
        high, _ = _rule("high", priority=100, text="high advice")
        low, _ = _rule("low", priority=50, text="low advice")
        monkeypatch.setattr(reg, "SEED_RULES", (low, high))
        from agent.steering_rules import evaluate_pre_api

        agent = _agent(iteration=1)
        messages = _tool_tail(1)
        with caplog.at_level("INFO", logger="agent.steering_rules"):
            evaluate_pre_api(agent, messages)

        steer_rows = [m for m in messages[1:] if m.get("role") == "user"]
        assert len(steer_rows) == 1  # exactly one soft insert, the top-priority one
        assert "high advice" in steer_rows[0]["content"]
        assert not any("low advice" in str(m.get("content")) for m in messages)
        record = next(r for r in caplog.records if "suppressed" in r.message)
        assert record.getMessage() == \
            "steering: suppressed rule=low phase=pre_api reason=phase-cap"
        # Observability buffer (C4) carries both events.
        assert {(e["rule"], e["action"]) for e in agent._steering} == \
            {("high", "fired"), ("low", "suppressed")}

    def test_deliver_rule_not_capped_by_phase_cap(self, monkeypatch):
        """The migrated deliver latches fire alongside the one soft insert: the
        phase cap counts soft steer-rows only (budget-wrapup stays 1/turn as
        before)."""
        _set_config(monkeypatch, steering={"enabled": True})
        import agent.steering_rules_registry as reg
        from agent.steering_rules import Rule, SCOPE_PRE_API, evaluate_pre_api
        deliver = Rule(
            id="deliver-rule", kind="latch", scope=SCOPE_PRE_API,
            when=lambda state: True, text=None, deliver=lambda state: True,
            priority=200, origin="test",
        )
        soft, _ = _rule("soft", priority=100)
        monkeypatch.setattr(reg, "SEED_RULES", (deliver, soft))

        agent = _agent(iteration=1)
        messages = _tool_tail(1)
        evaluate_pre_api(agent, messages)
        assert len(messages) == 2  # tool row + the single soft insert
        assert [(e["rule"], e["action"]) for e in agent._steering] == [
            ("deliver-rule", "fired"), ("soft", "fired"),
        ]


# ── level C2: fact fingerprints ──────────────────────────────────────────────


class TestSignatureFingerprint:
    @staticmethod
    def _fingerprinted(fact: list):
        return _rule("sig", cooldown=10, signature=lambda state: fact[0])

    def test_changed_signature_fires_before_cooldown_expires(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, _apply, evaluate_and_format
        fact = ["read_file:h1"]
        rule, _ = self._fingerprinted(fact)
        agent = _agent(iteration=1)
        _apply(agent, [], evaluate_and_format([rule], SteeringState(agent, [])),
               SteeringState(agent, []))
        # Cooldown (10) has NOT expired, but the fact is new ⇒ fires.
        fact[0] = "read_file:h2"
        agent._api_call_count = 2
        firings = evaluate_and_format([rule], SteeringState(agent, []))
        assert [r.id for r, _ in firings] == ["sig"]

    def test_same_signature_suppressed_until_cooldown_expires(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, _apply, evaluate_and_format
        fact = ["read_file:h1"]
        rule, _ = self._fingerprinted(fact)
        agent = _agent(iteration=1)
        _apply(agent, [], evaluate_and_format([rule], SteeringState(agent, [])),
               SteeringState(agent, []))
        agent._api_call_count = 5  # 5 - 1 < 10, same fact ⇒ suppressed
        assert evaluate_and_format([rule], SteeringState(agent, [])) == []
        agent._api_call_count = 11  # 11 - 1 >= 10 ⇒ fires again
        assert len(evaluate_and_format([rule], SteeringState(agent, []))) == 1


# ── level C3: compaction-aware ledger ────────────────────────────────────────


class TestCompactionReset:
    def test_non_surviving_rule_refires_after_reset(self, monkeypatch):
        _set_config(monkeypatch, steering={"enabled": True})
        import agent.steering_rules_registry as reg
        sticky, _ = _rule("sticky", once=True, survives=True, text="sticky advice")
        eph, _ = _rule("ephemeral", once=True, survives=False, text="ephemeral advice")
        monkeypatch.setattr(reg, "SEED_RULES", (sticky, eph))
        from agent.steering_rules import evaluate_pre_api, reset_after_compaction

        agent = _agent(iteration=1)
        first = _tool_tail(1)
        evaluate_pre_api(agent, first)
        assert len(first) == 2  # sticky fired; ephemeral phase-cap-suppressed
        second = _tool_tail(1)
        evaluate_pre_api(agent, second)
        assert len(second) == 2  # now ephemeral's turn (sticky deduped)
        third = _tool_tail(1)
        evaluate_pre_api(agent, third)
        assert len(third) == 1  # same state ⇒ both deduped

        reset_after_compaction(agent)  # the compressor's post-compaction hook
        fourth = _tool_tail(1)
        evaluate_pre_api(agent, fourth)
        assert len(fourth) == 2  # exactly the non-surviving rule re-fires
        assert "ephemeral advice" in fourth[-1]["content"]
        assert not any("sticky advice" in str(m.get("content")) for m in fourth)

    def test_reset_without_ledger_is_noop(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import reset_after_compaction
        assert reset_after_compaction(_agent()) == 0
        assert reset_after_compaction(None) == 0


# ── level C4: result["steering"] observability ───────────────────────────────


class TestResultObservability:
    @staticmethod
    def _finalize(agent, monkeypatch):
        monkeypatch.setattr("hermes_cli.plugins.invoke_hook", lambda *_a, **_kw: [])
        from agent.turn_finalizer import finalize_turn
        return finalize_turn(
            agent, final_response="done", api_call_count=1, interrupted=False,
            failed=False, messages=[{"role": "user", "content": "q"}],
            conversation_history=[], effective_task_id="t", turn_id="tid",
            user_message="q", original_user_message="q", _should_review_memory=False,
            _turn_exit_reason="text_response(final)",
        )

    def test_buffer_surfaces_as_result_steering_and_clears(self, monkeypatch):
        from tests.agent.test_turn_finalizer_final_response_persistence import FakeAgent
        agent = FakeAgent()
        event = {"rule": "r", "phase": "pre_api", "action": "fired",
                 "iter": 3, "kind": "test-kind"}
        agent._steering = [event]
        result = self._finalize(agent, monkeypatch)
        assert result["steering"] == [event]
        assert agent._steering == []  # cleared for the next turn

    def test_no_buffer_means_no_steering_key(self, monkeypatch):
        from tests.agent.test_turn_finalizer_final_response_persistence import FakeAgent
        result = self._finalize(FakeAgent(), monkeypatch)
        assert "steering" not in result
