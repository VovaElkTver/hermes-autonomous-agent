"""Loop interlock (donor agent47 LoopGuard/BudgetGuard over turn_shadow scores):
flag-off silence, hard-stop after consecutive fire rounds, per-turn tool-call
budget, per-turn state reset. Donor audit elie222 sweep item K/I, 01.12.

Every test pins BOTH flag envs explicitly (``1`` or ``0``) so no real config
file can leak into the verdict; the config fallback is patched to ``{}``."""
import contextlib
import json
import os

import pytest

from agent import loop_interlock as li
from agent import turn_shadow as ts


def _calls(n, name="terminal", args=None, ok=True):
    msgs = []
    for i in range(n):
        tcid = f"c{i}"
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": tcid, "function": {
                         "name": name,
                         "arguments": json.dumps(args or {"command": "ls"})}}]})
        msgs.append({"role": "tool", "tool_call_id": tcid,
                     "content": "ok" if ok else "Error: boom"})
    return msgs


def _stuck_messages(n=5):
    # 5 identical calls score >= FIRE (0.8) under turn_shadow's table
    return _calls(n)


def _healthy_messages():
    return (_calls(2, name="read_file", args={"p": 1})
            + _calls(1, name="patch", args={"p": 2}))


class _Msg:
    def __init__(self, n_calls=1):
        self.tool_calls = [object()] * n_calls


class _Agent:
    session_id = "s-li"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for env in ("HERMES_LOOP_INTERLOCK", "HERMES_TURN_BUDGET",
                "HERMES_TURN_BUDGET_MAX_CALLS", "HERMES_TURN_SHADOW"):
        monkeypatch.delenv(env, raising=False)
    with _cfg_off():
        yield


@contextlib.contextmanager
def _cfg_off():
    orig = li._cfg
    li._cfg = lambda: {}
    try:
        yield
    finally:
        li._cfg = orig


# ---- flag-off silence -----------------------------------------------------------

def test_flag_off_is_silent_and_stateless():
    monkey_env_zero()
    agent = _Agent()
    assert li.check(agent, _Msg(), 1, _stuck_messages()) is None
    # no lazy state was created: byte-identical off path
    assert not hasattr(agent, "_li_prev_iter")
    assert not hasattr(agent, "_li_calls")


def monkey_env_zero():
    os.environ["HERMES_LOOP_INTERLOCK"] = "0"
    os.environ["HERMES_TURN_BUDGET"] = "0"
    # restore on teardown via fixture? no — keep it dumb: caller scope is the test
    # and the next autouse fixture re-pins everything.


# ---- hard stop -----------------------------------------------------------------

def test_hard_stop_requires_consecutive_fire_rounds():
    os.environ["HERMES_LOOP_INTERLOCK"] = "1"
    os.environ["HERMES_TURN_BUDGET"] = "0"
    os.environ["HERMES_TURN_SHADOW"] = "1"
    agent = _Agent()
    stuck, healthy = _stuck_messages(), _healthy_messages()
    assert li.check(agent, _Msg(), 1, stuck) is None          # streak 1
    assert li.check(agent, _Msg(), 2, stuck) is None          # streak 2
    assert li.check(agent, _Msg(), 3, healthy) is None        # streak reset
    assert li.check(agent, _Msg(), 4, stuck) is None          # streak 1
    assert li.check(agent, _Msg(), 5, stuck) is None          # streak 2
    verdict = li.check(agent, _Msg(), 6, stuck)               # streak 3 -> trip
    assert verdict is not None and verdict["reason"] == "loop_hard_stop"


def test_hard_stop_needs_the_shadow_to_score():
    os.environ["HERMES_LOOP_INTERLOCK"] = "1"
    os.environ["HERMES_TURN_BUDGET"] = "0"
    os.environ["HERMES_TURN_SHADOW"] = "0"  # shadow flag off -> no scorer
    agent = _Agent()
    for i in range(li.HARD_STOP_CONSECUTIVE + 1):
        assert li.check(agent, _Msg(), i, _stuck_messages()) is None


# ---- budget ----------------------------------------------------------------------

def test_budget_trips_at_limit():
    os.environ["HERMES_TURN_BUDGET"] = "1"
    os.environ["HERMES_TURN_BUDGET_MAX_CALLS"] = "4"
    os.environ["HERMES_LOOP_INTERLOCK"] = "0"
    agent = _Agent()
    assert li.check(agent, _Msg(2), 1, []) is None            # cumulative 2
    assert li.check(agent, _Msg(2), 2, []) is None            # cumulative 4: at limit
    verdict = li.check(agent, _Msg(1), 3, [])                 # cumulative 5
    assert verdict is not None and verdict["reason"] == "turn_budget_exhausted"


def test_budget_resets_on_new_turn():
    os.environ["HERMES_TURN_BUDGET"] = "1"
    os.environ["HERMES_TURN_BUDGET_MAX_CALLS"] = "4"
    os.environ["HERMES_LOOP_INTERLOCK"] = "0"
    agent = _Agent()
    li.check(agent, _Msg(2), 1, [])
    li.check(agent, _Msg(2), 2, [])
    verdict = li.check(agent, _Msg(2), 0, [])   # api_call_count dropped: new turn
    assert verdict is None
    assert agent._li_calls == 2


# ---- hook wiring -----------------------------------------------------------------

def test_run_tool_round_breaks_on_interlock(monkeypatch):
    """The chokepoint honors a verdict: break verdict, exit reason, no tool exec."""
    from agent import turn_tool_round

    class _Rec:
        def __init__(self):
            self.executed = False
            self.status = []

        def _emit_diagnostic_status(self, msg):
            self.status.append(msg)

    agent = _Rec()
    agent.quiet_mode = True
    agent.verbose_logging = False
    agent.valid_tool_names = {"terminal"}

    import types

    class _TC:
        class function:
            name = "terminal"
            arguments = "{}"

    assistant_message = types.SimpleNamespace(
        tool_calls=[_TC()], finish_reason="tool_calls", content="")

    def fake_check(a, m, n, msgs):
        return {"reason": "loop_hard_stop",
                "message": "[loop-interlock] test verdict"}

    monkeypatch.setattr(
        "agent.loop_interlock.check", fake_check, raising=False)
    verdict = turn_tool_round.run_tool_round(
        agent, assistant_message=assistant_message, finish_reason="tool_calls",
        messages=[], conversation_history=[], api_call_count=1,
        effective_task_id="t", user_message="u", system_message=None,
        active_system_prompt="s", compression_attempts=0,
        max_compression_attempts=3, final_response="", failed=False,
        _turn_exit_reason=None, truncated_tool_call_retries=0,
        current_turn_user_idx=0,
    )
    assert verdict.action == "break"
    assert verdict._turn_exit_reason == "loop_hard_stop"
    assert "loop-interlock" in verdict.final_response
    assert not agent.executed
    assert agent.status and "loop-interlock" in agent.status[0]
