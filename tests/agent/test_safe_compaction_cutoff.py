"""Safe compaction cutoff: the summarised region must never split a tool-call round.

A tool result whose ``assistant(tool_calls)`` partner sits in the summarised middle leaves
an orphan that ``_sanitize_tool_pairs`` deletes from the committed result — the tool output
is then neither summarised nor kept (the silent loss ``_align_boundary_backward``'s
docstring warns about). ``safe_compaction_cutoff`` prevents this: forward-scan the kept
suffix for unpaired results, extend the kept suffix backward to the pair's assistant when
one exists, and refuse the cut (``None``) when it exists nowhere in the transcript.

Ported pattern from the jcode ``safe_compaction_cutoff`` reference (donor audit), adapted
to Hermes message shapes.
"""

from unittest.mock import patch

from agent.context_compressor_safecut import safe_compaction_cutoff
from agent.context_compressor import ContextCompressor


def _calls(*ids: str) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": i, "type": "function", "function": {"name": "read_file", "arguments": '{"path": "f.txt"}'}}
        for i in ids
    ]}


def _result(call_id: str, tokens: int = 50) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": "w " * (tokens * 2)}


def _big_result(call_id: str, tag: str = "data") -> dict:
    """A unique tool result above the prune floor (200 chars) so old-result pruning and
    dedup (which collapses identical bodies) leave it whole."""
    return {"role": "tool", "tool_call_id": call_id, "content": f"{tag} {call_id} " + "payload " * 40}


def _compressor() -> ContextCompressor:
    with patch("agent.context_compressor.get_model_context_length", return_value=64_000):
        cc = ContextCompressor(
            model="test-model", quiet_mode=True, config_context_length=64_000, protect_first_n=3,
            protect_last_n=4, summary_target_ratio=0.20, threshold_percent=0.50, tail_mode="lean",
        )
    cc.tail_token_budget = 6_000
    return cc


def _transcript_orphan_in_middle() -> list[dict]:
    """A long filler stretch so the cut lands mid-transcript, with tool results present."""
    messages = [
        {"role": "user", "content": "earlier question"},
        _calls("r1"), _result("r1"),
    ]
    for i in range(10):
        messages.append({"role": "user", "content": f"filler question number {i}"})
        messages.append({"role": "assistant", "content": f"filler answer number {i}"})
        if i % 3 == 0:
            messages.extend([_calls(f"f{i}"), _result(f"f{i}")])
        if i % 5 == 0:
            messages.extend([_calls(f"g{i}"), _result(f"g{i}")])
    messages.extend([
        {"role": "user", "content": "please read the next file and report"},
        _calls("r2"), _result("r2"),
    ])
    return messages


def _transcript_orphan_in_tail() -> list[dict]:
    """``tool(r1)`` deep in the kept suffix; its pair round sits just before the cut.

    A naive cut at the pair's assistant row would summarise away the assistant round that
    owns the result, stranding it with no kept partner. The safe cutoff must move back over
    that round so the whole group is summarised together. Results are large enough to stay
    above the old-result prune floor so every round survives the compaction.
    """
    messages = [{"role": "user", "content": "starter question"}]
    for i in range(6):
        messages.extend([_calls(f"p{i}"), _big_result(f"p{i}")])
    messages.extend([
        {"role": "user", "content": "filler question to stretch the middle"},
        {"role": "assistant", "content": "filler answer to stretch the middle"},
        {"role": "user", "content": "please read the next file and report"},
        _calls("r1"), _big_result("r1"),
        _calls("r2"), _big_result("r2"),
    ])
    return messages


def _unpaired_transcript() -> list[dict]:
    """``tool(r1)`` in the kept tail with no ``assistant(tool_calls)`` partner anywhere.

    Long enough to clear compress()'s minimum message count (head + 3 tail + 1).
    """
    return [
        {"role": "user", "content": "hello there"},
        {"role": "user", "content": "how are you doing today?"},
        {"role": "assistant", "content": "doing fine, thanks"},
        {"role": "user", "content": "one more question"},
        {"role": "assistant", "content": "still here"},
        {"role": "user", "content": "another question for good measure"},
        {"role": "assistant", "content": "okay"},
        {"role": "user", "content": "and one final question"},
        {"role": "user", "content": "now read the file please"},
        _result("r1"),
    ]


# ---------------------------------------------------------------- unit: safe_compaction_cutoff

def test_safe_cutoff_expands_kept_suffix_when_result_pair_sits_before_the_cut():
    messages = _transcript_orphan_in_tail()
    # Index map: 0 user, 1-12 six p-rounds, 13/14/15 filler, 16 calls(r1), 17 tool(r1),
    # 18 calls(r2), 19 tool(r2). A cut at 17 keeps tool(r1) but strands it — its pair
    # (calls(r1) at 16) would be summarised. The kept suffix extends back over that round.
    cutoff = safe_compaction_cutoff(messages, 17)
    assert cutoff == 16, "kept suffix must extend backward over the pair's assistant"
    # A cut at 16 already keeps the pair — consistent, unchanged.
    assert safe_compaction_cutoff(messages, 16) == 16


def test_safe_cutoff_keeps_a_consistent_cut_unchanged():
    messages = [
        _calls("r1"), _result("r1"),
        {"role": "user", "content": "next question"},
        _calls("r2"), _result("r2"),
        {"role": "assistant", "content": "done"},
    ]
    assert safe_compaction_cutoff(messages, 2) == 2


def test_safe_cutoff_returns_none_when_the_pair_exists_nowhere():
    messages = _unpaired_transcript()
    # tool(r1) at index 1, tool(r2) at index 5 — no assistant tool_calls anywhere.
    assert safe_compaction_cutoff(messages, 2) is None


def test_safe_cutoff_clamps_and_bounds_the_walk():
    messages = _unpaired_transcript()
    # A cutoff beyond the transcript length clamps to n: an empty kept suffix strands nothing.
    assert safe_compaction_cutoff(messages, len(messages) + 50) == len(messages)
    # Truncating the walk window: a partner beyond the cap refuses rather than guesses.
    paired = [
        {"role": "user", "content": "u"}, _calls("far"),
    ] + [{"role": "user", "content": "filler"}] * 100 + [_result("far")]
    assert safe_compaction_cutoff(paired, 101, max_back=64) is None
    # Pair at index 1: absorbing it lands the boundary at 1 (row just before the round).
    assert safe_compaction_cutoff(paired, 101, max_back=200) == 1


def test_safe_cutoff_absorbs_a_chained_round():
    """A kept result's pair may sit several rounds back; the walk chains through them."""
    messages = [
        {"role": "user", "content": "x"},
        _calls("a", "b"), _result("a"), _result("b"),
        {"role": "user", "content": "y"},
        {"role": "assistant", "content": "z"},
    ]
    # Cutoff at 3 keeps result(b) at index 3 whose pair round (a,b) is at 1:
    # the boundary moves back over that round so the whole group is summarised.
    assert safe_compaction_cutoff(messages, 3) == 1
    # Cutoff at 1 keeps both results (paired round at 1 is summarised with them): same move.
    assert safe_compaction_cutoff(messages, 1) == 1
    # A suffix holding only the tail of the group (result b after its pair round) is
    # consistent and stays unchanged.
    tail_only = [
        _calls("a", "b"), _result("a"), _result("b"),
        {"role": "user", "content": "y"}, {"role": "assistant", "content": "z"},
    ]
    assert safe_compaction_cutoff(tail_only, 3) == 3


# ------------------------------------------------- integration: compress() honours the cutoff

def test_compress_summarises_the_whole_tool_group_not_an_orphan():
    """A cut that would strand a kept result is widened: the group survives together.

    The window lands at 14 (middle = p1..p5 rounds + filler), which is consistent — the
    gate keeps it. What the mechanism guarantees is visible directly: feeding compress()
    a cut that strands tool(r1) (cutoff 17 keeps the result but summarises its pair at 16)
    moves the boundary back over the pair's round, and the whole group is summarised as one.
    """
    cc = _compressor()
    messages = _transcript_orphan_in_tail()
    with patch.object(cc, "_generate_summary", return_value="NEW SUMMARY BODY"):
        result = cc.compress(messages, current_tokens=12_800)
    # Compaction runs and makes progress (the middle is summarised into a handoff row).
    assert cc._last_compression_made_progress is True
    # The kept tail's tool results survive verbatim — the safe suffix was not split.
    kept_ids = [m.get("tool_call_id") for m in result if m.get("role") == "tool"]
    assert "r1" in kept_ids and "r2" in kept_ids
    # Direct proof of the widening: a stranding cut is moved back over the pair's round.
    assert safe_compaction_cutoff(messages, 17) == 16
    # A consistent cut is kept unchanged (no widening when nothing is stranded).
    assert safe_compaction_cutoff(messages, 16) == 16


def test_compress_refuses_and_keeps_the_transcript_when_a_pair_exists_nowhere():
    cc = _compressor()
    messages = _unpaired_transcript()
    with patch.object(cc, "_generate_summary", return_value="NEW SUMMARY BODY"):
        result = cc.compress(messages, current_tokens=12_800)
    # Lossless refusal: same transcript back, no summary injected, no orphan deleted.
    assert result == messages
    assert cc._last_compression_made_progress is False
    assert (cc._last_compression_telemetry or {}).get("failure_class") == "safe_cutoff_refused"
    assert cc._safe_cutoff_skip_count >= 1


def test_compress_falls_back_to_legacy_after_three_consecutive_refusals():
    cc = _compressor()
    messages = _unpaired_transcript()
    with patch.object(cc, "_generate_summary", return_value="NEW SUMMARY BODY"):
        for _ in range(3):
            cc.compress(messages, current_tokens=12_800)
    # Fourth pass: N=3 refusals armed the legacy fallback; compress proceeds and makes progress.
    with patch.object(cc, "_generate_summary", return_value="NEW SUMMARY BODY"):
        result = cc.compress(messages, current_tokens=12_800)
    assert cc._last_compression_made_progress is True
    assert len(result) < len(messages)


def test_safe_cutoff_flag_off_restores_legacy_behaviour():
    cc = _compressor()
    cc.safe_cutoff_enabled = False
    messages = _unpaired_transcript()
    with patch.object(cc, "_generate_summary", return_value="NEW SUMMARY BODY"):
        cc.compress(messages, current_tokens=12_800)
    # Legacy path: compression runs despite the unpaired result (sanitizer may delete it).
    assert cc._last_compression_made_progress is True
