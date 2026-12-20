"""Task 9 П4: the extended v2 signed payload keeps injectivity — every variable-length
field is length-prefixed, so distinct (persona, body, origins) tuples can never share
signature bytes, including when values contain NUL or non-ASCII characters. The legacy
``signed_payload`` bytes are frozen (8e pin) and stay distinct from the ext payload.

Red on base: agent.memory_provenance.signed_payload_ext does not exist.
"""
from __future__ import annotations

import base64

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