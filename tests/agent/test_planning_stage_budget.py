"""Planning stages must be modest (Вл 05.12): each stage gets a turn budget passed to its
delegate child (``max_iterations``), so a research stage cannot inherit the generic
~150-iteration agent budget and burn 30+ tool calls inside a single dispatch."""

import json

from agent.planning_multistage import (
    RESEARCH_PROMPT,
    HermesSubagentRunner,
    PlannerConfig,
    build_planner,
)


def test_config_default_is_twelve():
    assert PlannerConfig().max_stage_tool_calls == 12


def test_config_knob_from_planning_cfg(tmp_path):
    planner = build_planner(parent_agent=object(), planning_cfg={
        "max_stage_tool_calls": 5,
        "runs_dir": str(tmp_path / "planning-runs"),
    })
    assert planner.config.max_stage_tool_calls == 5
    assert getattr(planner.run_stage, "max_tool_calls", None) == 5


def test_runner_passes_max_iterations_and_budget_line(monkeypatch):
    import tools.delegate_tool as dt

    captured: dict = {}

    def fake_delegate(**kw):
        captured.update(kw)
        return json.dumps({"results": [{"summary": "{}"}]})

    monkeypatch.setattr(dt, "delegate_task", fake_delegate)
    runner = HermesSubagentRunner(parent_agent=object(), aliases={}, max_tool_calls=12)
    out = runner(role="researcher", model_alias="", system_prompt="s", user_prompt="u")

    assert out == "{}"
    assert captured["max_iterations"] == 12
    assert "Turn budget: 12 iterations" in captured["goal"]


def test_zero_disables_the_cap(monkeypatch):
    import tools.delegate_tool as dt

    captured: dict = {}

    def fake_delegate(**kw):
        captured.update(kw)
        return json.dumps({"results": [{"summary": "{}"}]})

    monkeypatch.setattr(dt, "delegate_task", fake_delegate)
    runner = HermesSubagentRunner(parent_agent=object(), aliases={}, max_tool_calls=0)
    runner(role="contract", model_alias="", system_prompt="s", user_prompt="u")

    assert captured["max_iterations"] is None
    assert "Turn budget" not in captured["goal"]


def test_research_prompt_carries_modesty_line():
    assert "Скромность" in RESEARCH_PROMPT
    assert "assumption" in RESEARCH_PROMPT
