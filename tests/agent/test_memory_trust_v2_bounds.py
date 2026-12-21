"""Task 9 П4: the extended v2 signed payload keeps injectivity — every variable-length
field is length-prefixed, so distinct (persona, body, origins) tuples can never share
signature bytes, including when values contain NUL or non-ASCII characters. The legacy
``signed_payload`` bytes are frozen (8e pin) and stay distinct from the ext payload.

Red on base: agent.memory_provenance.signed_payload_ext does not exist.
"""
from __future__ import annotations

import base64
import hashlib

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _mp():
    try:
        import agent.memory_provenance as mp
    except ImportError:
        pytest.fail("agent.memory_provenance missing (task 8b not implemented)")
    return mp


def _ext(mp, persona_id, body, origins):
    fn = getattr(mp, "signed_payload_ext", None)
    if fn is None:
        pytest.fail("agent.memory_provenance.signed_payload_ext missing (task 9 П4)")
    return fn(persona_id, body, origins)


class TestExtPayloadInjectivity:
    def test_nul_inside_origins_value_does_not_collide(self):
        mp = _mp()
        # Without a per-origin length prefix, ["a\0b"] and ["a","b"] encode identically.
        assert _ext(mp, "P", "body", ("a\0b",)) != _ext(mp, "P", "body", ("a", "b"))

    def test_nul_in_persona_does_not_collide_with_origins(self):
        mp = _mp()
        assert _ext(mp, "a\0b", "body", ("x",)) != _ext(mp, "a", "body", ("b\0x",))

    def test_body_change_always_changes_payload(self):
        mp = _mp()
        assert _ext(mp, "P", "body A", ("user_explicit",)) != _ext(mp, "P", "body B", ("user_explicit",))

    def test_unicode_origins_are_distinct(self):
        mp = _mp()
        # NFC vs NFD "é" (one codepoint vs e+combining accent): distinct byte lengths.
        assert _ext(mp, "P", "body", ("\u00e9",)) != _ext(mp, "P", "body", ("e\u0301",))
        assert _ext(mp, "P", "body", ("user_explicit",)) != _ext(mp, "P", "body", ("user_explicit", "unknown"))

    def test_legacy_payload_bytes_unchanged(self):
        mp = _mp()
        import hashlib
        pid = b"default"
        body_hash = hashlib.sha256(b"fact").hexdigest().encode("ascii")
        expected = (b"hermes-memory-prov-v2\x00" + str(len(pid)).encode("ascii") + b":" + pid
                    + b"\x00" + body_hash + b"\x00user_explicit")
        assert mp.signed_payload("default", "fact") == expected

    def test_ext_payload_differs_from_legacy(self):
        mp = _mp()
        assert _ext(mp, "default", "fact", ("user_explicit",)) != mp.signed_payload("default", "fact")


class TestExtSignatureVerification:
    @pytest.fixture
    def keypair(self, tmp_path, monkeypatch):
        mp = _mp()
        priv = Ed25519PrivateKey.generate()
        pem_pub = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        pub_path = tmp_path / "pubkey"
        pub_path.write_bytes(pem_pub)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub_path))
        monkeypatch.setattr(mp, "REVOKED_PATH", str(tmp_path / "revoked"))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        return mp, priv

    def test_sig_valid_only_for_matching_origins(self, keypair):
        mp, priv = keypair
        body = "consolidated fact"
        sig = base64.urlsafe_b64encode(
            priv.sign(_ext(mp, "default", body, ("user_explicit", "agent_inferred")))).decode().rstrip("=")
        entry = (f"[hermes-memory origin=user_explicit by=user "
                 f"origins=user_explicit,agent_inferred sig={sig}]\n{body}")
        assert mp.split_entry(entry)[0] == "user_explicit"
        # Same sig, different claimed origins ⇒ unknown (the label lies, the sig refuses).
        lied = (f"[hermes-memory origin=user_explicit by=user "
                f"origins=user_explicit,external_derived sig={sig}]\n{body}")
        assert mp.split_entry(lied)[0] == "unknown"

    def test_nul_in_origins_label_is_inert(self):
        mp = _mp()
        entry = "[hermes-memory origin=agent_inferred by=assistant_tool origins=a\0b]\nbody"
        # The NUL never parses as a label: the whole line rides as content, unknown.
        assert mp.split_entry(entry) == ("unknown", "unrecorded", entry)
        assert mp.render_verified_entry(entry) == entry


class TestOriginsLabelRoundTrip:
    def test_unsigned_origins_label_parses_and_renders_identical(self):
        mp = _mp()
        render = getattr(mp, "render_merge_label", None)
        assert render is not None, "render_merge_label missing (task 9)"
        label = render("external_derived", "assistant_tool",
                       ("user_explicit", "agent_inferred", "external_derived"), None)
        entry = label + "\nbody"
        assert mp.split_entry(entry)[0] == "external_derived"
        assert mp.render_verified_entry(entry) == entry  # verified status ⇒ byte-identical
        origins_fn = getattr(mp, "entry_origins", None)
        assert origins_fn is not None
        assert origins_fn(entry) == ("user_explicit", "agent_inferred", "external_derived")

    def test_degenerate_single_origin_renders_plain_label(self):
        mp = _mp()
        render = getattr(mp, "render_merge_label", None)
        assert render is not None
        label = render("agent_inferred", "assistant_tool", ("agent_inferred",), None)
        assert label == "[hermes-memory origin=agent_inferred by=assistant_tool]"


class TestTrustMappingTable:
    """task 10b П1: the З8 origin → З9/З10 level table is a fixed constant and the
    only source of the mapping — recall (level_of) reads it, nothing restates it."""

    def test_table_exists_with_four_rows(self):
        mp = _mp()
        import agent.memory_trust as mt
        table = getattr(mp, "ORIGIN_TRUST_MAP", None)
        assert table is not None, "agent.memory_provenance.ORIGIN_TRUST_MAP missing (task 10b П1)"
        assert len(table) == 4
        assert set(table) == set(mp.ORIGINS)
        assert set(table.values()) <= set(mt.LEVELS)
        # The shipped mapping (З9): user_explicit signed ⇒ trusted; agent_inferred
        # without a signature is never user-attested (unknown); external_derived ⇒
        # untrusted; the origin=unknown row is the table floor — task 9b B adds the
        # level_of override that UNLABELED entries are untrusted while the flag is
        # ON (pinned by test_memory_consolidation_trust.py test_level_of_mapping
        # and test_memory_recall_trust.py test_unlabeled_entry_wrapped_as_untrusted).
        assert table["user_explicit"] == "trusted"
        assert table["agent_inferred"] == "unknown"
        assert table["external_derived"] == "untrusted"
        assert table["unknown"] == "unknown"

    def test_level_of_and_rank_read_the_constant(self):
        mp = _mp()
        import agent.memory_trust as mt
        assert mt.ORIGIN_TRUST_MAP is mp.ORIGIN_TRUST_MAP  # no duplicated values
        assert mt._ORIGIN_RANK is mp._ORIGIN_RANK
        for origin, level in mp.ORIGIN_TRUST_MAP.items():
            assert mt.level_of(origin, "assistant_tool", origin == "user_explicit") == level
        # Rank function: increasing trust unknown=0 = external_derived(0) <
        # agent_inferred=1 < user_explicit=2; level trust never drops with rank.
        rank = mp._ORIGIN_RANK
        assert (rank["unknown"], rank["external_derived"],
                rank["agent_inferred"], rank["user_explicit"]) == (0, 0, 1, 2)
        for a in mp.ORIGINS:
            for b in mp.ORIGINS:
                if rank[a] < rank[b]:
                    assert mt._LEVEL_RANK[mp.ORIGIN_TRUST_MAP[a]] >= mt._LEVEL_RANK[mp.ORIGIN_TRUST_MAP[b]]


class TestLegacyTailInjectivity:
    """task 10b П3: the legacy payload's tail is the CONSTANT b"\x00user_explicit" —
    origin is not a variable field there, so no (persona, origin) pair can collide
    through it. Persona is length-prefixed and the body enters only as fixed-width
    hex, so distinct (persona, body) pairs give distinct byte inputs even with
    NUL/delimiter soup inside the persona (prove-by-test, З8e shape)."""

    _ADVERSARIAL = ("P", "a\0b", ":", "0" * 64, "P\0user_explicit",
                    "x:" + "y\0" * 40, "\0", "1:a", "a" * 65)

    def test_tail_is_constant_origin(self):
        mp = _mp()
        for pid in self._ADVERSARIAL:
            assert mp.signed_payload(pid, "b").endswith(b"\x00user_explicit")

    def test_distinct_pairs_yield_distinct_payloads(self):
        mp = _mp()
        seen: dict[bytes, tuple[str, str]] = {}
        for pid in self._ADVERSARIAL:
            for body in ("body", "b\0dy", "x" * 200):
                payload = mp.signed_payload(pid, body)
                assert seen.setdefault(payload, (pid, body)) == (pid, body), \
                    f"payload collision: {seen[payload]} vs {(pid, body)}"

    def test_legacy_payload_parses_back_uniquely(self):
        # scheme ‖ len(pid) ":" pid "\x00" sha256hex(64) "\x00user_explicit" — the
        # length prefix bounds the persona and the digest is hex-only, so no byte
        # string has two parses.
        mp = _mp()

        def parse(payload: bytes):
            rest = payload[len(mp._SCHEME_V2):]
            n, _, rest = rest.partition(b":")
            pid = rest[:int(n)]
            rest = rest[int(n):]  # the ":" was consumed by partition; the NUL follows the pid
            assert rest[:1] == b"\x00"
            digest, _, tail = rest[1:].partition(b"\x00")
            assert tail == b"user_explicit"
            return pid.decode("utf-8"), digest

        for pid in self._ADVERSARIAL:
            for body in ("body", "b\0dy"):
                got_pid, got_digest = parse(mp.signed_payload(pid, body))
                assert got_pid == pid
                assert got_digest == hashlib.sha256(body.encode("utf-8")).hexdigest().encode()


class TestSignatureVerificationBoundary:
    """task 10b П5: verification is cryptographic (pub.verify), never a byte
    equality on the signature string — a forged signature of identical size and
    shape is refused; the correct one passes. (The HMAC-style comparisons in the
    codebase — revoked_contains, hash checks — already use hmac.compare_digest.)"""

    @pytest.fixture
    def anchor(self, tmp_path, monkeypatch):
        mp = _mp()
        priv = Ed25519PrivateKey.generate()
        pub_path = tmp_path / "pubkey"
        pub_path.write_bytes(priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub_path))
        monkeypatch.setattr(mp, "REVOKED_PATH", str(tmp_path / "revoked"))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        return mp, priv

    def test_forged_same_size_sig_fails_correct_passes(self, anchor):
        mp, priv = anchor
        body = "probe fact"
        sig = base64.urlsafe_b64encode(
            priv.sign(mp.signed_payload("default", body))).decode().rstrip("=")
        entry = f"[hermes-memory origin=user_explicit by=user sig={sig}]\n{body}"
        assert mp.split_entry(entry)[0] == "user_explicit"
        # Flip the FIRST sig char: the 86-char base64url sig carries 2 padding chars,
        # so a last-char flip (e.g. A→B) can land in the discarded padding bits and
        # decode to the identical signature — the first char always changes the bytes.
        forged_char = "A" if sig[0] != "A" else "B"
        forged = f"[hermes-memory origin=user_explicit by=user sig={forged_char}{sig[1:]}]\n{body}"
        assert len(forged) == len(entry)  # same size and shape
        assert mp.split_entry(forged)[0] == "unknown"