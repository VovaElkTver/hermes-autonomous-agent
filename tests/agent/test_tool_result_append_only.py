"""Append-only / cache-safe invariant of the `_commit_tool_result` pipeline.

Provider prefix caching survives only if every message sent in a previous request
is byte-stable when the next request is built. The per-turn budget
(`tools.tool_result_storage.enforce_turn_budget`, called from
`agent.tool_executor._finalize_tool_batch`) is the one stage that rewrites
already-committed rows in place; this test pins the invariant that makes it safe:
budget rewrites stay confined to the CURRENT batch — rows appended after the
previous provider request went out and before the next one is built — so the
serialized history captured after each round is always a byte-extension of the
previous capture (no sent line is edited after the fact).

A violation fails with the first diverging message index, the culprit stage
(attributed by rewrite markers), and the first 200 chars of both sides.
"""

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.tool_executor import _ToolCallRef, _commit_tool_result, _finalize_tool_batch
from tools.budget_config import BudgetConfig
from tools.tool_result_storage import PERSISTED_OUTPUT_TAG

# The DEFAULT_BUDGET values spelled out: a future default change must not be able
# to silently disarm the budget-firing rounds below.
BUDGET = BudgetConfig(
    default_result_size=100_000, turn_budget=200_000, preview_size=1_500, mcp_result_size=50_000
)


def _agent_stub():
    return SimpleNamespace(
        _current_tool=None,
        verbose_logging=False,
        _touch_activity=lambda *a, **k: None,
        _subdirectory_hints=SimpleNamespace(check_tool_call=lambda name, args: ""),
        _tool_result_content_for_active_model=lambda name, content: content,
        tool_progress_callback=None,
        tool_result_metadata_callback=None,
        session_id=None,
        _session_db=None,
        _persist_disabled=True,
        _apply_pending_steer_to_tool_results=lambda *a, **k: None,
    )


@pytest.fixture
def quiet_env(monkeypatch):
    """Side-channel silencing shared with tests/agent/test_tool_error_preamble.py:
    everything except the transcript append + persistence pipeline is stubbed."""
    monkeypatch.setattr("agent.tool_executor._flush_session_db_after_tool_progress", lambda *a, **k: True)
    # The withhold gate is a separate pre-construction feature (own test coverage);
    # this test targets the commit/persist/budget pipeline downstream of it.
    monkeypatch.setattr("agent.tool_withhold.enabled", lambda: False)
    monkeypatch.setattr("agent.tool_executor.note_tool_result", lambda *a, **k: None)
    monkeypatch.setattr("agent.tool_executor._record_persisted_path_for_stub", lambda *a, **k: None)
    monkeypatch.setattr("agent.tool_executor.observe_onboarding_result", lambda agent, name, args, result: result)
    monkeypatch.setattr("hermes_cli.observability.shared_metrics_harness.observe_tool_outcome", lambda *a, **k: None)
    monkeypatch.setattr("agent.investigation_hooks.capture_tool_result", lambda *a, **k: None)
    monkeypatch.setattr("agent.lsp.deferred.forward_to_agent", lambda *a, **k: None)
    monkeypatch.setattr("agent.plugin_live_notes.attach_to_tool_message", lambda *a, **k: None)

def _dump(msg):
    return json.dumps(msg, sort_keys=True, ensure_ascii=False, default=str)


def _serialize(messages):
    # Per-message canonical dumps joined by ",": the joined stream has a true byte-prefix
    # property (a list dump's enclosing brackets would defeat it), and each message's
    # bytes are the canonical form of exactly what a provider request would carry.
    return ",".join(_dump(m) for m in messages)


def _run_round(agent, messages, calls, *, budget=BUDGET):
    """One provider round: assistant row, one committed result per tool call, end-of-batch
    finalize (where the per-turn budget lives). Mirrors the real dispatch ordering."""
    messages.append({
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": f"tc-{i}", "function": {"name": name}} for i, (name, _, _) in enumerate(calls)],
    })
    for i, (name, result, is_error) in enumerate(calls):
        ref = _ToolCallRef(name=name, args={}, task_id="t", call_id=f"tc-{i}", trace=[])
        _commit_tool_result(
            agent, messages, ref, result, budget=budget, tool_duration=0.0,
            is_error=is_error, blocked=False, effect_disposition=None, observed=False,
        )
    _finalize_tool_batch(agent, messages, "t", len(calls), budget)


def _content_text(msg):
    content = msg.get("content")
    if isinstance(content, str):
        return content
    return " ".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def _culprit_stage(old_msg, new_msg):
    old_t, new_t = _content_text(old_msg), _content_text(new_msg)
    if PERSISTED_OUTPUT_TAG in new_t and PERSISTED_OUTPUT_TAG not in old_t:
        return "enforce_turn_budget -> maybe_persist_tool_result (tools/tool_result_storage.py:488)"
    if old_t and (new_t.startswith(old_t) or old_t in new_t):
        return "append-to-old-row rewriter (run/iteration budget notice or plugin live note)"
    return "unattributed in-place rewrite"


def _assert_byte_prefix(previous, previous_msgs, current, current_msgs, round_no):
    """The invariant: snapshot N+1 starts with snapshot N byte-for-byte (the cache
    boundary is the tail of what the previous request sent)."""
    assert len(current) > len(previous), (
        f"round {round_no}: history shrank — rows were removed or reordered after the previous request"
    )
    if current[:len(previous)] == previous:
        return
    idx = next((i for i, (o, n) in enumerate(zip(previous_msgs, current_msgs)) if o != n), None)
    offset = next(
        (i for i, (a, b) in enumerate(zip(previous, current)) if a != b),
        min(len(previous), len(current)),
    )
    old_side = previous[max(0, offset - 100):offset + 200]
    new_side = current[max(0, offset - 100):offset + 200]
    located = ""
    if idx is not None:
        old_msg, new_msg = json.loads(previous_msgs[idx]), json.loads(current_msgs[idx])
        located = (
            f"\nmessage index {idx}: culprit stage: {_culprit_stage(old_msg, new_msg)}"
            f"\n  old content[:200]: {_content_text(old_msg)[:200]!r}"
            f"\n  new content[:200]: {_content_text(new_msg)[:200]!r}"
        )
    pytest.fail(
        f"round {round_no}: cache-prefix violation — history diverges at byte {offset}{located}"
        f"\n  previous[:200 from offset]: {old_side!r}"
        f"\n  current [:200 from offset]: {new_side!r}"
    )


def test_budget_rewrites_stay_confined_to_the_current_batch(quiet_env, monkeypatch):
    agent = _agent_stub()
    messages = [{"role": "user", "content": "go"}]
    snapshots = []  # serialized history as handed to the NEXT provider request
    per_msg = []    # per-message dumps for localization on failure

    def capture():
        snapshots.append(_serialize(messages))
        per_msg.append([_dump(m) for m in messages])

    # Round 1 — one very large result: committed-time in-file persist (> 100K per-result cap).
    _run_round(agent, messages, [("terminal", "x" * 250_000, False)])
    assert PERSISTED_OUTPUT_TAG in messages[-1]["content"], "oversize persist-in-file did not fire"
    capture()

    # Round 2 — six mediums summing over the 200K turn budget: the budget persists the
    # largest rows of THIS batch in place (the rewrite the invariant must confine).
    _run_round(agent, messages, [("terminal", "y" * 42_000, False) for _ in range(6)])
    assert any(
        PERSISTED_OUTPUT_TAG in m["content"] for m in messages[-6:]
    ), "turn budget did not fire in round 2 — scenario disarmed"
    capture()

    # Round 3 — CCR-compressed web_search + untrusted-wrapped browser_/mcp_ results, over budget.
    monkeypatch.setattr("agent.tool_output_ccr.enabled", lambda: True)
    _run_round(
        agent, messages,
        [("web_search", "w" * 9_000, False), ("mcp_foo", "k" * 60_000, False)]
        + [("terminal", "z" * 50_000, False) for _ in range(4)],
    )
    # CCR fired on the oversized web_search; the untrusted wrap fired on web_search + mcp_.
    web_row, mcp_row = messages[-6], messages[-5]
    assert "[ccr:" in web_row["content"], "CCR compression did not fire on web_search"
    assert "untrusted_tool_result" in web_row["content"], "untrusted wrap did not fire on web_search"
    assert "untrusted_tool_result" in mcp_row["content"], "untrusted wrap did not fire on mcp_foo"
    assert any(PERSISTED_OUTPUT_TAG in m["content"] for m in messages[-6:]), (
        "turn budget did not fire in round 3 — scenario disarmed"
    )
    capture()

    # Round 4 — multimodal envelopes whose aggregate text overflows the turn budget:
    # the budget spills the largest text part and keeps the image parts inline.
    def _multimodal():
        return [
            {"type": "text", "text": "m" * 70_000},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
        ]

    before_mm = [
        json.dumps(m, sort_keys=True)
        for m in messages[-4:]
        if isinstance(m.get("content"), list)
    ]
    _run_round(
        agent, messages,
        [("browser_snapshot", _multimodal(), False),
         ("browser_snapshot", _multimodal(), False),
         ("browser_snapshot", _multimodal(), False),
         ("terminal", "q" * 2_000, False)],
    )
    assert any(
        PERSISTED_OUTPUT_TAG in _content_text(m)
        for m in messages[-4:]
        if isinstance(m.get("content"), list)
    ), "multimodal text-part spill did not fire — scenario disarmed"
    assert [
        json.dumps(m, sort_keys=True)
        for m in messages[-4:]
        if isinstance(m.get("content"), list)
    ] != before_mm, "multimodal rows unchanged — budget never touched them"
    capture()

    # Round 5 — small tail: nothing fires; proves stability across the whole session.
    _run_round(agent, messages, [("terminal", '{"error": "boom"}', True)])
    capture()

    # The invariant: every capture byte-extends the previous one — the prefix up to
    # the cache boundary (tail of what the previous request sent) never moves.
    for i in range(1, len(snapshots)):
        _assert_byte_prefix(snapshots[i - 1], per_msg[i - 1], snapshots[i], per_msg[i], round_no=i + 1)


@pytest.mark.xfail(
    strict=True,
    # Pin the EXPECTED failure shape: the invariant assert fails via pytest.fail
    # (Failed); an unrelated TypeError/AssertionError (disarmed scenario, plumbing
    # bug) is a real error, not an expected failure.
    raises=pytest.fail.Exception,
    reason="desync unreachable at all four _finalize_tool_batch call-sites (audit in "
    "IMPLEMENTATION-NOTES-STORM.md «Follow-up: num_tools mutation»); the violation is "
    "artificial — strict XPASS forces conscious conversion if a defense ever lands",
)
def test_desynced_num_tools_reaches_into_the_previous_batch(quiet_env):
    """Mutation test — pins the cache-prefix invariant against a COUNTER DESYNC that
    the audit proved unreachable through every production path; it stays as a
    canary so a regression that reintroduces one fails here with the offending row
    index instead of silently corrupting provider cache behavior.

    Artificial desync: hand ``_finalize_tool_batch`` a count larger than the real
    committed rows so ``messages[-num_tools:]`` reaches back past this batch's
    assistant row to the PREVIOUS round's tool row — a row the previous provider
    request already sent. The minimal such desync is ``committed + 2``: ``+1``
    catches only the current assistant row (``None`` content makes
    ``enforce_turn_budget`` raise TypeError — a loud failure, not a silent rewrite).
    The budget enforcement then persists the caught previous row in place (equal
    sizes keep index order under the stable sort, so it is the FIRST candidate),
    rewriting bytes the provider already cached.

    Red-by-construction: during development this test ran WITHOUT the xfail marker
    and failed exactly at the previous round's row (message index 2, culprit
    ``enforce_turn_budget``). The marker keeps CI green while the violation is
    unreachable in production; ``strict=True`` flips to an XPASS failure the moment a
    defense makes the desynced count harmless, forcing a conscious conversion.
    Audit verdict + call-site evidence: IMPLEMENTATION-NOTES-STORM.md
    «Follow-up: num_tools mutation» — rows < num_tools is unreachable at all four
    ``_finalize_tool_batch`` call-sites, so no defense was shipped by design.
    """
    agent = _agent_stub()
    messages = [{"role": "user", "content": "go"}]

    # Round 1 — one INLINE result (below the 100K per-result commit cap, so the row
    # stays a budget candidate) — the row the desynced slice reaches into. The
    # capture is what the next provider request would carry.
    _run_round(agent, messages, [("terminal", "x" * 95_000, False)])
    assert (
        PERSISTED_OUTPUT_TAG not in messages[-1]["content"]
    ), "round 1 row was persisted at commit time — scenario disarmed"
    prev_capture, prev_msgs = _serialize(messages), [_dump(m) for m in messages]

    # Round 2 — two fresh inline rows behind the assistant row, then finalize with
    # the inflated count (2 + 2): the slice is [prev row, asst, row a, row b] =
    # 3 x 95K + asst over the 200K budget. The assistant row carries "" not None:
    # None content makes enforce_turn_budget raise TypeError before any rewrite
    # (the loud-failure shape); "" keeps the mutation silent so the violation is
    # observable.
    messages.append({
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": f"tc-{i}", "function": {"name": "terminal"}} for i in range(2)],
    })
    for i in range(2):
        ref = _ToolCallRef(name="terminal", args={}, task_id="t", call_id=f"tc-{i}", trace=[])
        _commit_tool_result(
            agent, messages, ref, "y" * 95_000, budget=BUDGET, tool_duration=0.0,
            is_error=False, blocked=False, effect_disposition=None, observed=False,
        )
    _finalize_tool_batch(agent, messages, "t", 4, BUDGET)

    # Scenario disarm: the desync must actually have rewritten the previous round's
    # row (index 2) — the violation materialized under the artificial count.
    assert (
        PERSISTED_OUTPUT_TAG in messages[2]["content"]
    ), "desync did not reach the previous row — scenario disarmed"

    # The invariant under desync fails by construction: the previous capture is no
    # longer a byte-prefix of the new one (index 2 diverges).
    _assert_byte_prefix(
        prev_capture, prev_msgs, _serialize(messages), [_dump(m) for m in messages], round_no=2
    )


def test_finalize_tool_batch_call_site_count_pinned():
    """Call-site guard for the xfail canary above. The desync audit
    (IMPLEMENTATION-NOTES-STORM.md «Follow-up: num_tools mutation») proved the
    violation unreachable by examining exactly four ``_finalize_tool_batch``
    call-sites in agent/tool_executor.py; a fifth call-site invalidates that
    premise, and this test goes red as the signal to re-run the audit before the
    canary is trusted again. AST-based (not text matching) so comments and strings
    cannot skew the count. tests/AGENTS.md bans source-reading tests; this is a
    deliberate task-2 exception — the pinned invariant IS the call-site count."""
    src = Path(__file__).resolve().parents[2] / "agent" / "tool_executor.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    lines = sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_finalize_tool_batch"
    )
    assert len(lines) == 4, (
        f"_finalize_tool_batch call-site count is {len(lines)}, expected 4 (lines "
        f"{lines}): the num_tools-desync audit covered exactly four call-sites. "
        f"Re-run the audit before trusting the xfail canary above."
    )