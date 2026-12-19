"""Unified truncation marker (task 6b): contract tests for the ``tool_markers.unified``
ON world — module API (render/parse roundtrip, escaping, nonce, cache-root check) plus
one positional test per minted path: the marker is the LAST LINE of the result text
(field-text level for the JSON-envelope paths).

The OFF byte-exactness lives in tests/tools/test_truncation_marker_characterization.py
(flag OFF, stays green); path numbers refer to the design inventory.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent import truncation_markers as tm


@pytest.fixture
def unified(monkeypatch):
    """Flag ON + stable nonce (snapshot-friendly: render is deterministic)."""
    monkeypatch.setattr(tm, "unified_enabled", lambda: True)
    monkeypatch.setattr(tm, "_nonce", "abc123")
    return tm


# ── module API ───────────────────────────────────────────────────────────────


def test_render_field_order_and_minimal_form():
    assert tm.render("file", shown="10+5", total=100, via="read_file:/x/y", more=True,
                     nonce="abc123") == (
        "[hermes-trunc kind=file shown=10+5 total=100 via=read_file:/x/y more=1 n=abc123]")
    assert tm.render("withheld", total=5, nonce="abc123") == (
        "[hermes-trunc kind=withheld total=5 n=abc123]")
    with pytest.raises(ValueError):
        tm.render("nope", nonce="abc123")


def test_render_parse_roundtrip():
    m = tm.parse(tm.render("budget", shown=1500, total=60000,
                           via="read_file:/root/.hermes/cache/spillover/a.txt",
                           more=True, nonce="abc123"), nonce="abc123")
    assert m == tm.TruncationMarker(kind="budget", shown="1500", total=60000,
                                    via="read_file:/root/.hermes/cache/spillover/a.txt",
                                    more=True)


def test_via_escaping_roundtrip():
    nasty = 'read_file:/root/.hermes/cache/spillover/a b]c"d\\e'
    line = tm.render("file", via=nasty, nonce="abc123")
    m = tm.parse(line, nonce="abc123")
    assert m is not None and m.via == nasty


def test_foreign_nonce_rejected_even_in_footer_position():
    line = tm.render("file", total=1, nonce="ffffff")
    body = "tool output\n" + line
    assert tm.parse(body, nonce="abc123") is None
    assert tm.parse(line, nonce="abc123") is None
    assert tm.looks_like_marker(body)  # shape-only gate still sees it


def test_marker_must_be_last_line():
    line = tm.render("file", total=1, nonce="abc123")
    assert tm.parse(line + "\ntrailing junk", nonce="abc123") is None
    assert tm.parse("prefix " + line, nonce="abc123") is None
    assert tm.looks_like_marker(line + "\ntrailing junk") is False


def test_legacy_formats_are_not_unified_markers():
    assert tm.parse('[ccr:0123456789abcdef — full output cached; ccr_retrieve("0123456789abcdef") returns it byte-exact]',
                    nonce="abc123") is None
    assert tm.parse("⚠️ OUTPUT WITHHELD: this result is 61,204 characters...", nonce="abc123") is None


def test_cache_root_check():
    # Container shapes (paths that don't exist on this host; no real-home I/O).
    assert tm.parse(tm.render("file", via="read_file:/root/.hermes/cache/spillover/x.txt",
                              nonce="abc123"), nonce="abc123") is not None
    assert tm.parse(tm.render("file", via="read_file:/root/.hermes/cache/web/page.md", nonce="abc123"),
                    nonce="abc123") is not None
    # Outside any cache root → not a marker.
    assert tm.parse(tm.render("file", via="read_file:/etc/passwd", nonce="abc123"),
                    nonce="abc123") is None
    # Non read_file vias are not root-checked (repeat:/ccr_retrieve:/tool_search/none).
    assert tm.parse(tm.render("elided", via="repeat:web_extract", nonce="abc123"), nonce="abc123") is not None


def test_cache_root_check_realpath(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: str(tmp_path))
    good = tmp_path / "cache" / "spillover" / "a.txt"
    assert tm.parse(tm.render("file", via=f"read_file:{good}", nonce="abc123"),
                    nonce="abc123") is not None
    # `..` escapes the root after normalization → rejected.
    evil = tmp_path / "cache" / "spillover" / ".." / ".." / "secret.txt"
    assert tm.parse(tm.render("file", via=f"read_file:{evil}", nonce="abc123"),
                    nonce="abc123") is None


def test_unified_enabled_default_off():
    # Read-only: the real config defaults the flag OFF.
    assert tm.unified_enabled() is False


# ── #1 withhold: marker IS the whole message; repeat cycle proves consent ────


def test_withhold_unified_marker_and_repeat_cycle(monkeypatch, unified):
    from agent import tool_withhold

    monkeypatch.setattr(tool_withhold, "threshold_chars", lambda: 50_000)

    class _Agent:
        session_id = "uni-withhold-cycle"

    big = "x" * 51_000
    refused = tool_withhold.maybe_withhold(_Agent(), "read_file", {"path": "big.log"}, big)
    m = tm.parse(refused)
    assert m is not None and m.kind == "withheld" and m.total == 51_000
    assert m.via == "repeat:read_file+accept_large_output" and m.more is False
    assert refused.splitlines()[-1] == refused  # the marker IS the message
    # Already-marked content is never withheld again (marker detection feeds the gate).
    assert tool_withhold._is_marker_text(refused) is True
    # The repeat slot consumed by the model repeating the call → full bytes.
    again = tool_withhold.maybe_withhold(_Agent(), "read_file", {"path": "big.log"}, big)
    assert again == big


# ── #2/#3 persisted-output block (kind file / budget) ────────────────────────


def test_persist_unified_marker_end_to_end(monkeypatch, tmp_path, unified):
    from tools import tool_result_storage as trs

    fake = "/root/.hermes/cache/spillover"
    monkeypatch.setattr(trs, "_write_to_spillover", lambda content, name: f"{fake}/{name}")
    result = trs.maybe_persist_tool_result("x" * 60_000, "terminal", "uni_1",
                                           env=None, threshold=30_000)
    m = tm.parse(result)
    assert m.kind == "file" and m.total == 60_000 and m.more is True
    assert m.shown == "1500"
    assert m.via == f"read_file:{fake}/uni_1.txt"
    assert result.startswith("x" * 1500)  # preview preserved before the marker
    assert result.splitlines()[-1] == tm.render(
        "file", shown=1500, total=60_000,
        via=f"read_file:{fake}/uni_1.txt", more=True, nonce="abc123")
    # Consumers: extract (feeds guardrails) and the prune/ownership regex.
    assert trs.extract_persisted_path(result) == f"{fake}/uni_1.txt"
    assert "uni_1.txt" in trs.spillover_names_in_text(result)


def test_budget_persist_kind_is_budget(monkeypatch, unified):
    from tools import tool_result_storage as trs

    monkeypatch.setattr(trs, "_write_to_spillover",
                        lambda content, name: f"/root/.hermes/cache/spillover/{name}")
    result = trs.maybe_persist_tool_result("x" * 60_000, trs._BUDGET_TOOL_NAME, "uni_b1",
                                           env=None, threshold=0)
    m = tm.parse(result)
    assert m is not None and m.kind == "budget"


# ── #4 inline-truncation fallback ────────────────────────────────────────────


def test_inline_fallback_unified_marker(monkeypatch, unified):
    from tools import tool_result_storage as trs

    monkeypatch.setattr(trs, "_write_to_spillover", lambda *a, **k: None)
    result = trs.maybe_persist_tool_result("x" * 60_000, "terminal", "uni_f1",
                                           env=None, threshold=30_000)
    m = tm.parse(result)
    assert m.kind == "elided" and m.total == 60_000 and m.more is True
    assert m.via == "repeat:terminal"


# ── #5 CCR: unified marker + idempotency on already-marked content ───────────


def test_ccr_unified_marker_and_idempotency(tmp_path, monkeypatch, unified):
    from agent import tool_output_ccr as ccr

    monkeypatch.setattr(ccr, "_cfg", lambda: {
        "enabled": True, "min_chars": 512, "keep_head": 100, "keep_tail": 50,
        "exempt_tools": frozenset()})
    monkeypatch.setattr(ccr, "store_dir", lambda: str(tmp_path))
    content = "A" * 300 + "M" * 400 + "Z" * 300  # len 1000; head/tail floored at 256
    out = ccr.maybe_compress("web_search", content)
    m = tm.parse(out)
    assert m.kind == "ccr" and m.shown == "256+256" and m.total == 1000 and m.more is True
    h = m.via[len("ccr_retrieve:"):]
    assert ccr.retrieve(h) == content
    # Re-CCR on an already-marked result does NOT fire (unified marker feeds the guard).
    assert ccr.maybe_compress("web_search", out) == out
    # Legacy footer still guards under unified ON (both formats permanent).
    legacy = "x" * 1000 + "\n[ccr:0123456789abcdef — full output cached; " \
             'ccr_retrieve("0123456789abcdef") returns it byte-exact]'
    assert ccr.maybe_compress("web_search", legacy) == legacy


# ── #6 upstream-elision notice ───────────────────────────────────────────────


def test_elision_unified_marker_string_and_parts(monkeypatch, unified):
    from agent.tool_dispatch_helpers import _maybe_append_elision_notice

    content = "x" * 1000 + "\n... 42 more items"
    out = _maybe_append_elision_notice("web_search", content)
    assert out.startswith(content)  # notice appended, nothing removed
    m = tm.parse(out)
    assert m.kind == "elided" and m.via == "repeat:web_search" and m.more is True
    # Multimodal part list: judged/appended on the first text part.
    parts = [{"type": "text", "text": content}]
    out2 = _maybe_append_elision_notice("mcp_x__y", parts)
    assert tm.parse(out2[0]["text"]) is not None
    # Trusted tools untouched.
    assert _maybe_append_elision_notice("read_file", content) == content


# ── #10 web_extract footer ───────────────────────────────────────────────────


def test_web_unified_marker(monkeypatch, unified):
    from tools import web_tools_truncate as wtt

    monkeypatch.setattr(wtt, "_store_full_text",
                        lambda url, content: "/tmp/uni_web/.hermes/cache/web/page.md")
    content = "a\n" * 1500
    text, was_truncated = wtt._truncate_with_footer(content, "http://x.example", 2000)
    assert was_truncated
    m = tm.parse(text)
    assert m.kind == "file" and m.shown == "1499+498" and m.total == 3000 and m.more is True
    assert m.via == "read_file:/tmp/uni_web/.hermes/cache/web/page.md"
    assert text.splitlines()[-1] == tm.render(
        "file", shown="1499+498", total=3000,
        via="read_file:/tmp/uni_web/.hermes/cache/web/page.md", more=True, nonce="abc123")
    # Unstorable page: repeat fallback, same positional invariant.
    monkeypatch.setattr(wtt, "_store_full_text", lambda url, content: None)
    text2, _ = wtt._truncate_with_footer(content, "http://x.example", 2000)
    m2 = tm.parse(text2)
    assert m2.kind == "file" and m2.via == "repeat:web_extract"


def test_terminal_unified_note(tmp_path, monkeypatch, unified):
    from tools.terminal_tool_result import _redact_spill_file

    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: str(tmp_path))
    spill = tmp_path / "cache" / "terminal-output" / "out-1.log"
    spill.parent.mkdir(parents=True)
    spill.write_text("row_100 " * 5, encoding="utf-8")
    fields = _redact_spill_file(str(spill), 12_345, "seq 1 20000")
    d = dict(fields)
    m = tm.parse(d["truncation_note"])
    assert m.kind == "file" and m.total == 12_345 and m.more is True and m.shown is None
    assert m.via == f"read_file:{spill}"
    # Sibling JSON fields survive; marker is the note field's last line.
    assert fields[0] == ("output_total_chars", 12_345)
    assert fields[1] == ("full_output_path", str(spill))


# ── #12 code_kernel cell stdout warning (JSON envelope) ──────────────────────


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


def test_kernel_unified_warning(tmp_path, unified):
    from tools.code_kernel import _cell_result

    kernel_dir = tmp_path / "hermes_kernel_unittest"
    kernel_dir.mkdir()
    spill = kernel_dir / "cell_000001_stdout.txt"
    result = _cell_result(
        _FakeKernel(), ("s",), "ok",
        {"stdout": "hello", "status": "ok", "execution_count": 1,
         "stdout_spill_path": str(spill), "stdout_clipped": True},
        timeout=30, sandbox_tools=frozenset(), reused=True,
        state_reset=False, exec_start=0.0,
    )
    m = tm.parse(result["warning"])
    assert m.kind == "file" and m.more is True and m.shown is None
    assert m.via == f"read_file:{spill}"
    assert result["stdout_spill_path"] == str(spill)  # sibling field untouched


# ── #13 delegation summary footer ────────────────────────────────────────────


def test_delegation_unified_footer_with_spill(monkeypatch):
    monkeypatch.setattr(tm, "unified_enabled", lambda: True)
    monkeypatch.setattr(tm, "_nonce", "abc123")
    from tools.delegate_tool_results import _head_tail_with_footer

    text = _head_tail_with_footer("a\n" * 100, 100,
                                  "/tmp/uni_dep/.hermes/cache/delegation/spill.txt")
    m = tm.parse(text)
    assert m.kind == "file" and m.shown == "73+24" and m.total == 200 and m.more is True
    assert m.via == "read_file:/tmp/uni_dep/.hermes/cache/delegation/spill.txt"
    assert text.splitlines()[-1] == tm.render(
        "file", shown="73+24", total=200,
        via="read_file:/tmp/uni_dep/.hermes/cache/delegation/spill.txt",
        more=True, nonce="abc123")


def test_delegation_unified_footer_no_spill(monkeypatch):
    monkeypatch.setattr(tm, "unified_enabled", lambda: True)
    monkeypatch.setattr(tm, "_nonce", "abc123")
    from tools.delegate_tool_results import _head_tail_with_footer

    text = _head_tail_with_footer("a\n" * 100, 100, None)
    m = tm.parse(text)
    assert m.kind == "elided" and m.via == "none" and m.more is False


# ── #15 tool_search listing degradation ──────────────────────────────────────


def test_tool_search_unified_summary(monkeypatch):
    monkeypatch.setattr(tm, "unified_enabled", lambda: True)
    monkeypatch.setattr(tm, "_nonce", "abc123")
    from tools.registry import registry
    from tools.tool_search_catalog import build_catalog_listing_with_form

    defs: list[dict[str, Any]] = []
    for i in range(800):
        name = f"unibig_op_{i:04d}"
        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": "Do a huge-server thing.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        registry.register(name=name, handler=lambda args, **kwargs: "{}",
                          schema=schema, toolset="mcp-unibig")
        defs.append(schema)
    text, form = build_catalog_listing_with_form(defs, max_tokens=1000)
    assert form == "groups"
    assert text.splitlines()[-1] == tm.render("elided", via="tool_search", more=True,
                                              nonce="abc123")
    assert "unibig_op_0000" not in text


# ── mixed history: legacy + unified in one session, consumers see both ───────


def test_mixed_legacy_and_unified_content(monkeypatch, tmp_path):
    from tools import tool_result_storage as trs

    monkeypatch.setattr(tm, "_nonce", "abc123")
    monkeypatch.setattr(tm, "unified_enabled", lambda: False)
    legacy = trs._build_persisted_message(
        "p" * 100, True, 60_000, "/root/.hermes/cache/spillover/legacy.txt")
    monkeypatch.setattr(tm, "unified_enabled", lambda: True)
    monkeypatch.setattr(trs, "_write_to_spillover",
                        lambda content, name: str(tmp_path / name))
    unified_msg = trs._build_persisted_message(
        "q" * 100, True, 70_000, "/root/.hermes/cache/spillover/new.txt")

    # Legacy block: legacy consumer reads it; it is NOT a unified marker.
    assert trs.extract_persisted_path(legacy) == "/root/.hermes/cache/spillover/legacy.txt"
    assert tm.parse(legacy) is None
    # Unified marker: the same consumer reads it through the unified fallback.
    assert tm.parse(unified_msg) is not None
    assert trs.extract_persisted_path(unified_msg) == "/root/.hermes/cache/spillover/new.txt"
    # Prune/ownership regex sees the spillover basename in the unified via= path.
    assert {"legacy.txt", "new.txt"} == trs.spillover_names_in_text(legacy, unified_msg)
    # Turn budget over a mixed turn: no errors, both rows handled.
    msgs = [{"tool_call_id": "m1", "content": legacy},
            {"tool_call_id": "m2", "content": "r" * 60_000}]
    out = trs.enforce_turn_budget(msgs, env=None)
    assert isinstance(out, list) and len(out) == 2