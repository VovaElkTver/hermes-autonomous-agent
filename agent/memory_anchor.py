"""Task 8d phase 2: the trust-anchor provider seam (design З8d §2–§3).

One ``user_explicit`` signature is only as good as the key that verifies it.
This module moves the key location behind an interface and fixes the SELECTION
ORDER IN CODE — not config, not env:

1. :class:`SystemAnchor` — the machine-wide root anchor (task 8c 2b): pubkey at
   ``/etc/hermes/memory-trust.pub`` (root-owned, not group/other-writable),
   root signer via sudo. The incumbent behavior, WRAPPED not rewritten.
2. :class:`AgencyAnchor` — the agency layer; a stub today. Selected only when
   the marker ``$HERMES_HOME/trust/agency.marker`` exists — nothing on a
   deployment creates it, and every method fails closed anyway (double
   protection).
3. :class:`HomeAnchor` — cooperative fallback under ``$HERMES_HOME/trust/``
   (``pubkey``, ``revoked``, ``priv.pem``).

WHY HOME MODE IS COOPERATIVE (read before enabling it): any process running
with the user's uid can write ``trust/`` — including one that forged its own
keypair. Home mode therefore protects against MISTAKES and against the
file-tool surface only (``trust/`` is in ``_HERMES_PROTECTED_SUBPATHS``),
NOT against an agent with shell access. It is never presented as equivalent
to the root-backed anchor.

Downgrade defense: while the system anchor slot is CLAIMED (its pubkey file
exists), a home trust/ tree is ignored ENTIRELY — selection cannot be lowered
from inside ``$HERMES_HOME``. A claimed-but-UNTRUSTED slot (wrong owner,
group/other-writable, unreadable) fails CLOSED (``UntrustedAnchor``): it never
falls back to agency/home. Removing the system anchor entirely is an admin
decision, after which home may become the provider (a changed installation,
not an attack).

Late-imports ``agent.memory_provenance`` and reads its module constants at
call time: the test seam (monkeypatched ``PUBKEY_PATH``/``REVOKED_PATH``/
``_pubkey_file_ok``) stays the single wiring point.
"""
from __future__ import annotations
import hmac
import logging
import os
import stat
import sys
from pathlib import Path
from typing import Any, Optional

from agent.agency_client import AgencyNotConfigured

logger = logging.getLogger(__name__)



class AnchorNotConfigured(Exception):
    """The selected anchor cannot supply a key (missing/untrusted file,
    unparsable PEM): verification fails closed to ``unknown``."""


def _mp() -> Any:
    import agent.memory_provenance as mp
    return mp


def _trust_dir() -> Path:
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home()) / "trust"


def revoked_contains(path: Any, persona_id: str, body_hash: str) -> bool:
    """Revocation list semantics (design §5): a ``<persona_id> <body_hash>``
    pair revokes exactly that persona's entry; a bare-hash line keeps the v1
    machine-wide effect — revocation only ever expands. Missing list ⇒ not
    revoked; exists-but-unreadable ⇒ fail-closed."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return True  # exists but unreadable ⇒ fail-closed
    pid_b = persona_id.encode("utf-8")
    hash_b = body_hash.encode("utf-8")
    for line in data.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and hmac.compare_digest(parts[0].encode("utf-8"), pid_b) \
                and hmac.compare_digest(parts[1].encode("utf-8"), hash_b):
            return True
        if len(parts) == 1 and hmac.compare_digest(parts[0].encode("utf-8"), hash_b):
            return True
    return False


class AnchorProvider:
    """The trust-anchor interface (design §2)."""

    #: True on the fail-closed untrusted-system-slot provider (8e finding 2).
    untrusted = False

    def anchor_level(self) -> str:
        """``"system"`` | ``"agency"`` | ``"home"``."""
        raise NotImplementedError

    def get_public_key(self) -> bytes:
        """The PEM bytes of the verifying key; :class:`AnchorNotConfigured`
        when the anchor cannot supply one (fail-closed)."""
        raise NotImplementedError

    def is_revoked(self, persona_id: str, body_hash: str) -> bool:
        raise NotImplementedError

    def signing_invocation(self, action: str, target: str, match: Optional[str], *,
                           batch: bool = False, dry_run: bool = False,
                           allow_noninteractive: bool = False) -> Optional[list[str]]:
        """The argv that runs the signer for ``action``; ``None`` = channel
        unavailable (refusal, never a fallback)."""
        raise NotImplementedError


class SystemAnchor(AnchorProvider):
    """The incumbent root-backed anchor (8c 2b), wrapped — not rewritten.
    Paths stay under /etc; the sudo channel and its fixed argv are the CLI's
    ``_run_signer`` constants; the pubkey/revoked constants stay in
    ``agent.memory_provenance`` (read at call time — the test seam)."""

    def anchor_level(self) -> str:
        return "system"

    def get_public_key(self) -> bytes:
        mp = _mp()
        try:
            st = os.stat(mp.PUBKEY_PATH)
            if not mp._pubkey_file_ok(st):
                raise AnchorNotConfigured(f"{mp.PUBKEY_PATH} is not a trusted root-owned key file")
            return Path(mp.PUBKEY_PATH).read_bytes()
        except OSError as exc:
            raise AnchorNotConfigured(f"system pubkey unavailable: {exc}") from exc

    def is_revoked(self, persona_id: str, body_hash: str) -> bool:
        return revoked_contains(_mp().REVOKED_PATH, persona_id, body_hash)

    def signing_invocation(self, action: str, target: str, match: Optional[str], *,
                           batch: bool = False, dry_run: bool = False,
                           allow_noninteractive: bool = False) -> Optional[list[str]]:
        # The sudo channel: fixed absolute paths, env/config never redirect it.
        from hermes_cli import main_agent_cmds as mac
        from hermes_constants import get_hermes_home
        if not (os.path.exists(mac._SIGNER_VENV_PY) and os.path.exists(mac._SIGNER_TOOL)):
            return None
        argv = ["sudo", mac._SIGNER_VENV_PY, "-I", mac._SIGNER_TOOL, action,
                "--target", target]
        if match is not None:
            argv += ["--match", match]
        argv += ["--home", str(get_hermes_home())]
        return _extend_signer_flags(argv, batch, dry_run, allow_noninteractive)


class HomeAnchor(AnchorProvider):
    """COOPERATIVE anchor under ``$HERMES_HOME/trust/`` — see the module
    docstring: protects from mistakes and the file-tool surface, NOT from
    shell access. Every promote logs a WARNING and prints the mode, so the
    human always sees what the anchor is worth."""

    def anchor_level(self) -> str:
        return "home"

    def get_public_key(self) -> bytes:
        # 8e finding 3: the cooperative key counts ONLY at mode 0600 and the
        # trust/ dir not group/other-writable; anything else is ignored WITH a
        # WARNING (silent acceptance of a loose key is how trust rots).
        path = _trust_dir() / "pubkey"
        tdir = _trust_dir()
        try:
            st = os.stat(path)
            if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o777) != 0o600:
                logger.warning("home trust key %s ignored: mode %04o (requires 0600)",
                               path, st.st_mode & 0o777)
                raise AnchorNotConfigured(f"{path} is not a 0600 key file")
            dst = os.stat(tdir)
            if not stat.S_ISDIR(dst.st_mode) or (dst.st_mode & 0o022):
                logger.warning("home trust/ directory %s ignored: mode %04o "
                               "(group/other-writable)", tdir, dst.st_mode & 0o777)
                raise AnchorNotConfigured(f"{tdir} is group/other-writable")
            return path.read_bytes()
        except OSError as exc:
            raise AnchorNotConfigured(f"home pubkey unavailable: {exc}") from exc

    def is_revoked(self, persona_id: str, body_hash: str) -> bool:
        return revoked_contains(_trust_dir() / "revoked", persona_id, body_hash)

    def signing_invocation(self, action: str, target: str, match: Optional[str], *,
                           batch: bool = False, dry_run: bool = False,
                           allow_noninteractive: bool = False) -> Optional[list[str]]:
        # No sudo: the signer runs as this user with trust/priv.pem (cooperative
        # by definition — see the module docstring). The tty confirmation stays:
        # honestly forgeable (A1 recon), it is a friction gate, not a boundary.
        tool = _home_signer_tool()
        if tool is None:
            return None
        from hermes_constants import get_hermes_home
        argv = [sys.executable, "-I", str(tool), action, "--anchor", "home",
                "--target", target]
        if match is not None:
            argv += ["--match", match]
        argv += ["--home", str(get_hermes_home())]
        return _extend_signer_flags(argv, batch, dry_run, allow_noninteractive)


def _extend_signer_flags(argv: list[str], batch: bool, dry_run: bool,
                         allow_noninteractive: bool) -> list[str]:
    if batch:
        argv.append("--batch")
    if dry_run:
        argv.append("--dry-run")
    if allow_noninteractive:
        argv.append("--allow-noninteractive")
    return argv


def _home_signer_tool() -> Optional[Path]:
    """The signer tool this checkout/deployment runs: repo scripts/ in a
    checkout, the installed /usr/lib/hermes copy otherwise."""
    repo_tool = Path(__file__).resolve().parents[1] / "scripts" / "memory-sign-tool.py"
    if repo_tool.exists():
        return repo_tool
    installed = Path("/usr/lib/hermes/memory-sign-tool.py")
    return installed if installed.exists() else None


class AgencyAnchor(AnchorProvider):
    """The agency layer — a stub (design §6). Every method fails closed with
    :class:`~agent.agency_client.AgencyNotConfigured`; selection never reaches
    it today because nothing creates the marker."""

    def anchor_level(self) -> str:
        return "agency"

    def get_public_key(self) -> bytes:
        raise AgencyNotConfigured("agency anchor not configured")

    def is_revoked(self, persona_id: str, body_hash: str) -> bool:
        raise AgencyNotConfigured("agency anchor not configured")

    def signing_invocation(self, action: str, target: str, match: Optional[str], *,
                           batch: bool = False, dry_run: bool = False,
                           allow_noninteractive: bool = False) -> Optional[list[str]]:
        raise AgencyNotConfigured("agency anchor not configured")


class UntrustedAnchor(AnchorProvider):
    """The system anchor slot is CLAIMED (pubkey path exists) but fails trust
    hygiene (wrong owner, group/other-writable, unreadable, dangling).
    FAIL-CLOSED (8e finding 2): no key, no signing channel, verification
    refuses — and selection NEVER falls back to agency/home while the slot is
    claimed, so a planted cooperative home keypair cannot take over a broken
    /etc slot. Repair is an admin action: restore or remove the slot."""

    untrusted = True

    def anchor_level(self) -> str:
        return "system"

    def get_public_key(self) -> bytes:
        raise AnchorNotConfigured(
            "system anchor present but untrusted (wrong owner/mode/unreadable) — fail-closed")

    def is_revoked(self, persona_id: str, body_hash: str) -> bool:
        raise AnchorNotConfigured("system anchor untrusted — fail-closed")

    def signing_invocation(self, action: str, target: str, match: Optional[str], *,
                           batch: bool = False, dry_run: bool = False,
                           allow_noninteractive: bool = False) -> Optional[list[str]]:
        return None  # refusal channel: _run_signer names the repair


def _system_anchor_state(mp: Any) -> tuple[bool, bool]:
    """(present, trusted) for the system anchor slot (8e finding 2).
    Absent (``lexists`` False) ⇒ fall-through allowed — a changed installation,
    not an attack. Present but stat-unreadable or hygiene-failed ⇒ untrusted
    ⇒ FAIL-CLOSED: selection must never reach agency/home."""
    if not os.path.lexists(mp.PUBKEY_PATH):
        return False, False
    try:
        st = os.stat(mp.PUBKEY_PATH)
    except OSError:
        return True, False
    return True, bool(mp._pubkey_file_ok(st))


def select_provider() -> AnchorProvider:
    """Fixed in code (design §3): system > agency marker > home. While the
    system anchor slot is CLAIMED, nothing in ``$HERMES_HOME`` — planted keys,
    planted marker — can lower the provider (downgrade defense); an untrusted
    slot fails closed via :class:`UntrustedAnchor` instead of falling through
    (8e finding 2)."""
    mp = _mp()
    present, trusted = _system_anchor_state(mp)
    if present:
        return SystemAnchor() if trusted else UntrustedAnchor()
    if (_trust_dir() / "agency.marker").exists():
        return AgencyAnchor()
    return HomeAnchor()
