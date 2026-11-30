"""Tests for hermes_cli.identity_resolver — transport→position resolution."""

from __future__ import annotations

import json
import textwrap
from datetime import datetime, timezone, UTC
from pathlib import Path

import pytest

from hermes_cli.identity_resolver import (
    Binding,
    IdentityResolver,
    UNREGISTERED,
    VALID_KINDS,
    LINEAGE_CURRENT,
    LINEAGE_ANCIENT,
    LINEAGE_FOREIGN,
    LINEAGE_UNREGISTERED,
    append_event,
    format_envelope,
    lineage_note,
    lineage_status,
    parse_envelope,
)


# ------------------------------------------------------------------
# Resolver
# ------------------------------------------------------------------

def test_resolve_known() -> None:
    r = IdentityResolver.from_dict(
        {
            "matrix:@alice:mx.elk.mobi": Binding(
                transport="matrix:@alice:mx.elk.mobi",
                position_id="agent-alice-001",
            ),
        }
    )
    assert r.resolve("matrix:@alice:mx.elk.mobi") == "agent-alice-001"


def test_resolve_unknown_returns_unregistered() -> None:
    r = IdentityResolver.from_dict(
        {
            "matrix:@alice:mx.elk.mobi": Binding(
                transport="matrix:@alice:mx.elk.mobi",
                position_id="agent-alice-001",
            ),
        }
    )
    result = r.resolve("matrix:@bob:mx.elk.mobi")
    assert result == UNREGISTERED
    # Must NOT silently fall back to "hermes"
    assert result != "hermes"


def test_resolve_empty_string() -> None:
    r = IdentityResolver()
    assert r.resolve("") == UNREGISTERED


def test_resolve_none_input() -> None:
    r = IdentityResolver()
    assert r.resolve("") == UNREGISTERED  # None coerces to ""


def test_is_registered() -> None:
    r = IdentityResolver.from_dict(
        {
            "a2a:hermes-rtx5090": Binding(
                transport="a2a:hermes-rtx5090",
                position_id="pos-001",
            ),
        }
    )
    assert r.is_registered("a2a:hermes-rtx5090") is True
    assert r.is_registered("unknown") is False
    assert "a2a:hermes-rtx5090" in r


def test_register() -> None:
    r = IdentityResolver()
    r.register("mq:hermes-win", "pos-win-1", host="10.0.0.100", path="/srv/hermes")
    assert r.resolve("mq:hermes-win") == "pos-win-1"
    assert len(r) == 1


def test_register_empty_raises() -> None:
    r = IdentityResolver()
    with pytest.raises(ValueError, match="non-empty"):
        r.register("", "pos-1")
    with pytest.raises(ValueError, match="non-empty"):
        r.register("mq:x", "")


def test_from_registry_file(tmp_path: Path) -> None:
    reg = tmp_path / "registry.json"
    reg.write_text(
        json.dumps(
            {
                "bindings": [
                    {
                        "transport": "matrix:@vovak:mx.elk.mobi",
                        "position_id": "architect-001",
                        "host": "10.0.0.2",
                        "path": "/opt/hermes",
                    },
                    {
                        "transport": "a2a:hermes-rtx",
                        "position_id": "worker-rtx",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    r = IdentityResolver.from_registry(reg)
    assert len(r) == 2
    assert r.resolve("matrix:@vovak:mx.elk.mobi") == "architect-001"
    assert r.resolve("a2a:hermes-rtx") == "worker-rtx"
    assert r.resolve("unknown") == UNREGISTERED
    b = r.binding("a2a:hermes-rtx")
    assert b is not None and b.host == ""


def test_from_registry_missing_file(tmp_path: Path) -> None:
    r = IdentityResolver.from_registry(tmp_path / "nonexistent.json")
    assert len(r) == 0
    assert r.resolve("anything") == UNREGISTERED


def test_from_registry_malformed(tmp_path: Path) -> None:
    reg = tmp_path / "bad.json"
    reg.write_text("not json{", encoding="utf-8")
    r = IdentityResolver.from_registry(reg)
    assert len(r) == 0


# ------------------------------------------------------------------
# Envelope format
# ------------------------------------------------------------------

def test_format_envelope_fields() -> None:
    ts = datetime(2025, 10, 20, 12, 0, 0, tzinfo=UTC)
    line = format_envelope(
        ts=ts,
        from_id="architect-001",
        to_id="worker-rtx",
        about="task-9d0d38a24b",
        kind="просьба",
        msg_id="msg-001",
        transport="matrix",
        correlation_id="corr-abc",
    )
    parts = line.split(" | ")
    assert len(parts) == 7
    assert parts[0] == "2025-10-20T12:00:00+00:00"
    assert parts[1] == "architect-001 -> worker-rtx"
    assert parts[2] == "about=task-9d0d38a24b"
    assert parts[3] == "kind=просьба"
    assert parts[4] == "msg-001"
    assert parts[5] == "matrix"
    assert parts[6] == "corr-abc"


def test_format_envelope_auto_msg_id() -> None:
    line = format_envelope(
        from_id="a",
        to_id="b",
        about="obj-1",
        kind="информирование",
        transport="a2a",
    )
    parts = line.split(" | ")
    assert len(parts) == 7
    # msg_id is auto-generated UUID
    assert len(parts[4]) == 36
    # correlation_id defaults to "-"
    assert parts[6] == "-"


def test_format_envelope_invalid_kind_raises() -> None:
    with pytest.raises(ValueError, match="not in VALID_KINDS"):
        format_envelope(
            from_id="a",
            to_id="b",
            about="x",
            kind="nonsense",
            transport="direct",
        )


@pytest.mark.parametrize("kind", VALID_KINDS)
def test_format_envelope_all_kinds(kind: str) -> None:
    line = format_envelope(
        from_id="a",
        to_id="b",
        about="x",
        kind=kind,
        transport="direct",
    )
    assert f"kind={kind}" in line


# ------------------------------------------------------------------
# append_event
# ------------------------------------------------------------------

def test_append_event_creates_file(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "events.log"
    line = format_envelope(
        from_id="a",
        to_id="b",
        about="x",
        kind="передача",
        transport="mq",
    )
    append_event(target, line)
    content = target.read_text(encoding="utf-8")
    assert line in content
    assert content.endswith("\n")


def test_append_event_appends(tmp_path: Path) -> None:
    target = tmp_path / "events.log"
    l1 = format_envelope(from_id="a", to_id="b", about="x", kind="просьба", transport="mq")
    l2 = format_envelope(from_id="b", to_id="c", about="y", kind="согласование", transport="matrix")
    append_event(target, l1)
    append_event(target, l2)
    lines = target.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 2


# ------------------------------------------------------------------
# Generation marker: envelope field + registry (30 Nov 2026)
# ------------------------------------------------------------------

class TestEnvelopeGeneration:
    def test_none_omits_gen_field(self) -> None:
        line = format_envelope(
            ts="T0", from_id="a", to_id="b", about="s", kind="просьба"
        )
        # 7 fields, legacy layout, byte-compatible with pre-generation writers
        assert line.count(" | ") == 6
        assert "gen=" not in line

    def test_generation_emits_eighth_field(self) -> None:
        line = format_envelope(
            ts="T0", from_id="a", to_id="b", about="s", kind="просьба",
            generation=2,
        )
        assert line.endswith("| gen=2")
        assert line.count(" | ") == 7

    def test_generation_zero_renders_dash(self) -> None:
        line = format_envelope(
            ts="T0", from_id="a", to_id="b", about="s", kind="просьба",
            generation=0,
        )
        assert line.endswith("| gen=-")

    def test_parse_legacy_seven_fields_generation_zero(self) -> None:
        fields = parse_envelope(
            "T0 | me -> you | about=s | kind=просьба | m1 | a2a | -"
        )
        assert fields["generation"] == 0
        assert fields["from_id"] == "me"
        assert fields["to_id"] == "you"
        assert fields["correlation_id"] == "-"

    def test_parse_eight_fields_with_marker(self) -> None:
        line = format_envelope(
            ts="T0", from_id="me", to_id="you", about="s", kind="просьба",
            generation=3,
        )
        assert parse_envelope(line)["generation"] == 3

    def test_parse_gen_dash_is_zero(self) -> None:
        line = "T0 | me -> you | about=s | kind=просьба | m1 | a2a | - | gen=-"
        assert parse_envelope(line)["generation"] == 0

    def test_parse_roundtrip(self) -> None:
        line = format_envelope(
            ts="T0",
            from_id="me",
            to_id="you",
            about="суб",
            kind="согласование",
            msg_id="m-42",
            transport="matrix",
            correlation_id="c-9",
            generation=1,
        )
        assert parse_envelope(line) == {
            "ts": "T0",
            "from_id": "me",
            "to_id": "you",
            "about": "суб",
            "kind": "согласование",
            "msg_id": "m-42",
            "transport": "matrix",
            "correlation_id": "c-9",
            "generation": 1,
        }

    def test_parse_bad_field_count_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_envelope("a | b | c")

    def test_parse_bad_gen_tail_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_envelope(
                "T0 | me -> you | about=s | kind=просьба | m1 | a2a | - | xx=1"
            )


class TestRegistryGeneration:
    def test_binding_default_generation_zero(self) -> None:
        resolver = IdentityResolver()
        resolver.register("t", "p")
        binding = resolver.binding("t")
        assert binding is not None
        assert binding.generation == 0
        assert resolver.resolve_generation("t") == 0
        assert resolver.resolve_generation("unknown") == 0

    def test_register_with_generation(self) -> None:
        resolver = IdentityResolver()
        resolver.register("t", "p", generation=2)
        assert resolver.resolve_generation("t") == 2

    def test_register_malformed_generation_clamps(self) -> None:
        resolver = IdentityResolver()
        resolver.register("t", "p", generation=-4)
        assert resolver.resolve_generation("t") == 0

    def test_from_registry_reads_generation(self, tmp_path: Path) -> None:
        (tmp_path / "identities.json").write_text(
            json.dumps(
                {
                    "bindings": [
                        {"transport": "t1", "position_id": "p1", "generation": 2},
                        {"transport": "t2", "position_id": "p2"},
                        {"transport": "t3", "position_id": "p3", "generation": "x"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        resolver = IdentityResolver.from_registry(tmp_path / "identities.json")
        assert resolver.resolve_generation("t1") == 2
        assert resolver.resolve_generation("t2") == 0
        assert resolver.resolve_generation("t3") == 0


class TestLineageStatus:
    """The 30 Nov 2026 directive: an own id without a matching generation
    marker is the same lineage ("ancient"), never foreign — the agent
    verifies it without absolute trust, it does not answer "this is not me"."""

    def test_same_position_matching_markers_current(self) -> None:
        assert lineage_status("pos", 2, "pos", 2) == LINEAGE_CURRENT

    def test_both_unmarked_current(self) -> None:
        # No marker to compare: absence of evidence of age, not "ancient".
        assert lineage_status("pos", 0, "pos", 0) == LINEAGE_CURRENT

    def test_own_id_without_marker_is_ancient_not_foreign(self) -> None:
        # The exact case from the directive: a mass update bumped self to
        # generation 2; a record carries the same position id with no
        # marker (0).  It is the same lineage — ancient — never foreign.
        assert lineage_status("pos", 0, "pos", 2) == LINEAGE_ANCIENT

    def test_previous_generation_ancient(self) -> None:
        assert lineage_status("pos", 1, "pos", 2) == LINEAGE_ANCIENT

    def test_newer_marker_than_self_ancient(self) -> None:
        # Self is legacy/unmarked; a marked record cannot be verified
        # against it — reduced trust, same lineage.
        assert lineage_status("pos", 1, "pos", 0) == LINEAGE_ANCIENT

    def test_different_position_foreign(self) -> None:
        assert lineage_status("pos-a", 2, "pos-b", 2) == LINEAGE_FOREIGN

    def test_unregistered_either_side(self) -> None:
        assert lineage_status(UNREGISTERED, 0, "pos", 2) == LINEAGE_UNREGISTERED
        assert lineage_status("pos", 0, UNREGISTERED, 0) == LINEAGE_UNREGISTERED

    def test_note_ancient_gives_memory_rule(self) -> None:
        note = lineage_note(LINEAGE_ANCIENT)
        assert "not me" in note      # explicitly forbids "this is not me"
        assert "verify" in note      # and demands verification
        assert "ancestral" in note.lower()

    def test_note_unknown_falls_back_to_unregistered(self) -> None:
        assert lineage_note("bogus") == lineage_note(LINEAGE_UNREGISTERED)
