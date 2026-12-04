"""Controllable redaction backend: HERMES_REDACT_BACKEND switch (python default /
rust opt-in) wired through agent.redact.redact_sensitive_text.

The Rust port (fa_agent_redact_redact_sensitive_text) runs the cheap substring
gates in Rust and still calls agent.redact's own regex objects for the actual
passes, so behavior must match the Python implementation exactly. These tests
pin that parity through the WIRED path (not the raw module) and add a smoke.
"""
import json
import pathlib

import pytest

import agent.redact as R

RECORDINGS = pathlib.Path(__file__).resolve().parents[2] / "vendor" / "fa_agent_redact" / "recordings.jsonl"


def _load_records():
    return [json.loads(line) for line in open(RECORDINGS, encoding="utf-8") if line.strip()]


def test_backend_flag_exists():
    # The switch must be present on the module regardless of which backend the
    # process was imported with.
    assert hasattr(R, "_REDACT_BACKEND")
    assert hasattr(R, "_RUST_REDACT")


def test_rust_backend_matches_python_on_corpus():
    RR = pytest.importorskip(
        "fa_agent_redact_redact_sensitive_text",
        reason="Rust redaction backend not installed in this venv (maturin build)",
    )
    recs = _load_records()
    assert len(recs) >= 400, f"corpus too small: {len(recs)}"
    mismatches = []
    for rec in recs:
        args, kw = rec["args"], rec.get("kwargs", {})
        R._RUST_REDACT = None
        py_out = R.redact_sensitive_text(*args, **kw)
        R._RUST_REDACT = RR
        rs_out = R.redact_sensitive_text(*args, **kw)
        if py_out != rs_out:
            mismatches.append((args[0][:60], py_out[:60], rs_out[:60]))
    R._RUST_REDACT = None
    assert not mismatches, f"py!=rust on {len(mismatches)}/{len(recs)}; e.g. {mismatches[:3]}"


def test_rust_backend_smoke_prefix_token():
    RR = pytest.importorskip(
        "fa_agent_redact_redact_sensitive_text",
        reason="Rust redaction backend not installed in this venv (maturin build)",
    )
    R._RUST_REDACT = RR
    out = R.redact_sensitive_text("key ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh1")
    # the raw GitHub prefix token must not survive
    assert "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh1" not in out
    R._RUST_REDACT = None


def test_python_default_still_redacts_without_rust():
    # With the Rust module disabled, the pure-Python path must still redact.
    R._RUST_REDACT = None
    out = R.redact_sensitive_text("key ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh1", force=True)
    assert "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh1" not in out
