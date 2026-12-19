"""Characterization (task 6b commit 1): byte-exact current marker/footer formats for every
truncation/persist path, pinned BEFORE the unified marker exists.

Every test here runs with ``tool_markers.unified`` OFF (the default) and MUST stay green
after the unified marker lands behind the flag — a red test here means the OFF path moved.
Path numbers refer to the inventory in ``/home/ps/agents/schaefer/cache/omp-task6-design.md``.
"""

from __future__ import annotations

import re
from typing import Any


# ── #1 withhold ──────────────────────────────────────────────────────────────


def test_withhold_refusal_message_is_byte_exact(monkeypatch):
    from agent import tool_withhold

    monkeypatch.setattr(tool_withhold, "threshold_chars", lambda: 50_000)
    msg = tool_withhold._refusal_message(61_204)
    assert msg == (
        "⚠️ OUTPUT WITHHELD: this result is 61,204 characters, above the "
        "50,000-character withhold threshold, so it was not returned. "
        "Nothing was added to the context except this message.\n\n"
        "Narrow the request first: add or tighten `path`, `glob`, or `type`, use "
        "`max_files`/`max_regions`, or read a specific line range. A targeted query is "
        "almost always the better answer than a truncated dump.\n\n"
        'If you genuinely need this output and accept the token cost, repeat the same '
        'call unchanged as your next call (or add "accept_large_output": true to '
        "its arguments). That returns the full output and spends it from this session's "
        "context."
    )


def test_withhold_gate_refuses_once_then_honours_repeat(monkeypatch):
    """Consent mechanism the unified withheld marker must keep: refuse once, the repeat
    slot (or the accept param) returns the bytes."""
    from agent import tool_withhold

    monkeypatch.setattr(tool_withhold, "threshold_chars", lambda: 50_000)

    class _Agent:
        session_id = "char-withhold-gate"

    big = "x" * 51_000
    refused = tool_withhold.maybe_withhold(_Agent(), "read_file", {"path": "big.log"}, big)
    assert refused == tool_withhold._refusal_message(51_000)
    again = tool_withhold.maybe_withhold(_Agent(), "read_file", {"path": "big.log"}, big)
    assert again == big
    # The accept_large_output param short-circuits from the start.
    assert tool_withhold.maybe_withhold(_Agent(), "terminal", {"accept_large_output": True}, big) == big


# ── #2/#3 persisted-output block ─────────────────────────────────────────────


def test_persisted_message_block_is_byte_exact():
    from tools.tool_result_storage import _build_persisted_message

    msg = _build_persisted_message(
        "PREVIEW TEXT", True, 412_308, "/home/ps/.hermes/cache/spillover/call_abc123.txt"
    )
    assert msg == (
        "<persisted-output>\n"
        "This tool result was too large (412,308 characters, 402.6 KB).\n"
        "Full output saved to: /home/ps/.hermes/cache/spillover/call_abc123.txt\n"
        "Use the read_file tool with offset and limit to access specific sections of this output.\n"
        "Recovery: page through the saved file with read_file (offset/limit) or process it with "
        "execute_code — do NOT re-request the same data from the remote API; the archive is kept "
        "while this session's transcript references it. If it is missing, inspect the current "
        "state before retrying — the call that produced it may already have taken effect.\n\n"
        "Preview (first 12 chars):\n"
        "PREVIEW TEXT\n"
        "...\n"
        "</persisted-output>"
    )


def test_persisted_path_extraction_and_spillover_regex():
    """The three legacy consumers of the block: extract_persisted_path (feeds guardrails),
    _SPILLOVER_NAME_RE (session ownership), SPILLOVER_SQL_FILTER (prune SQL)."""
    from tools.tool_result_storage import (
        PERSISTED_OUTPUT_TAG,
        SPILLOVER_SQL_FILTER,
        _SPILLOVER_NAME_RE,
        _build_persisted_message,
        extract_persisted_path,
    )

    path = "/home/ps/.hermes/cache/spillover/call_abc123.txt"
    msg = _build_persisted_message("P", False, 2048, path)
    assert extract_persisted_path(msg) == path
    assert _SPILLOVER_NAME_RE.search(msg).group(1) == "call_abc123.txt"
    assert "instr(content, 'spillover')" in SPILLOVER_SQL_FILTER
    assert PERSISTED_OUTPUT_TAG in msg


def test_persist_end_to_end_shape():
    """env=None (host-side) over threshold: <persisted-output> block + 1500-char preview."""
    from tools import tool_result_storage as trs

    result = trs.maybe_persist_tool_result(
        "x" * 60_000, "terminal", "tc_char_1", env=None, threshold=30_000
    )
    assert result.startswith(
        "<persisted-output>\n"
        "This tool result was too large (60,000 characters, 58.6 KB).\n"
        "Full output saved to: "
    )
    path = trs.extract_persisted_path(result)
    assert path and path.endswith("tc_char_1.txt")
    assert "Preview (first 1500 chars):\n" + "x" * 1500 + "\n...\n</persisted-output>" in result


def test_turn_budget_spill_reuses_persisted_block():
    """#3: the layer-3 aggregate persist emits the same block (kind budget in the unified
    world; today: the same <persisted-output> text)."""
    from tools.budget_config import DEFAULT_BUDGET
    from tools.tool_result_storage import (
        PERSISTED_OUTPUT_TAG,
        enforce_turn_budget,
        extract_persisted_path,
    )

    msgs = [{"tool_call_id": f"tc_b{i}", "content": "b" * 60_000} for i in range(6)]
    out = enforce_turn_budget(msgs, env=None, config=DEFAULT_BUDGET)
    persisted = [m for m in out if PERSISTED_OUTPUT_TAG in m.get("content", "")]
    assert persisted, "oversized turn must spill at least one result"
    assert extract_persisted_path(persisted[0]["content"]) is not None
    # Untouched rows pass through byte-identical.
    assert any(m.get("content", "").count("b") == 60_000 for m in out)


# ── #4 inline-truncation fallback ────────────────────────────────────────────


def test_inline_truncation_fallback_is_byte_exact(monkeypatch):
    from tools import tool_result_storage as trs

    monkeypatch.setattr(trs, "_write_to_spillover", lambda *a, **k: None)
    result = trs.maybe_persist_tool_result(
        "w" * 60_000, "tool_call", "tc_fail_1", env=None, threshold=30_000
    )
    assert (
        result
        == "w" * 1500
        + "\n\n[Truncated: tool response was 60,000 chars. Full output could not be saved to sandbox.]"
    )


# ── #5 CCR ───────────────────────────────────────────────────────────────────


def test_ccr_view_and_footer_are_byte_exact(tmp_path, monkeypatch):
    from agent import tool_output_ccr as ccr

    monkeypatch.setattr(
        ccr,
        "_cfg",
        lambda: {
            "enabled": True,
            "min_chars": 512,
            "keep_head": 100,
            "keep_tail": 50,
            "exempt_tools": frozenset(),
        },
    )
    monkeypatch.setattr(ccr, "store_dir", lambda: str(tmp_path))
    content = "A" * 300 + "M" * 400 + "Z" * 300  # len 1000 ≥ min_chars
    out = ccr.maybe_compress("web_search", content)
    # _params floors head/tail at 256 each (max(256, keep_head/keep_tail)).
    middle = f"\n…[ccr omitted {1000 - 256 - 256} chars]…\n"
    view = "A" * 256 + middle + "Z" * 256
    assert out.startswith(view)
    footer = out[len(view) :]
    m = re.fullmatch(
        r'\n\[ccr:([0-9a-f]{16}) — full output cached; ccr_retrieve\("\1"\) returns it byte-exact\]',
        footer,
    )
    assert m, f"unexpected CCR footer: {footer!r}"
    # Idempotency: the marker guards re-compression.
    assert ccr.maybe_compress("web_search", out) == out


# ── #6 upstream-elision notice ───────────────────────────────────────────────


def test_upstream_elision_notice_is_byte_exact():
    from agent.tool_dispatch_helpers import _maybe_append_elision_notice

    content = "q" * 1000 + '"has_more": true'
    out = _maybe_append_elision_notice("web_search", content)
    assert out == content + (
        "\n[hermes note: this result contains provider-side elision markers "
        '(e.g. "...N more items" / has_more:true). The data shown is INCOMPLETE '
        "— page/fetch the remainder before treating any enumeration as complete.]"
    )
    # Trusted tools never carry the notice.
    assert _maybe_append_elision_notice("read_file", content) == content


# ── #10 web_extract footer ───────────────────────────────────────────────────


def test_web_truncate_footer_is_byte_exact(tmp_path, monkeypatch):
    from tools import web_tools_truncate as wtt

    monkeypatch.setattr(wtt, "_store_full_text", lambda url, content: "/tmp/char_web/page.md")
    content = "a\n" * 1500  # 3000 chars; deterministic line snaps at budget 1500/500
    head = "a\n" * 749 + "a"  # 1499 chars
    tail = "a\n" * 249  # 498 chars
    text, was_truncated = wtt._truncate_with_footer(content, "http://x.example", 2000)
    assert was_truncated
    assert (
        text
        == head
        + "\n\n[... middle omitted — see footer ...]\n\n"
        + tail
        + "\n"  # result_text joins model_text and footer_lines with one newline
        + "\n"  # footer_lines[0] is "" (the leading blank line)
        + "──────── [TRUNCATED] ────────"
        + "\n"
        + "Showing 1,499 chars (head) + 498 chars (tail) of 3,000 total clean characters."
        + "\n"
        + "Full text saved to: /tmp/char_web/page.md"
        + "\n"
        + 'To read the omitted middle: read_file path="/tmp/char_web/page.md" offset=751 limit=200  (the file is the complete page; raise/lower offset to page through it).'
        + "\n"
        + "─" * 29
    )


def test_web_truncate_short_content_untouched():
    from tools import web_tools_truncate as wtt

    text, was_truncated = wtt._truncate_with_footer("short\n", "http://x.example", 2000)
    assert not was_truncated
    assert text == "short\n"


# ── #11 terminal capture-window note ─────────────────────────────────────────


def test_terminal_truncation_note_is_byte_exact(tmp_path):
    from tools.terminal_tool_result import _redact_spill_file

    spill = tmp_path / "out-1.log"
    spill.write_text("row_100 " * 5, encoding="utf-8")
    fields = _redact_spill_file(str(spill), 12_345, "seq 1 20000")
    assert fields[0] == ("output_total_chars", 12_345)
    assert fields[1] == ("full_output_path", str(spill))
    assert fields[2] == (
        "truncation_note",
        "Output exceeded the capture window (head+tail shown). Full output (12,345 chars) "
        f"saved to {spill} — search it with search_files or page it with read_file instead "
        "of re-running the command.",
    )


# ── #12 code_kernel cell stdout warning ──────────────────────────────────────


class _EmptyDrain:
    def drain(self) -> str:
        return ""


class _FakeKernel:
    stderr = _EmptyDrain()
    raw = _EmptyDrain()
    tool_call_counter = [0]
    execution_count = 1
    tool_call_log: list = []
    cell_log_start = 0


def test_code_kernel_cell_warning_is_byte_exact(tmp_path):
    from tools.code_kernel import _cell_result

    spill = tmp_path / "cell_000001_stdout.txt"
    result = _cell_result(
        _FakeKernel(),
        ("s",),
        "ok",
        {
            "stdout": "hello",
            "status": "ok",
            "execution_count": 1,
            "stdout_spill_path": str(spill),
            "stdout_clipped": True,
        },
        timeout=30,
        sandbox_tools=frozenset(),
        reused=True,
        state_reset=False,
        exec_start=0.0,
    )
    assert result["stdout_spill_path"] == str(spill)
    assert result["warning"] == (
        f"Cell stdout exceeded the inline cap; head shown. FULL output saved to {spill} "
        f'— page it with read_file(path="{spill}", offset=...) instead of re-running. '
        "(Kernel state persists: printing a narrower slice next call is often cheaper.)"
    )


# ── #13 delegation summary footer ────────────────────────────────────────────


def test_delegation_footer_is_byte_exact():
    from tools.delegate_tool_results import _head_tail_with_footer

    summary = "a\n" * 100  # 200 chars; cap 100 → head 75/tail 25, line-snapped to 73/24
    text = _head_tail_with_footer(summary, 100, "/tmp/char_dep/spill.txt")
    assert (
        text
        == "a\n" * 36 + "a"
        + "\n\n[... middle omitted — see footer ...]\n\n"
        + "a\n" * 12
        + "\n"
        + "──────── [SUMMARY TRUNCATED] ────────"
        + "\n"
        + "Showing 73 chars (head) + 24 chars (tail) of 200 total — trimmed to protect the parent's context window."
        + "\n"
        + "Full subagent output saved to: /tmp/char_dep/spill.txt"
        + "\n"
        + 'To read the omitted middle: read_file path="/tmp/char_dep/spill.txt" offset=38 limit=200  (the file is the complete summary; raise/lower offset to page through it).'
        + "\n"
        + "─" * 37
    )


def test_delegation_footer_no_spill_branch_is_byte_exact():
    from tools.delegate_tool_results import _head_tail_with_footer

    text = _head_tail_with_footer("a\n" * 100, 100, None)
    assert text.endswith(
        "Full output could not be stored to disk; the head+tail above is all that was preserved.\n"
        + "─" * 37
    )


# ── #15 tool_search listing degradation ──────────────────────────────────────


def test_tool_search_summary_line_is_byte_exact():
    from tools.registry import registry
    from tools.tool_search_catalog import TOOL_SEARCH_NAME, build_catalog_listing_with_form

    defs: list[dict[str, Any]] = []
    for i in range(800):
        name = f"charhuge_op_{i:04d}"
        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": "Do a huge-server thing.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        registry.register(
            name=name,
            handler=lambda args, **kwargs: "{}",
            schema=schema,
            toolset="mcp-charhuge",
        )
        defs.append(schema)
    text, form = build_catalog_listing_with_form(defs, max_tokens=1000)
    assert form == "groups"
    assert f"charhuge (800 tools — names not listed; discover via `{TOOL_SEARCH_NAME}`)" in text
    assert "charhuge_op_0000" not in text