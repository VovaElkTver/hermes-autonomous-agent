#!/usr/bin/env python
"""Root memory-trust signer (task 8c step 2b, П2).

Runs under sudo as root for the SYSTEM anchor; for ``--anchor home`` it runs as
the invoking user with the cooperative key ``$HOME/trust/priv.pem`` (no sudo —
see docs/INSTALL-memory-trust.md; the tty confirmation stays, honestly
forgeable). ``hermes memory trust promote|revoke`` builds the argv via
``agent.memory_anchor.select_provider().signing_invocation``; env/config never
redirect it. The tool NEVER
writes the memory store: it reads the store file with O_NOFOLLOW plus owner/type/
mode checks, shows each candidate entry to the human with every control and
invisible character escaped (П3), asks for ONE confirmation per entry (П4), and
prints machine lines on stdout for the unprivileged CLI to apply:

    SIGNED <idx> <body_sha256_hex> <sig_b64url_86>   (promote, per confirmed entry)
    REVOKED <body_sha256_hex>                        (revoke, per confirmed entry)
    FILESHA256 <sha256_hex>                          (promote, last — TOCTOU guard)

Signature scheme v2 (identical in agent/memory_provenance.py):
    msg = b"hermes-memory-prov-v2\\x00" + b"%d:" % len(pid) + pid + b"\\x00"
          + sha256(body).hexdigest() + b"\\x00user_explicit"
    sig = Ed25519 over msg, base64url without padding (86 chars).
persona_id is the signing persona's id (profile name of --home, else
"default"). There is no v1: an unrecognized format reads as unknown at
verification. The private key lives at the root-only path below (system) or
trust/priv.pem (home) and is EXCLUDED from backups; rotation invalidates every
existing signature (see docs/INSTALL-memory-trust.md).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import NoReturn

PRIVKEY_PATH = "/etc/hermes/memory-trust/priv.pem"
REVOKED_PATH = "/etc/hermes/memory-trust/revoked"
SCHEME_V2 = b"hermes-memory-prov-v2\x00"
ENTRY_DELIMITER = "\n§\n"
_MAX_FILE_BYTES = 10 * 1024 * 1024

_SIGNED_LABEL_RE = re.compile(r"^\[hermes-memory origin=user_explicit by=user sig=([A-Za-z0-9_-]{86})\]$")
_PLAIN_LABEL_RE = re.compile(
    r"^\[hermes-memory origin=(?:agent_inferred|external_derived|unknown)"
    r" by=(?:assistant_tool|background_review|curator|side_question|user|unrecorded)\]$")

# П3: every control and invisible character is escaped in the confirmation display,
# so a stored entry can never smuggle terminal control into the human's prompt.
_ESCAPE_EXTRA = frozenset(
    {0x00AD}
    | set(range(0x200B, 0x2010)) | {0x2028, 0x2029} | set(range(0x202A, 0x202F))
    | set(range(0x2060, 0x2065)) | set(range(0x2066, 0x206A))
    | {0xFEFF} | set(range(0xFFF9, 0xFFFC)))


def escape_text(text: str) -> str:
    """Readable-but-safe rendering: escapes newline/tab/CR, C0, DEL/C1 and the
    invisible set (soft hyphen, ZWsp/runners, bidi controls, line/paragraph
    separators, BOM, annotation marks). Everything else — Cyrillic, emoji — passes."""
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif cp < 0x20 or 0x7F <= cp <= 0x9F or cp in _ESCAPE_EXTRA:
            out.append(f"\\x{cp:02x}" if cp < 0x100 else f"\\u{cp:04x}")
        else:
            out.append(ch)
    return "".join(out)


def signed_bytes(persona_id: str, body: str) -> bytes:
    """Byte-identical construction to agent.memory_provenance.signed_payload —
    the standalone signer cannot import the library (isolated root venv)."""
    pid = persona_id.encode("utf-8")
    return (SCHEME_V2 + str(len(pid)).encode("ascii") + b":" + pid + b"\x00"
            + hashlib.sha256(body.encode("utf-8")).hexdigest().encode("ascii")
            + b"\x00user_explicit")


def persona_for_home(home: str) -> str:
    """Mirror of hermes_constants.profile_name_for_home for the standalone
    signer: ``<...>/profiles/<name>`` → name; anything else (incl. the default
    root) → "default". Must stay in sync with the verifier's persona id."""
    p = Path(home)
    if p.parent.name == "profiles" and not p.name.startswith("."):
        return p.name
    return "default"


def sign_body(priv, body: str, persona_id: str = "default") -> bytes:
    return priv.sign(signed_bytes(persona_id, body))


def sig_b64(sig: bytes) -> str:
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


def body_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _die(msg: str, code: int = 1) -> NoReturn:
    print(f"signer: {msg}", file=sys.stderr)
    sys.exit(code)


def _entry_body(entry: str) -> str:
    """Body space: text after the label first line; whole entry when unlabeled."""
    first, sep, rest = entry.partition("\n")
    if sep and (_SIGNED_LABEL_RE.match(first) or _PLAIN_LABEL_RE.match(first)):
        return rest
    return entry


def _is_signed_entry(entry: str) -> bool:
    first, sep, _ = entry.partition("\n")
    return bool(sep) and bool(_SIGNED_LABEL_RE.match(first))


def _is_labeled(entry: str) -> bool:
    """True when the entry already carries a label line (signed OR plain):
    labeled means reviewed, and reviewed entries are never re-promoted."""
    first, sep, _ = entry.partition("\n")
    return bool(sep) and bool(_SIGNED_LABEL_RE.match(first) or _PLAIN_LABEL_RE.match(first))


def _batch_candidates(entries: list[str]) -> list[tuple[int, str]]:
    """--batch (8e finding 4): every entry that carries NO label line yet."""
    return [(idx, e) for idx, e in enumerate(entries) if not _is_labeled(e)]


def _read_store(home: str, target: str, anchor: str) -> tuple[str, str]:
    """П2: root READS only — O_NOFOLLOW, regular file, owned by the invoking user,
    not group/other-writable, strict utf-8. Never writes. Returns (raw_text, file_sha)."""
    if anchor == "system" and os.environ.get("SUDO_UID") is None:
        _die("not running under sudo (SUDO_UID unset) — refusing", 2)
    path = Path(home) / "memories" / ("USER.md" if target == "user" else "MEMORY.md")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        _die(f"cannot open {path} safely: {exc}", 2)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            _die(f"{path} is not a regular file", 2)
        expected_uid = int(os.environ["SUDO_UID"]) if anchor == "system" else os.getuid()
        if st.st_uid != expected_uid:
            _die(f"{path} is not owned by the invoking user ({st.st_uid} != {expected_uid})", 2)
        if st.st_mode & 0o022:
            _die(f"{path} is group/other-writable — untrusted for signing", 2)
        if st.st_size > _MAX_FILE_BYTES:
            _die(f"{path} exceeds the {_MAX_FILE_BYTES // (1024 * 1024)} MiB cap", 2)
        raw = os.read(fd, _MAX_FILE_BYTES + 1)
    finally:
        os.close(fd)
    try:
        text = raw.decode("utf-8")  # strict: undecodable bytes mean an untrusted file
    except UnicodeDecodeError:
        _die(f"{path} is not valid utf-8 — refusing to sign", 2)
    return text, hashlib.sha256(raw).hexdigest()


def _load_privkey(anchor: str, home: str):
    """System: the root-owned 0600/0700 key under /etc (unchanged from 8c).
    Home: the cooperative key under ``$HOME/trust/priv.pem`` — regular file,
    owned by the invoking user, not group/other-writable. No root requirement:
    cooperative mode is cooperative by definition (docs/INSTALL-memory-trust.md)."""
    if anchor == "system":
        path = PRIVKEY_PATH

        def _ok(st) -> bool:
            return stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (st.st_mode & 0o077)

        bad = f"{path} must be a root-owned regular file, mode 0600/0700"
    else:
        path = str(Path(home) / "trust" / "priv.pem")

        def _ok(st) -> bool:
            return (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
                    and not (st.st_mode & 0o022))

        bad = f"{path} must be a regular user-owned file, not group/other-writable"
    try:
        st = os.stat(path)
    except OSError as exc:
        _die(f"private key unavailable: {exc} — see docs/INSTALL-memory-trust.md", 2)
    if not _ok(st):
        _die(bad, 2)
    from cryptography.hazmat.primitives import serialization
    try:
        return serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    except Exception as exc:  # health: allow BLE001 -- key boundary: any parse failure is a refusal (exit 2), never a silent pass
        _die(f"cannot parse {path}: {exc}", 2)


def _candidates(entries: list[str], match: str, signed_only: bool) -> list[tuple[int, str]]:
    rows = []
    for idx, entry in enumerate(entries):
        if signed_only and not _is_signed_entry(entry):
            continue
        body = _entry_body(entry)
        if match in body:
            rows.append((idx, entry))
    return rows


def _confirm(action_word: str, idx: int, entry: str) -> bool:
    """П3/П4: show the WHOLE record (escaped, with its hash prefix), one confirmation
    per entry; anything but the exact word skips."""
    h = body_hash(_entry_body(entry))
    print(f"── candidate (entry #{idx})  sha256:{h[:16]}…", file=sys.stderr)
    print(f"   {escape_text(entry)}", file=sys.stderr)
    try:
        answer = input(f"Type '{action_word}' to sign THIS entry (anything else skips): ").strip()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer == action_word


def _cmd_promote(args) -> None:
    batch = bool(getattr(args, "batch", False))
    dry_run = bool(getattr(args, "dry_run", False))
    noninteractive = bool(getattr(args, "allow_noninteractive", False))
    if noninteractive and args.anchor == "system":
        _die("--allow-noninteractive is home-anchor only; "
             "the system channel is interactive", 2)
    if not (noninteractive or (os.isatty(0) and os.isatty(2))):
        _die("an interactive terminal (stdin+stderr) is required — per-entry confirmation", 2)
    raw, filesha = _read_store(args.home, args.target, args.anchor)
    entries = [e.strip() for e in raw.split(ENTRY_DELIMITER) if e.strip()]
    cands = _batch_candidates(entries) if batch else _candidates(entries, args.match,
                                                                 signed_only=False)
    if dry_run:
        # Preview only (8e finding 4): no key load, no confirmation, no writes.
        for idx, entry in cands:
            print(f"DRYRUN {idx} {body_hash(_entry_body(entry))}")
        print(f"FILESHA256 {filesha}")
        return
    if not cands:
        print(f"FILESHA256 {filesha}")
        return
    priv = _load_privkey(args.anchor, args.home)
    persona = persona_for_home(args.home)
    signed_any = False
    for idx, entry in cands:
        if noninteractive or _confirm("promote", idx, entry):
            body = _entry_body(entry)
            print(f"SIGNED {idx} {body_hash(body)} {sig_b64(sign_body(priv, body, persona))}")
            signed_any = True
    if signed_any:
        print(f"FILESHA256 {filesha}")


def _cmd_revoke(args) -> None:
    if not (os.isatty(0) and os.isatty(2)):
        _die("an interactive terminal (stdin+stderr) is required — per-entry confirmation", 2)
    raw, _filesha = _read_store(args.home, args.target, args.anchor)
    entries = [e.strip() for e in raw.split(ENTRY_DELIMITER) if e.strip()]
    cands = _candidates(entries, args.match, signed_only=True)
    if not cands:
        return
    # v2 revoked line: "<persona_id> <body_hash>" — persona-scoped; the verifier
    # still honors bare-hash lines machine-wide (revocation only ever expands).
    revoked_path = (REVOKED_PATH if args.anchor == "system"
                    else str(Path(args.home) / "trust" / "revoked"))
    persona = persona_for_home(args.home)
    revoked_any = False
    for idx, entry in cands:
        if _confirm("revoke", idx, entry):
            h = body_hash(_entry_body(entry))
            try:
                with open(revoked_path, "a", encoding="utf-8") as fh:
                    fh.write(f"{persona} {h}\n")
            except OSError as exc:
                _die(f"cannot write {revoked_path}: {exc}", 2)
            print(f"REVOKED {h}")
            revoked_any = True
    if not revoked_any:
        print("signer: nothing revoked", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("promote", "revoke"):
        p = sub.add_parser(action)
        p.add_argument("--target", choices=["memory", "user"], default="memory")
        if action == "promote":
            p.add_argument("--match", default=None,
                           help="Body substring; required unless --batch")
            p.add_argument("--batch", action="store_true",
                           help="Promote every UNLABELED entry (ignores --match)")
            p.add_argument("--dry-run", action="store_true",
                           help="Print DRYRUN candidates + FILESHA256; touch nothing")
            p.add_argument("--allow-noninteractive", action="store_true",
                           help="HOME anchor only: sign without tty confirmation")
        else:
            p.add_argument("--match", required=True)
        p.add_argument("--home", required=True)
        p.add_argument("--anchor", choices=["system", "home"], default="system")
    args = parser.parse_args(argv)
    if args.action == "promote":
        if not args.match and not args.batch:
            parser.error("--match is required (or --batch for all unlabeled entries)")
        _cmd_promote(args)
    else:
        _cmd_revoke(args)


if __name__ == "__main__":
    main()