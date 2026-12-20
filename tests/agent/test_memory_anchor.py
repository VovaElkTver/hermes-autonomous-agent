"""Task 8d phase 2: AnchorProvider seam + schema v2 (persona-bound signatures).

Consultant amendments on top of the task-8d design (these override the design):
1. ONE v2 scheme with persona_id — the "migrate v1" section is DROPPED: no old
   signatures exist (/etc/hermes is not deployed, commits never pushed). An
   unrecognized format is unknown through fail-closed verification.
2. Low-level label shapes are UNCHANGED: agent_inferred / external_derived are
   not signed and stay valid as-is; persona_id enters only the signed
   user_explicit tuple.
3. unsigned → unknown is tested ONLY for user_explicit.

Covers (design §8): provider selection order fixed in code (system > agency >
home), a planted home anchor cannot downgrade a live system anchor, v2
signatures are not transferable across personas, revocation is persona-scoped
(v2 pairs) while bare-hash lines stay machine-wide, an unknown persona_id in
the registry fails closed, the label text is byte-identical to 8c 2b, agency
stubs fail closed, trust/ is protected from file tools, and first-ON with an
absent key writes nothing (no migration).
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import os
import stat as stat_mod
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TOOL_PATH = _REPO_ROOT / "scripts" / "memory-sign-tool.py"


def _mp():
    import agent.memory_provenance as mp
    return mp


def _ma():
    import agent.memory_anchor as ma
    return ma


def _load_signer_tool():
    spec = importlib.util.spec_from_file_location("memory_sign_tool", _TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _keypair(tmp_path: Path, name: str):
    priv = Ed25519PrivateKey.generate()
    pub_path = tmp_path / f"{name}.pub"
    pub_path.write_bytes(priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return priv, pub_path


def _signed_entry(sig: str, body: str) -> str:
    return f"[hermes-memory origin=user_explicit by=user sig={sig}]\n{body}"


def _persona_home(tmp_path: Path, name: str) -> Path:
    """A named profile home: profile_name_for_home maps <root>/profiles/<n> → <n>."""
    home = tmp_path / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    return home


@pytest.fixture
def system_anchor(tmp_path, monkeypatch):
    """A live system anchor through the test seam: monkeypatched constants,
    ownership check opened (a ps-owned tmp file can never be root-owned).
    Selection reads the same constants, so SystemAnchor is selected."""
    mp = _mp()
    priv, pub_path = _keypair(tmp_path, "sys")
    monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub_path))
    monkeypatch.setattr(mp, "REVOKED_PATH", str(tmp_path / "revoked"))
    monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
    return SimpleNamespace(mp=mp, priv=priv, pub=pub_path, tmp=tmp_path)


def _sig_for(priv, body: str, persona: str = "default") -> str:
    tool = _load_signer_tool()
    return tool.sig_b64(tool.sign_body(priv, body, persona))


# =========================================================================
# Provider selection — fixed in code, not config, not env
# =========================================================================

class TestProviderSelection:
    def test_system_anchor_wins_over_planted_home(self, system_anchor, tmp_path, monkeypatch):
        # Design §8.1: system anchor present ⇒ HomeAnchor is NOT selected, even
        # with a full home trust/ tree planted in $HERMES_HOME.
        ma = _ma()
        home = _persona_home(tmp_path, "alpha")
        trust = home / "trust"
        trust.mkdir(parents=True)
        _priv_h, pub_h = _keypair(tmp_path, "home")
        (trust / "pubkey").write_bytes(pub_h.read_bytes())
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
        assert ma.select_provider().anchor_level() == "system"

    def test_planted_home_anchor_cannot_downgrade(self, system_anchor, tmp_path, monkeypatch):
        # Design §8.2: the agent plants its own keypair in trust/ while the
        # system anchor is live; its signature reads unknown, selection unchanged.
        ma = _ma()
        mp = system_anchor.mp
        home = _persona_home(tmp_path, "alpha")
        trust = home / "trust"
        trust.mkdir(parents=True)
        priv_h, pub_h = _keypair(tmp_path, "home")
        (trust / "pubkey").write_bytes(pub_h.read_bytes())
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
        assert ma.select_provider().anchor_level() == "system"
        forged = _signed_entry(_sig_for(priv_h, "evil", "default"), "evil")
        assert mp.split_entry(forged)[0] == "unknown"

    def test_agency_marker_selected_only_when_no_system(self, system_anchor, tmp_path, monkeypatch):
        ma = _ma()
        home = _persona_home(tmp_path, "alpha")
        (home / "trust").mkdir(parents=True)
        (home / "trust" / "agency.marker").write_text("agency\n", encoding="utf-8")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
        # System anchor live ⇒ marker ignored.
        assert ma.select_provider().anchor_level() == "system"
        # System anchor gone (admin removal) ⇒ marker wins over home fallback.
        monkeypatch.setattr(system_anchor.mp, "PUBKEY_PATH", str(tmp_path / "absent"))
        provider = ma.select_provider()
        assert provider.anchor_level() == "agency"
        with pytest.raises(ma.AgencyNotConfigured):
            provider.get_public_key()

    def test_no_system_no_marker_falls_home(self, system_anchor, tmp_path, monkeypatch):
        ma = _ma()
        home = _persona_home(tmp_path, "alpha")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
        monkeypatch.setattr(system_anchor.mp, "PUBKEY_PATH", str(tmp_path / "absent"))
        assert ma.select_provider().anchor_level() == "home"


# =========================================================================
# Schema v2 — persona-bound signatures
# =========================================================================

class TestV2PersonaBinding:
    def test_v2_tuple_includes_persona_and_label_text_unchanged(self, system_anchor):
        # Task item 3: the label TEXT stays byte-identical to 8c 2b; only the
        # signed tuple changes. v2 = scheme ‖ len(pid) ‖ pid ‖ sha256(body) ‖ origin.
        mp = system_anchor.mp
        tool = _load_signer_tool()
        body = "fact A"
        h = hashlib.sha256(body.encode("utf-8")).hexdigest()
        expected = (b"hermes-memory-prov-v2\x00" + b"7:default\x00"
                    + h.encode("ascii") + b"\x00user_explicit")
        assert mp.signed_payload("default", body) == expected
        assert tool.signed_bytes("default", body) == expected
        sig = tool.sig_b64(system_anchor.priv.sign(expected))
        label = mp.signed_label(sig)
        assert label == f"[hermes-memory origin=user_explicit by=user sig={sig}]"
        assert "anchor" not in label
        assert mp.SIGNED_LABEL_RE.match(label.splitlines()[0] if "\n" in label else label)

    def test_signature_not_transferable_across_personas(self, system_anchor, tmp_path, monkeypatch):
        # Design §8.3: copy a signed entry from persona A to persona B ⇒ unknown.
        mp = system_anchor.mp
        home_a = _persona_home(tmp_path, "alpha")
        home_b = _persona_home(tmp_path, "beta")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_a)
        body = "fact A"
        entry = _signed_entry(_sig_for(system_anchor.priv, body, "alpha"), body)
        assert mp.split_entry(entry)[0] == "user_explicit"
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_b)
        assert mp.split_entry(entry)[0] == "unknown"
        # The SAME entry still verifies in its own persona — binding, not expiry.
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_a)
        assert mp.split_entry(entry)[0] == "user_explicit"

    def test_revocation_scoped_to_persona(self, system_anchor, tmp_path, monkeypatch):
        # Design §8.4: revoking in A does not affect B (v2 pairs); a bare-hash
        # line keeps the machine-wide v1 effect (revocation only ever expands).
        mp = system_anchor.mp
        home_a = _persona_home(tmp_path, "alpha")
        home_b = _persona_home(tmp_path, "beta")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_a)
        body = "fact A"
        ha = hashlib.sha256(body.encode()).hexdigest()
        entry_a = _signed_entry(_sig_for(system_anchor.priv, body, "alpha"), body)
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_b)
        entry_b = _signed_entry(_sig_for(system_anchor.priv, body, "beta"), body)
        revoked = tmp_path / "revoked"
        revoked.write_text(f"alpha {ha}\n", encoding="utf-8")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_a)
        assert mp.split_entry(entry_a)[0] == "unknown"
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_b)
        assert mp.split_entry(entry_b)[0] == "user_explicit"
        # Bare hash line: machine-wide, both personas.
        revoked.write_text(ha + "\n", encoding="utf-8")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_a)
        assert mp.split_entry(entry_a)[0] == "unknown"
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home_b)
        assert mp.split_entry(entry_b)[0] == "unknown"

    def test_unknown_persona_id_fails_closed(self, system_anchor, tmp_path, monkeypatch):
        # Design §8.5: registry present and the current id not in it ⇒ unknown.
        # Registry absent ⇒ the check is skipped (fail-open on absence only).
        mp = system_anchor.mp
        home = _persona_home(tmp_path, "alpha")
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home)
        body = "fact A"
        entry = _signed_entry(_sig_for(system_anchor.priv, body, "alpha"), body)
        assert mp.split_entry(entry)[0] == "user_explicit"
        trust = home / "trust"
        trust.mkdir(parents=True)
        (trust / "personas.json").write_text('["beta"]\n', encoding="utf-8")
        assert mp.split_entry(entry)[0] == "unknown"
        (trust / "personas.json").write_text('["alpha", "beta"]\n', encoding="utf-8")
        assert mp.split_entry(entry)[0] == "user_explicit"
        (trust / "personas.json").write_text("not json", encoding="utf-8")
        assert mp.split_entry(entry)[0] == "unknown"  # unparsable registry ⇒ fail-closed

    def test_low_level_labels_unsigned_stay_valid(self, system_anchor):
        # Consultant correction 3: unsigned → unknown ONLY for user_explicit;
        # agent_inferred / external_derived are unsigned and remain valid.
        mp = system_anchor.mp
        agent_label = "[hermes-memory origin=agent_inferred by=assistant_tool]\nfact A"
        ext_label = "[hermes-memory origin=external_derived by=background_review]\nfact B"
        assert mp.split_entry(agent_label) == ("agent_inferred", "assistant_tool", "fact A")
        assert mp.split_entry(ext_label) == ("external_derived", "background_review", "fact B")
        forged = "[hermes-memory origin=user_explicit by=user]\nfact A"
        assert mp.split_entry(forged)[0] == "unknown"


# =========================================================================
# Agency layer stubs — fail closed
# =========================================================================

class TestAgencyStubs:
    def test_all_stubs_raise(self):
        from agent import agency_client as ac
        assert issubclass(ac.AgencyNotConfigured, Exception)
        for call in (ac.get_position, ac.request_certificate,
                     lambda: ac.sign(b"payload")):
            with pytest.raises(ac.AgencyNotConfigured):
                call()
        with pytest.raises(ac.AgencyNotConfigured):
            ac.verify_envelope({})

    def test_agency_anchor_fail_closed(self):
        ma = _ma()
        provider = ma.AgencyAnchor()
        assert provider.anchor_level() == "agency"
        for call in (provider.get_public_key,
                     lambda: provider.is_revoked("default", "h"),
                     lambda: provider.signing_invocation("promote", "memory", "x")):
            with pytest.raises(ma.AgencyNotConfigured):
                call()


# =========================================================================
# trust/ protected from file tools
# =========================================================================

class TestTrustDirProtection:
    def test_trust_and_memories_write_denied_for_file_tools(self, tmp_path, monkeypatch):
        import agent.file_safety as fs
        monkeypatch.setattr(fs, "_hermes_home_path", lambda: tmp_path)
        assert fs.is_write_denied(str(tmp_path / "trust" / "pubkey")) is True
        assert fs.is_write_denied(str(tmp_path / "trust" / "revoked")) is True
        assert fs.is_write_denied(str(tmp_path / "memories" / "MEMORY.md")) is True

    def test_memory_store_internal_write_works(self, tmp_path, monkeypatch):
        mp = _mp()
        monkeypatch.setattr(mp, "enabled", lambda: True)
        monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
        from tools.memory_tool import MemoryStore
        s = MemoryStore(memory_char_limit=2000, user_char_limit=2000, auto_retention=False,
                        provenance=mp.MemoryProvenance(None))
        s.load_from_disk()
        r = s.add("memory", "internal write works")
        assert r["success"] is True


# =========================================================================
# No migration: first ON with absent key writes nothing
# =========================================================================

class TestNoMigration:
    def test_first_on_absent_key_writes_nothing(self, tmp_path, monkeypatch):
        mp = _mp()
        monkeypatch.setattr(mp, "enabled", lambda: True)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(tmp_path / "absent.pub"))
        home = tmp_path
        (home / "memories").mkdir()
        mem = home / "memories" / "MEMORY.md"
        mem.write_text("fact A\n§\nfact B\n", encoding="utf-8")
        before = mem.read_bytes()
        monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: home / "memories")
        from tools.memory_tool import MemoryStore
        store = MemoryStore(memory_char_limit=2000, user_char_limit=2000, auto_retention=False)
        store.load_from_disk()
        # Every entry reads unknown; the store file is byte-identical; no migration
        # artifacts: no trust/ tree, no state.db (provenance records live nowhere).
        path = home / "memories" / "MEMORY.md"
        entries = MemoryStore._read_file(path)
        assert [mp.split_entry(e)[0] for e in entries] == ["unknown", "unknown"]
        assert mem.read_bytes() == before
        assert not (home / "trust").exists()
        assert not (home / "state.db").exists()