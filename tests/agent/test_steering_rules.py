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
  never deferred.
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


def _rule(rule_id="r", *, fired=None, priority=100, cooldown=0, once=False, text="advice"):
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
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        assert [rule.id for rule, _ in firings] == ["r3", "r2", "r1"]  # top-3 by priority, stable

    def test_ties_keep_registration_order(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.steering_rules import SteeringState, evaluate_and_format

        rules = [_rule("first", priority=5)[0], _rule("second", priority=5)[0]]
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        assert [rule.id for rule, _ in firings] == ["first", "second"]

    def test_token_budget_truncates_selection(self, monkeypatch):
        _set_config(monkeypatch)
        from agent.context_steer import MAX_TOKENS_PER_TURN
        from agent.steering_rules import SteeringState, evaluate_and_format

        big = "x" * (MAX_TOKENS_PER_TURN * 4 // 2)  # half the per-turn token budget
        rules = [_rule("big1", priority=10, text=big)[0], _rule("big2", priority=9, text=big)[0],
                 _rule("small", priority=1, text="tiny")[0]]
        firings = evaluate_and_format(rules, SteeringState(_agent(), []))
        assert [rule.id for rule, _ in firings] == ["big1", "big2"]  # small no longer fits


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
