"""Regression tests for ``_salvage_json`` (agent.planning_multistage).

The planner stages demand a single JSON object (SCHEMA_RULE), but the model
sometimes emits prose around it, fences it, or truncates a long ``facts``
array. ``_salvage_json`` recovers what it can so schema validation reports the
real missing fields (actionable for the format retry) instead of a bare
json_invalid. Portable: repo root resolved from this file, no hardcoded paths.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.planning_multistage import _salvage_json


def test_pure_object_passes_through():
    assert json.loads(_salvage_json('{"facts": []}')) == {"facts": []}


def test_prose_prefix_is_stripped():
    raw = 'Fresh read-back confirms: {"facts": [], "assumptions": []}'
    assert json.loads(_salvage_json(raw))["facts"] == []


def test_trailing_prose_is_ignored():
    raw = '{"a": 1} hope that helps'
    assert json.loads(_salvage_json(raw)) == {"a": 1}


def test_brackets_inside_strings_do_not_fool_counter():
    # The old depth counter counted the } and { inside the string value.
    raw = '{"claim": "use } and { here", "assumptions": []}'
    assert json.loads(_salvage_json(raw))["claim"] == "use } and { here"


def test_truncated_array_is_closed_and_parses():
    raw = '{"facts": [{"claim": "x"}, {"claim": "y"'
    parsed = json.loads(_salvage_json(raw))  # must not raise
    assert parsed["facts"][0]["claim"] == "x"
    assert parsed["facts"][1]["claim"] == "y"


def test_truncated_mid_string_is_closed_and_parses():
    raw = '{"facts": [{"claim": "tru'
    parsed = json.loads(_salvage_json(raw))  # must not raise
    assert parsed["facts"][0]["claim"] == "tru"


def test_code_fence_is_stripped():
    raw = '```json\n{"a": 1}\n```'
    assert json.loads(_salvage_json(raw)) == {"a": 1}


def test_top_level_array_fallback():
    # No braces anywhere -> the [...] fallback recovers the array.
    raw = '[1, 2, 3]'
    assert json.loads(_salvage_json(raw)) == [1, 2, 3]


def test_bracket_in_prose_before_json_does_not_win():
    # A '[' in prose must not be mistaken for the JSON container.
    raw = 'see [1] then {"a": 1}'
    assert json.loads(_salvage_json(raw)) == {"a": 1}


def test_no_json_returns_original():
    raw = 'just prose, no json at all'
    assert _salvage_json(raw) == raw


def test_transposed_trailing_closers_repaired():
    # run-0074 pattern: a trailing ']}' written as '}' ']'. The salvaged
    # output must parse (misplaced closer dropped, open container closed).
    raw = '{"facts": [{"claim": "x"}], "blocking": ["q"}]'
    parsed = json.loads(_salvage_json(raw))
    assert parsed["blocking"] == ["q"]
    assert parsed["facts"][0]["claim"] == "x"


def test_valid_json_with_brace_in_string_is_byte_identical():
    # Repair must never touch output that already parses.
    raw = '{"a": [1, 2], "b": {"c": "}"}}'
    assert _salvage_json(raw) == raw