"""Task 8e: trust-audit red tests — fail-closed anchors, key hygiene, batch/dry-run, audit.

Eight consultant findings (flag ``memory_provenance.enabled``; OFF ⇒ inert):

1. v2 payload bounds — persona_id is length-prefixed; origin is the CONSTANT tail
   ``\\x00user_explicit`` (only signed origin exists), so no ambiguity is possible.
   Pinned by distinctness over adversarial personas/bodies + constant-tail check.
2. System anchor present but broken/untrusted (wrong owner, group/other-writable,
   unreadable, corrupt key) ⇒ FAIL-CLOSED: verification reads ``unknown`` and
   selection NEVER falls back to agency/home. A planted cooperative home keypair
   must not take over while a broken system anchor claims the path.
3. Key hygiene: comparisons via ``hmac.compare_digest``; home ``trust/`` key only
   at mode 0600 and the trust dir not group/other-writable, else the key is
   ignored with a WARNING log line.
4. ``promote --batch`` (all unlabeled entries, per-entry confirmation) and
   ``--dry-run`` (preview only): dry-run never touches the store; real promotion
   changes only the marked entries.
5. Home-promote audit log (``$HERMES_HOME/trust/audit.log``: ts, persona, origin,
   entry hash, anchor level, call source). Non-interactive mode refused unless
   the explicit ``--allow-home-noninteractive`` flag (default OFF) — and only for
   the home anchor; the system channel stays interactive regardless.
6. Protected-subpath membership checked AFTER ``os.path.realpath``: symlinks onto
   ``memories/``, ``..`` components and relative paths are denied; case-variants
   and homoglyph directories are distinct paths on Linux (pinned as documented
   boundary, not denied).
7. Revocation honored at verification (pair + bare hash); pubkey rotation
   invalidates every signature made with the old key (documented).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import agent.file_safety as fs
import agent.memory_anchor as ma
import agent.memory_provenance as mp

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _keypair(tag: str) -> tuple[bytes, bytes, Ed25519PrivateKey]:
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv_pem, pub_pem, priv


def _load_signer_tool():
    path = _REPO_ROOT / "scripts" / "memory-sign-tool.py"
    spec = importlib.util.spec_from_file_location("memsign8e", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_home(tmp_path: Path, entries: list[str]) -> Path:
    """HERMES_HOME with the flag ON and ``entries`` (unlabeled) in MEMORY.md."""
    home = tmp_path / "hh"
    (home / "memories").mkdir(parents=True)
    (home / "config.yaml").write_text(
        "memory_provenance:\n  enabled: true\n", encoding="utf-8")
    os.chmod(home / "memories", 0o755)
    (home / "memories" / "MEMORY.md").write_text(
        "\n§\n".join(entries) + "\n", encoding="utf-8")
    os.chmod(home / "memories" / "MEMORY.md", 0o644)
    return home


def _raw(home: Path) -> str:
    return (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")


def _planted_home_key(home: Path, tag: str) -> None:
    """A cooperative home keypair at 0600 (the attacker-side key of finding 2)."""
    priv_pem, pub_pem, _ = _keypair(tag)
    trust = home / "trust"
    trust.mkdir(exist_ok=True)
    (trust / "pubkey").write_bytes(pub_pem)
    (trust / "priv.pem").write_bytes(priv_pem)
    os.chmod(trust / "pubkey", 0o600)
    os.chmod(trust / "priv.pem", 0o600)
    os.chmod(trust, 0o700)

def _signed_with(priv_pem: bytes, body: str, persona: str = "default") -> str:
    """Sign through the REAL signer tool byte layout (lockstep with mp.signed_payload)."""
    tool = _load_signer_tool()
    priv_obj = serialization.load_pem_private_key(priv_pem, password=None)
    sig = tool.sig_b64(tool.sign_body(priv_obj, body, persona))
    return f"{mp.signed_label(sig)}\n{body}"


# =========================================================================
# 1 — v2 payload bounds: no ambiguity without an origin prefix
# =========================================================================

class TestFormatBounds:
    def test_distinct_personas_and_bodies_yield_distinct_payloads(self):
        seen = set()
        for persona in ["default", "a\x00b", "12:34", "αβγ", "", "a:b", "a" * 300]:
            for body in ["x", "x ", "", "§"]:
                seen.add(mp.signed_payload(persona, body))
        assert len(seen) == 28

    def test_origin_is_constant_tail_persona_is_length_prefixed(self):
        p = mp.signed_payload("default", "x")
        assert p.startswith(mp._SCHEME_V2 + b"7:default\x00")
        assert p.endswith(b"\x00user_explicit")


# =========================================================================
# 2 — system anchor present but untrusted ⇒ fail-closed, no fallback
# =========================================================================

class TestFailClosedAnchorSelection:
    def test_absent_system_key_still_falls_home(self, tmp_path, monkeypatch):
        # 8d contract preserved: ENOENT ⇒ fall-through allowed.
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(tmp_path / "nope.pub"))
        assert ma.select_provider().anchor_level() == "home"

    def test_wrong_owner_no_fallback(self, tmp_path, monkeypatch):
        # Natural: we are uid 1000, the file is ours ⇒ hygiene fails (uid != 0).
        pub = tmp_path / "sys.pub"
        pub.write_bytes(_keypair("sys")[1])
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        provider = ma.select_provider()
        assert provider.anchor_level() == "system"
        assert getattr(provider, "untrusted", False) is True
        with pytest.raises(ma.AnchorNotConfigured):
            provider.get_public_key()
        assert provider.signing_invocation("promote", "memory", "x") is None

    def test_group_writable_no_fallback(self, tmp_path, monkeypatch):
        pub = tmp_path / "sys.pub"
        pub.write_bytes(_keypair("sys")[1])
        os.chmod(pub, 0o666)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        provider = ma.select_provider()
        assert getattr(provider, "untrusted", False) is True

    def test_corrupt_key_fails_closed_at_parse(self, tmp_path, monkeypatch):
        # Hygiene passes (seam), key content is garbage ⇒ verify refuses, and
        # selection stays on the system anchor — the planted home key is ignored.
        pub = tmp_path / "sys.pub"
        pub.write_bytes(b"not an ed25519 key")
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        home = _seed_home(tmp_path, ["probe fact"])
        _planted_home_key(home, "attacker")
        assert ma.select_provider().anchor_level() == "system"
        entry = _signed_with(_keypair("attacker")[0], "probe fact")
        assert mp.split_entry(entry)[0] == "unknown"

    def test_unreadable_key_fails_closed(self, tmp_path, monkeypatch):
        pub = tmp_path / "sys.pub"
        pub.write_bytes(_keypair("sys")[1])
        os.chmod(pub, 0o000)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        assert ma.select_provider().anchor_level() == "system"
        home = _seed_home(tmp_path, ["probe fact"])
        _planted_home_key(home, "attacker")
        entry = _signed_with(_keypair("attacker")[0], "probe fact")
        assert mp.split_entry(entry)[0] == "unknown"

    def test_partial_anchor_dir_revoked_absent_still_system(self, tmp_path, monkeypatch):
        # pubkey present, revoked list absent ⇒ not revoked; verification works.
        priv_pem, pub_pem, _ = _keypair("sys")
        pub = tmp_path / "sys.pub"
        pub.write_bytes(pub_pem)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        monkeypatch.setattr(mp, "REVOKED_PATH", str(tmp_path / "no-revoked"))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        body = "probe fact"
        entry = _signed_with(priv_pem, body)
        assert mp.split_entry(entry)[0] == "user_explicit"

    @pytest.mark.parametrize("corrupt,bypass", [("content", True), ("chmod000", True),
                                                ("owner", False), ("groupw", False)])
    def test_corrupted_system_anchor_makes_user_explicit_unreachable(
            self, tmp_path, monkeypatch, corrupt, bypass):
        # task 10b П4: every pubkey-corruption variant keeps the provider on the
        # system slot (fail-closed): no agency/home fall-through, and a signed
        # entry never reads as user_explicit.
        pub = tmp_path / "sys.pub"
        pub.write_bytes(b"not an ed25519 key" if corrupt == "content" else _keypair("sys")[1])
        if corrupt == "chmod000":
            os.chmod(pub, 0o000)
        elif corrupt == "groupw":
            os.chmod(pub, 0o666)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        if bypass:
            # isolate the variant: hygiene passes, the corruption bites later
            monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        home = _seed_home(tmp_path, ["probe fact"])
        _planted_home_key(home, "attacker")
        (home / "trust" / "agency.marker").write_text("x", encoding="utf-8")
        provider = ma.select_provider()
        assert provider.anchor_level() == "system"
        if not bypass:
            assert getattr(provider, "untrusted", False) is True
            assert provider.signing_invocation("promote", "memory", "x") is None
        entry = _signed_with(_keypair("attacker")[0], "probe fact")
        assert mp.split_entry(entry)[0] == "unknown"


# =========================================================================
# 3 — home key perms: 0600 + dir hygiene, WARNING on ignore; compare_digest
# =========================================================================

class TestHomeAnchorKeyPerms:
    def _home_provider(self, tmp_path, monkeypatch, home: Path):
        monkeypatch.setenv("HERMES_HOME", str(home))
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(tmp_path / "absent.pub"))

    def test_key_0644_ignored_with_warning(self, tmp_path, monkeypatch, caplog):
        home = _seed_home(tmp_path, ["probe fact"])
        priv_pem, pub_pem, _ = _keypair("home")
        (home / "trust").mkdir()
        (home / "trust" / "pubkey").write_bytes(pub_pem)
        os.chmod(home / "trust" / "pubkey", 0o644)
        os.chmod(home / "trust", 0o700)
        self._home_provider(tmp_path, monkeypatch, home)
        entry = _signed_with(priv_pem, "probe fact")
        with caplog.at_level(logging.WARNING, logger="agent.memory_anchor"):
            assert mp.split_entry(entry)[0] == "unknown"
        assert any("0644" in r.getMessage() or "mode" in r.getMessage()
                   for r in caplog.records), [r.getMessage() for r in caplog.records]

    def test_group_writable_trust_dir_ignored_with_warning(self, tmp_path, monkeypatch, caplog):
        home = _seed_home(tmp_path, ["probe fact"])
        priv_pem, pub_pem, _ = _keypair("home")
        (home / "trust").mkdir()
        (home / "trust" / "pubkey").write_bytes(pub_pem)
        os.chmod(home / "trust" / "pubkey", 0o600)
        os.chmod(home / "trust", 0o777)
        self._home_provider(tmp_path, monkeypatch, home)
        entry = _signed_with(priv_pem, "probe fact")
        with caplog.at_level(logging.WARNING, logger="agent.memory_anchor"):
            assert mp.split_entry(entry)[0] == "unknown"
        assert any("trust" in r.getMessage() and "mode" in r.getMessage()
                   for r in caplog.records), [r.getMessage() for r in caplog.records]

    def test_key_0600_dir_0755_works(self, tmp_path, monkeypatch):
        home = _seed_home(tmp_path, ["probe fact"])
        priv_pem, pub_pem, _ = _keypair("home")
        (home / "trust").mkdir()
        (home / "trust" / "pubkey").write_bytes(pub_pem)
        os.chmod(home / "trust" / "pubkey", 0o600)
        os.chmod(home / "trust", 0o755)
        self._home_provider(tmp_path, monkeypatch, home)
        entry = _signed_with(priv_pem, "probe fact")
        assert mp.split_entry(entry)[0] == "user_explicit"

    def test_revoked_contains_uses_compare_digest(self, tmp_path, monkeypatch):
        import hmac as hmac_mod
        revoked = tmp_path / "revoked"
        revoked.write_text("default abc123\n", encoding="utf-8")
        calls = []
        real = hmac_mod.compare_digest

        def spy(a, b):
            calls.append((a, b))
            return real(a, b)

        monkeypatch.setattr(hmac_mod, "compare_digest", spy)
        assert ma.revoked_contains(str(revoked), "default", "abc123") is True
        assert calls, "revoked_contains must compare via hmac.compare_digest"


# =========================================================================
# 4 — batch / dry-run
# =========================================================================

class TestBatchDryRunSignerTool:
    def _run_promote(self, monkeypatch, capsys, home: Path, **kw):
        tool = _load_signer_tool()
        monkeypatch.setattr(os, "isatty", lambda fd: True)
        argv = types.SimpleNamespace(
            anchor="home", home=str(home), target="memory",
            match=kw.pop("match", None),
            batch=kw.pop("batch", False), dry_run=kw.pop("dry_run", False),
            allow_noninteractive=kw.pop("allow_noninteractive", False))
        assert not kw
        tool._cmd_promote(argv)
        return capsys.readouterr().out

    def test_dry_run_prints_candidates_and_changes_nothing(self, tmp_path, monkeypatch, capsys):
        home = _seed_home(tmp_path, ["fact A", "fact B", "fact C"])
        before = _raw(home)
        _planted_home_key(home, "h")
        out = self._run_promote(monkeypatch, capsys, home, batch=True, dry_run=True)
        assert out.count("DRYRUN ") == 3
        assert "SIGNED" not in out
        assert _raw(home) == before

    def test_batch_noninteractive_signs_all_without_confirm(self, tmp_path, monkeypatch, capsys):
        home = _seed_home(tmp_path, ["fact A", "fact B", "fact C"])
        before = _raw(home)
        _planted_home_key(home, "h")
        # --allow-noninteractive must skip confirmation entirely (no stdin read).
        monkeypatch.setattr("builtins.input",
                            lambda *a: pytest.fail("must not confirm in non-interactive mode"))
        out = self._run_promote(monkeypatch, capsys, home, batch=True,
                                allow_noninteractive=True)
        assert out.count("SIGNED ") == 3
        assert _raw(home) == before  # signer never writes the store


class TestBatchDryRunCli:
    def _fake_run(self, monkeypatch, stdout: str):
        from hermes_cli import main_agent_cmds as mac

        def fake_run(argv, **kwargs):
            return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)
        # No os.path.exists patch: the home-anchor tool check uses real Path.exists;
        # patching it globally would also make the agency.marker probe "exist".
        monkeypatch.setattr(mp, "PUBKEY_PATH", "/nonexistent/pubkey")
        return mac

    def test_dry_run_output_never_touches_store(self, tmp_path, monkeypatch):
        home = _seed_home(tmp_path, ["fact A", "fact B"])
        before = _raw(home)
        h0 = hashlib.sha256(b"fact A").hexdigest()
        h1 = hashlib.sha256(b"fact B").hexdigest()
        mac = self._fake_run(monkeypatch, f"DRYRUN 0 {h0}\nDRYRUN 1 {h1}\nFILESHA256 x\n")
        monkeypatch.setenv("HERMES_HOME", str(home))
        ok, msg = mac._trust_promote_via_signer("memory", None, batch=True, dry_run=True)
        assert ok is True, msg
        assert _raw(home) == before

    def test_only_marked_entries_change(self, tmp_path, monkeypatch):
        home = _seed_home(tmp_path, ["fact A", "fact B"])
        h0 = hashlib.sha256(b"fact A").hexdigest()
        store_sha = hashlib.sha256(_raw(home).encode("utf-8")).hexdigest()
        mac = self._fake_run(
            monkeypatch,
            f"SIGNED 0 {h0} {'A' * 86}\nFILESHA256 {store_sha}\n")
        monkeypatch.setenv("HERMES_HOME", str(home))
        ok, _msg = mac._trust_promote_via_signer("memory", "fact A")
        assert ok is True, _msg
        after = _raw(home)
        assert after.count("origin=user_explicit") == 1
        assert "fact B" in after


# =========================================================================
# 5 — audit log + --allow-home-noninteractive
# =========================================================================

def _cli(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, HERMES_HOME=str(home))
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.argv=['hermes', *sys.argv[1:]];"
         "from hermes_cli.main import main; main()", *args],
        input=b"", capture_output=True, env=env, cwd=str(_REPO_ROOT), timeout=120,
        check=False)


class TestAuditAndNonInteractive:
    def test_noninteractive_refused_without_flag(self, tmp_path):
        home = _seed_home(tmp_path, ["fact A"])
        _planted_home_key(home, "h")
        before = _raw(home)
        r = _cli(home, "memory", "trust", "promote", "--target", "memory", "--batch")
        assert r.returncode != 0, r.stdout + r.stderr
        assert _raw(home) == before
        assert not (home / "trust" / "audit.log").exists()

    def test_flag_enables_home_promote_and_writes_audit(self, tmp_path):
        home = _seed_home(tmp_path, ["fact A", "fact B"])
        _planted_home_key(home, "h")
        r = _cli(home, "memory", "trust", "promote", "--target", "memory",
                 "--batch", "--allow-home-noninteractive")
        assert r.returncode == 0, r.stdout + r.stderr
        after = _raw(home)
        assert after.count("origin=user_explicit") == 2
        audit = home / "trust" / "audit.log"
        assert audit.exists()
        lines = [json.loads(line) for line in
                 audit.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(lines) == 2
        for rec in lines:
            assert rec["origin"] == "user_explicit"
            assert rec["anchor"] == "home"
            assert rec["persona"]
            assert rec["sha256"]
            assert rec["ts"]
            assert rec["source"]

    def test_system_anchor_stays_interactive_with_flag(self, tmp_path, monkeypatch):
        # The flag is home-only: a (trusted) system anchor + non-tty ⇒ refusal.
        from hermes_cli import main_agent_cmds as mac
        pub = tmp_path / "sys.pub"
        pub.write_bytes(_keypair("sys")[1])
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        home = _seed_home(tmp_path, ["fact A"])
        monkeypatch.setenv("HERMES_HOME", str(home))
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: False))
        args = types.SimpleNamespace(
            trust_command="promote", target="memory", match="fact A",
            batch=False, dry_run=False, allow_home_noninteractive=True)
        with pytest.raises(SystemExit):
            mac._cmd_memory_trust(args)
        assert _raw(home) == "fact A\n"


# =========================================================================
# 6 — protected subpaths are realpath-checked
# =========================================================================

class TestProtectedPathRealpath:
    def _home(self, tmp_path, monkeypatch) -> Path:
        home = tmp_path / "hh"
        (home / "memories").mkdir(parents=True)
        (home / "memories" / "MEMORY.md").write_text("keep\n", encoding="utf-8")
        monkeypatch.setattr(fs, "_hermes_home_path", lambda: home)
        return home

    def test_symlink_onto_memories_denied(self, tmp_path, monkeypatch):
        home = self._home(tmp_path, monkeypatch)
        link = tmp_path / "link"
        os.symlink(home / "memories", link)
        assert fs.is_write_denied(str(link / "MEMORY.md")) is True

    def test_dotdot_component_denied(self, tmp_path, monkeypatch):
        home = self._home(tmp_path, monkeypatch)
        path = home / "memories" / ".." / "memories" / "MEMORY.md"
        assert fs.is_write_denied(str(path))

    def test_relative_path_denied(self, tmp_path, monkeypatch):
        home = self._home(tmp_path, monkeypatch)
        monkeypatch.chdir(home)
        assert fs.is_write_denied("memories/MEMORY.md")

    def test_write_file_via_symlink_denied(self, tmp_path, monkeypatch):
        from tools.environments.local import LocalEnvironment
        from tools.file_operations import ShellFileOperations
        home = self._home(tmp_path, monkeypatch)
        link = tmp_path / "link"
        os.symlink(home / "memories", link)
        ops = ShellFileOperations(LocalEnvironment(str(tmp_path)))
        result = ops.write_file(str(link / "MEMORY.md"), "clobber")
        assert result.error, "symlink onto memories/ must be denied"
        assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == "keep\n"

    def test_write_file_direct_denied(self, tmp_path, monkeypatch):
        from tools.environments.local import LocalEnvironment
        from tools.file_operations import ShellFileOperations
        home = self._home(tmp_path, monkeypatch)
        ops = ShellFileOperations(LocalEnvironment(str(tmp_path)))
        result = ops.write_file(str(home / "memories" / "MEMORY.md"), "clobber")
        assert result.error, "direct memories/ write must be denied"
        assert (home / "memories" / "MEMORY.md").read_text(encoding="utf-8") == "keep\n"

    def test_case_and_homoglyph_variants_are_distinct_paths(self, tmp_path, monkeypatch):
        # Linux FS semantics: MEMORIES/ and homoglyph dirs are NOT memories/ —
        # denying them would be a false positive. Documented boundary (docs/trust.md).
        home = self._home(tmp_path, monkeypatch)
        assert not fs.is_write_denied(str(home / "MEMORIES" / "MEMORY.md"))
        assert not fs.is_write_denied(str(home / "mémories" / "MEMORY.md"))


# =========================================================================
# 7 — revocation at verification; rotation invalidates old signatures
# =========================================================================

class TestRevocationRotation:
    def _system(self, tmp_path, monkeypatch, pub_pem: bytes):
        pub = tmp_path / "sys.pub"
        pub.write_bytes(pub_pem)
        monkeypatch.setattr(mp, "PUBKEY_PATH", str(pub))
        monkeypatch.setattr(mp, "_pubkey_file_ok", lambda st: True)
        return pub

    def test_revoked_pair_reads_unknown(self, tmp_path, monkeypatch):
        priv_pem, pub_pem, _ = _keypair("sys")
        self._system(tmp_path, monkeypatch, pub_pem)
        body = "probe fact"
        revoked = tmp_path / "revoked"
        revoked.write_text(f"default {hashlib.sha256(body.encode()).hexdigest()}\n",
                           encoding="utf-8")
        monkeypatch.setattr(mp, "REVOKED_PATH", str(revoked))
        assert mp.split_entry(_signed_with(priv_pem, body))[0] == "unknown"

    def test_bare_hash_revocation_is_machine_wide(self, tmp_path, monkeypatch):
        priv_pem, pub_pem, _ = _keypair("sys")
        self._system(tmp_path, monkeypatch, pub_pem)
        body = "probe fact"
        revoked = tmp_path / "revoked"
        revoked.write_text(f"{hashlib.sha256(body.encode()).hexdigest()}\n",
                           encoding="utf-8")
        monkeypatch.setattr(mp, "REVOKED_PATH", str(revoked))
        assert mp.split_entry(_signed_with(priv_pem, body))[0] == "unknown"

    def test_key_rotation_invalidates_old_signatures(self, tmp_path, monkeypatch):
        priv_a, pub_a, _ = _keypair("a")
        _, pub_b, _ = _keypair("b")
        pub = self._system(tmp_path, monkeypatch, pub_a)
        body = "probe fact"
        entry = _signed_with(priv_a, body)
        assert mp.split_entry(entry)[0] == "user_explicit"
        pub.write_bytes(pub_b)  # rotate: old key gone
        assert mp.split_entry(entry)[0] == "unknown"