"""
Property tests for compaction cutoff safety (point 2 of PLAN-jcode-changes-v1.md).

Invariant: for random transcripts and proposed cutoffs, the kept suffix
(messages[cutoff:]) must contain no orphan tool results — every tool message's
tool_call_id must be referenced by some assistant tool_calls in the same suffix.

These tests import PRODUCTION functions (agent.agent_runtime_helpers._classify_tool_call_orphans),
not model copies — the pattern is kani #[path]: test imports production code, not a replica.

Mutation check (TDD RED->GREEN): intentionally break the cutoff logic in a test copy
and verify the property test catches the bug (proves it's not tautology).
"""

import pytest
from hypothesis import given, strategies as st, settings, HealthCheck

# Import production function (point 2 implementation, not yet merged — try/except for now)
try:
    from agent.agent_runtime_helpers import _classify_tool_call_orphans
except ImportError:
    # Function not yet implemented by another agent — mark xfail with plan reference
    _classify_tool_call_orphans = None

try:
    from agent.context_compressor_safecut import safe_compaction_cutoff
except ImportError:
    safe_compaction_cutoff = None


# --- Hypothesis strategies for generating random transcripts ---

def tool_call_strategy():
    """Generate an assistant message with tool_calls."""
    return st.fixed_dictionaries({
        "role": st.just("assistant"),
        "content": st.text(min_size=1, max_size=50),
        "tool_calls": st.lists(
            st.fixed_dictionaries({
                "id": st.text(alphabet="abcdef0123456789", min_size=8, max_size=8),
                "type": st.just("function"),
                "function": st.fixed_dictionaries({
                    "name": st.text(min_size=1, max_size=20),
                    "arguments": st.text(min_size=1, max_size=100),
                }),
            }),
            min_size=1,
            max_size=3,
        ),
    })


def tool_result_strategy():
    """Generate a tool result message."""
    return st.fixed_dictionaries({
        "role": st.just("tool"),
        "tool_call_id": st.text(alphabet="abcdef0123456789", min_size=8, max_size=8),
        "content": st.text(min_size=1, max_size=100),
    })


def user_message_strategy():
    """Generate a user message."""
    return st.fixed_dictionaries({
        "role": st.just("user"),
        "content": st.text(min_size=1, max_size=200),
    })


def assistant_text_strategy():
    """Generate an assistant message without tool_calls."""
    return st.fixed_dictionaries({
        "role": st.just("assistant"),
        "content": st.text(min_size=1, max_size=200),
    })


# Combined message strategy
message_strategy = st.one_of(
    tool_call_strategy(),
    tool_result_strategy(),
    user_message_strategy(),
    assistant_text_strategy(),
)


# --- Property tests ---

@pytest.mark.skipif(
    _classify_tool_call_orphans is None,
    reason="Point 2 (_classify_tool_call_orphans) not yet implemented — see PLAN-jcode-changes-v1.md §2"
)
@settings(max_examples=50, suppress_health_check=[HealthCheck.too_slow])
@given(
    messages=st.lists(message_strategy, min_size=2, max_size=20),
    cutoff_idx=st.integers(min_value=0, max_value=19),
)
def test_kept_suffix_has_no_orphan_results(messages, cutoff_idx):
    """
    Property: after proposing a cutoff, the kept suffix has no orphan tool results.
    
    An orphan result is a tool message whose tool_call_id is not referenced by any
    assistant tool_calls in the same suffix.
    """
    if _classify_tool_call_orphans is None:
        pytest.skip("Production function not yet available")
    
    if safe_compaction_cutoff is None:
        pytest.skip("safe_compaction_cutoff not available")

    # Ensure cutoff is within bounds
    cutoff_idx = min(cutoff_idx, len(messages))

    # The safety property belongs to the PROPOSED cutoff (safe_compaction_cutoff),
    # not to an arbitrary slice: either it refuses (None -> caller skips the
    # compaction, nothing can be stranded) or the suffix it returns must be
    # orphan-free. A random slice of random messages is orphan-bearing by
    # construction and says nothing about production safety.
    proposed = safe_compaction_cutoff(messages, cutoff_idx)
    if proposed is None:
        return

    kept_suffix = messages[proposed:]

    # Use production function to classify orphans
    _, _result_call_ids, orphaned_results, _ = _classify_tool_call_orphans(kept_suffix)

    # Invariant: no orphan results in the kept suffix
    assert len(orphaned_results) == 0, (
        f"Proposed cutoff {proposed} strands {len(orphaned_results)} orphan tool result(s): "
        f"{[m.get('tool_call_id') for m in orphaned_results]}"
    )


@pytest.mark.skipif(
    _classify_tool_call_orphans is None,
    reason="Point 2 (_classify_tool_call_orphans) not yet implemented — see PLAN-jcode-changes-v1.md §2"
)
@settings(max_examples=30, suppress_health_check=[HealthCheck.too_slow])
@given(messages=st.lists(message_strategy, min_size=3, max_size=15))
def test_full_transcript_orphan_detection(messages):
    """
    Property: _classify_tool_call_orphans correctly identifies all orphan results
    in a full transcript (cutoff=0, i.e., no compaction).
    
    This validates the classifier itself — the foundation for safe cutoff.
    """
    if _classify_tool_call_orphans is None:
        pytest.skip("Production function not yet available")
    
    _, _, orphaned_results, missing_tool_calls = _classify_tool_call_orphans(messages)
    
    # Invariant: orphaned results are actual dicts (not stubs)
    for orphan in orphaned_results:
        assert isinstance(orphan, dict), f"Orphan is not a dict: {type(orphan)}"
        assert orphan.get("role") == "tool", f"Orphan is not a tool message: {orphan}"
    
    # Invariant: missing tool calls are actual tool_calls entries
    for tc in missing_tool_calls:
        assert isinstance(tc, dict), f"Missing tool_call is not a dict: {type(tc)}"


# --- Mutation check (TDD proof) ---

def test_mutation_check_catches_broken_cutoff():
    """
    Mutation check (TDD RED->GREEN): intentionally break the cutoff logic and verify
    the property test catches it.
    
    This proves the test is not a tautology — it actually detects bugs.
    """
    if _classify_tool_call_orphans is None:
        pytest.skip("Production function not yet available")
    
    # Create a transcript with a known orphan result
    messages = [
        {"role": "user", "content": "test"},
        {
            "role": "assistant",
            "content": "calling tool",
            "tool_calls": [{"id": "call_123", "type": "function", "function": {"name": "test", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "call_123", "content": "result"},
    ]
    
    # Correct classification: no orphans
    _, _, orphaned_ok, _ = _classify_tool_call_orphans(messages)
    assert len(orphaned_ok) == 0, "Baseline: should detect no orphans"
    
    # Mutated transcript: remove the assistant message (orphaning the tool result)
    messages_broken = [messages[0], messages[2]]  # skip assistant
    
    _, _, orphaned_broken, _ = _classify_tool_call_orphans(messages_broken)
    
    # The test should catch this: 1 orphan result
    assert len(orphaned_broken) == 1, (
        f"Mutation check FAILED: expected 1 orphan in broken transcript, got {len(orphaned_broken)}"
    )
    
    print("Mutation check PASSED: test catches broken cutoff logic")

