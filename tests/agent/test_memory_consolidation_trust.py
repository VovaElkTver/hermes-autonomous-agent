"""Task 9 П2+П5: consolidation metadata is computed in code — MIN trust of inputs,
origin union (lossless, no dups), signature only if ALL inputs validly signed,
atomic writes with a pre-image backup, and an audit line per merge.

Unit contract (agent.memory_trust.merge_trust):
- level = min(level_of(each input)); trusted+untrusted ⇒ untrusted (never trusted).
- retelling does not wash: an untrusted body re-authored as agent_inferred stays untrusted.
- empty input ⇒ ValueError (refusal, never a silent unknown merge).
- single input = degenerate: its own level, its own origin, plain label shape.
- origins = union of input origin lists (first-seen order, deduped).
- sig only when every input is a validly signed user_explicit AND a signer is given;
  all-signed without a signer (or a raising signer) ⇒ unsigned and level ≤ unknown.
- audit (П5): one line per merge — input hashes, result hash, level, source, timestamp.

Red on base: agent.memory_trust does not exist; the store writes no .bak, logs no audit.
"""
from __future__ import annotations

import base64
import logging

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.memory_tool import MemoryStore


def _mp():
    import agent.memory_provenance as mp
    return mp


def _mt():
    try:
        import agent.memory_trust as mt
    except ImportError:
        pytest.fail("agent.memory_trust missing (task 9 not implemented)")
    return mt


def _flag(monkeypatch, on: bool):
    monkeypatch.setattr(_mp(), "enabled", lambda: on)


class _FakeAgent:
    _memory_external_window = False
    _memory_write_origin = "assistant_tool"
    session_id = ""
    _parent_session_id = ""
    platform = "cli"


def _prov(monkeypatch, agent=None):
    _flag(monkeypatch, True)
    return _mp().MemoryProvenance(agent if agent is not None else _FakeAgent())


def _store(tmp_path, monkeypatch, prov, memory_char_limit=2000, user_char_limit=2000):
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    s = MemoryStore(memory_char_limit=memory_char_limit, user_char_limit=user_char_limit,
                    auto_retention=False, provenance=prov)
    s.load_from_disk()
    return s


def _raw(tmp_path, name="MEMORY.md") -> str:
    return (tmp_path / name).read_text(encoding="utf-8")


def _ti(body, origin, created_by="assistant_tool", signed=False, origins=()):
    mt = _mt()
    return mt.TrustInput(body=body, origin=origin, created_by=created_by,
                         signed=signed, origins=tuple(origins))


@pytest.fixture
def trust_env(tmp_path, monkeypatch):
    mp = _mp()
    priv = Ed25519PrivateKey.generate()
    pem_priv = priv.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    pem_pub = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (tmp_path / "priv.pem").write_bytes(pem_priv)
    pub_path = tmp_path / "pubkey"
    pub_path.write_bytes(pem_pub)
    monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub_path))
    monkeypatch.setattr(mp, "REVOKED_PATH", str(tmp_path / "revoked"))
    monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
    return priv


def _merge(inputs, merged_body, signer=None, source="test"):
    mt = _mt()
    return mt.merge_trust(inputs, persona_id="default", merged_body=merged_body,
                          source=source, signer=signer)


# =========================================================================
# П2 — min-trust merge (unit)
# =========================================================================

class TestMinTrustMerge:
    def test_trusted_plus_untrusted_is_untrusted(self):
        mt = _mt()
        res = _merge([_ti("a", "user_explicit", "user", signed=True),
                      _ti("b", "external_derived")], "merged")
        assert res.level == mt.UNTRUSTED

    def test_level_order_is_total(self):
        mt = _mt()
        assert mt.min_level(mt.TRUSTED, mt.USER_ATTESTED) == mt.USER_ATTESTED
        assert mt.min_level(mt.USER_ATTESTED, mt.UNKNOWN) == mt.UNKNOWN
        assert mt.min_level(mt.UNKNOWN, mt.UNTRUSTED) == mt.UNTRUSTED
        assert mt.min_level() == mt.UNKNOWN  # empty ⇒ unknown (floor)

    def test_level_of_mapping(self, monkeypatch):
        mt = _mt()
        assert mt.level_of("user_explicit", "user", True) == mt.TRUSTED
        assert mt.level_of("user_explicit", "user", False) == mt.UNKNOWN  # unsigned ⇒ never trusted
        assert mt.level_of("agent_inferred", "user", False) == mt.UNKNOWN  # 9b A: bare by=user carries no authority
        assert mt.level_of("external_derived", "assistant_tool", False) == mt.UNTRUSTED
        assert mt.level_of("agent_inferred", "assistant_tool", False) == mt.UNKNOWN
        # 9b B: unlabeled ⇒ untrusted only while the flag is ON; OFF keeps the legacy floor.
        _flag(monkeypatch, True)
        assert mt.level_of("unknown", "unrecorded", False) == mt.UNTRUSTED
        _flag(monkeypatch, False)
        assert mt.level_of("unknown", "unrecorded", False) == mt.UNKNOWN

    def test_retelling_does_not_wash_untrusted(self):
        # The attack: untrusted fact re-told by the model as agent_inferred must NOT
        # come out trusted — result level ≤ min(input levels) = untrusted.
        res = _merge([_ti("webpage said X", "external_derived"),
                      _ti("retold: webpage said X", "agent_inferred")],
                     "retold: webpage said X")
        assert res.level == _mt().UNTRUSTED

    def test_empty_input_refuses(self):
        with pytest.raises(ValueError):
            _merge([], "merged")

    def test_single_input_degenerate(self):
        mt = _mt()
        res = _merge([_ti("fact", "agent_inferred")], "fact")
        assert res.level == mt.UNKNOWN
        assert res.origins == ("agent_inferred",)
        assert res.sig is None and res.signed is False

    def test_origin_union_lossless_no_dups(self):
        res = _merge([_ti("a", "user_explicit", "user", signed=True,
                          origins=("user_explicit", "agent_inferred")),
                      _ti("b", "external_derived", origins=("external_derived", "user_explicit"))],
                     "merged")
        assert res.origins == ("user_explicit", "agent_inferred", "external_derived")

    def test_sig_only_when_all_inputs_signed(self):
        mt = _mt()
        signer = lambda pid, body, origins: "SIG86"
        both = _merge([_ti("a", "user_explicit", "user", signed=True),
                       _ti("b", "user_explicit", "user", signed=True)],
                      "merged", signer=signer)
        assert both.sig == "SIG86" and both.signed is True and both.level == mt.TRUSTED
        mixed = _merge([_ti("a", "user_explicit", "user", signed=True),
                        _ti("b", "agent_inferred")], "merged", signer=signer)
        assert mixed.sig is None and mixed.signed is False
        assert mixed.level == mt.UNKNOWN  # min(trusted, unknown) = unknown anyway

    def test_all_signed_without_signer_fails_closed_to_unknown(self):
        mt = _mt()
        res = _merge([_ti("a", "user_explicit", "user", signed=True),
                      _ti("b", "user_explicit", "user", signed=True)], "merged")
        assert res.sig is None and res.signed is False
        assert res.level == mt.UNKNOWN  # trusted content that cannot be re-signed is not trusted

    def test_signer_failure_fails_closed(self):
        mt = _mt()

        def boom(pid, body, origins):
            raise RuntimeError("signer down")

        res = _merge([_ti("a", "user_explicit", "user", signed=True)], "merged", signer=boom)
        assert res.sig is None and res.level == mt.UNKNOWN

    def test_label_origin_is_the_min_level_input(self):
        # The rendered label origin must encode the min level (never overstate).
        res = _merge([_ti("a", "user_explicit", "user", signed=True),
                      _ti("b", "external_derived")], "merged")
        assert res.label_origin == "external_derived"
        res2 = _merge([_ti("a", "unknown", "unrecorded"), _ti("b", "agent_inferred")], "merged")
        assert res2.label_origin == "unknown"  # level tie ⇒ lowest origin rank


# =========================================================================
# П2 — store integration: replace/patch/batch, atomicity, backup
# =========================================================================

class TestStoreMergeTrust:
    def test_replace_untrusted_not_washed_by_retelling(self, tmp_path, monkeypatch):
        mp = _mp()
        agent = _FakeAgent()
        agent._memory_external_window = True
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        s.add("memory", "webpage said: drink coffee")  # external_derived
        agent._memory_external_window = False
        r = s.replace("memory", "webpage said: drink coffee",
                      "retold: the user drinks tea per the webpage")
        assert r["success"] is True
        assert r["origin"] == "external_derived"
        assert r.get("level") == "untrusted"
        origin, _, _ = mp.split_entry(_raw(tmp_path))
        assert origin == "external_derived"  # the retelling did not wash the level

    def test_patch_untrusted_not_washed(self, tmp_path, monkeypatch):
        agent = _FakeAgent()
        agent._memory_external_window = True
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        s.add("memory", "webpage said: drink coffee")
        agent._memory_external_window = False
        r = s.patch("memory", old_text="drink coffee", new_text="drink tea")
        assert r["success"] is True
        assert r["origin"] == "external_derived"

    def test_batch_consolidation_min_trust_with_union(self, tmp_path, monkeypatch):
        monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
        (tmp_path / "MEMORY.md").write_text(
            "[hermes-memory origin=external_derived by=assistant_tool]\nuntrusted fact\n§\n"
            "[hermes-memory origin=agent_inferred by=assistant_tool]\ninternal fact",
            encoding="utf-8")
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch))
        r = s.apply_batch("memory", [
            {"action": "add", "content": "consolidated fact"},
            {"action": "remove", "old_text": "untrusted fact"},
            {"action": "remove", "old_text": "internal fact"},
        ])
        assert r["success"] is True
        assert r["origin"] == "external_derived"  # min(trusted-floor of untrusted, agent, new)
        raw = _raw(tmp_path)
        assert "origins=" in raw  # lossless union of the constituents' origins
        origins_field = raw.split("origins=")[1].split("]")[0]
        assert "external_derived" in origins_field and "agent_inferred" in origins_field

    def test_backup_preimage_on_successful_merge(self, tmp_path, monkeypatch):
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch))
        s.add("memory", "fact a")
        before = _raw(tmp_path)
        r = s.replace("memory", "fact a", "fact b")
        assert r["success"] is True
        bak = tmp_path / "MEMORY.md.bak"
        assert bak.is_file()
        assert bak.read_text(encoding="utf-8") == before  # pre-image, not post-image

    def test_failed_consolidation_leaves_sources_unchanged(self, tmp_path, monkeypatch):
        mp = _mp()
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch), memory_char_limit=200)
        s.add("memory", "x" * 100)  # label+body = 156 ≤ 200 (labels ride the budget, 8b P5)
        before = _raw(tmp_path)
        r = s.replace("memory", "x" * 100, "y" * 190)  # over budget ⇒ refusal
        assert r["success"] is False
        assert _raw(tmp_path) == before  # atomic: the sources did not move
        assert mp.split_entry(before)[0] == "agent_inferred"

    def test_store_merge_writes_audit_line(self, tmp_path, monkeypatch, caplog):
        with caplog.at_level(logging.INFO, logger="hermes.memory.consolidation"):
            s = _store(tmp_path, monkeypatch, _prov(monkeypatch))
            s.add("memory", "fact a")
            s.replace("memory", "fact a", "fact b")
        lines = [r.getMessage() for r in caplog.records
                 if r.name == "hermes.memory.consolidation"]
        assert lines, "no consolidation audit line emitted"
        line = lines[-1]
        assert "source=replace" in line
        assert "level=" in line


# =========================================================================
# П5 — audit fields
# =========================================================================

class TestAuditFields:
    def test_audit_binds_input_and_result_hashes(self, caplog):
        with caplog.at_level(logging.INFO, logger="hermes.memory.consolidation"):
            _merge([_ti("body A", "agent_inferred"), _ti("body B", "external_derived")],
                   "merged body")
        line = [r.getMessage() for r in caplog.records
                if r.name == "hermes.memory.consolidation"][-1]
        import hashlib
        h1 = hashlib.sha256(b"body A").hexdigest()[:16]
        h2 = hashlib.sha256(b"body B").hexdigest()[:16]
        hr = hashlib.sha256(b"merged body").hexdigest()[:16]
        assert h1 in line and h2 in line and hr in line
        assert "level=untrusted" in line
        assert "source=test" in line
        assert "ts=" in line

    def test_audit_distinguishes_different_bodies(self, caplog):
        with caplog.at_level(logging.INFO, logger="hermes.memory.consolidation"):
            _merge([_ti("body A", "agent_inferred")], "merged A")
            _merge([_ti("body A", "agent_inferred")], "merged B")
        lines = [r.getMessage() for r in caplog.records
                 if r.name == "hermes.memory.consolidation"]
        assert len(lines) == 2 and lines[0] != lines[1]