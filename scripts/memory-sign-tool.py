#!/usr/bin/env python
"""Root memory-trust signer (task 8c step 2b, П2).

Runs ONLY under sudo as root, from the fixed venv (``hermes memory trust
promote|revoke`` builds the argv; env/config never redirect it). The tool NEVER
writes the memory store: it reads the store file with O_NOFOLLOW plus owner/type/
mode checks, shows each candidate entry to the human with every control and
invisible character escaped (П3), asks for ONE confirmation per entry (П4), and
prints machine lines on stdout for the unprivileged CLI to apply:

    SIGNED <idx> <body_sha256_hex> <sig_b64url_86>   (promote, per confirmed entry)
    REVOKED <body_sha256_hex>                        (revoke, per confirmed entry)
    FILESHA256 <sha256_hex>                          (promote, last — TOCTOU guard)

Signature scheme (identical in agent/memory_provenance.py):
    msg = b"hermes-memory-prov-v1\\x00" + sha256(body).hexdigest() + b"\\x00user_explicit"
    sig = Ed25519 over msg, base64url without padding (86 chars).
The private key lives at the root-only path below and is EXCLUDED from backups;
rotation invalidates every existing signature (see docs/INSTALL-memory-trust.md).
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
SCHEME = b"hermes-memory-prov-v1\x00"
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


def sign_body(priv, body: str) -> bytes:
    return priv.sign(SCHEME + hashlib.sha256(body.encode("utf-8")).hexdigest().encode()
                     + b"\x00user_explicit")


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


def _read_store(home: str, target: str) -> tuple[str, str]:
    """П2: root READS only — O_NOFOLLOW, regular file, owned by the invoking user,
    not group/other-writable, strict utf-8. Never writes. Returns (raw_text, file_sha)."""
    sudo_uid = os.environ.get("SUDO_UID")
    if sudo_uid is None:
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
        if st.st_uid != int(sudo_uid):
            _die(f"{path} is not owned by the invoking user ({st.st_uid} != {sudo_uid})", 2)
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


def _load_privkey():
    try:
        st = os.stat(PRIVKEY_PATH)
    except OSError as exc:
        _die(f"private key unavailable: {exc} — see docs/INSTALL-memory-trust.md", 2)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or (st.st_mode & 0o077):
        _die(f"{PRIVKEY_PATH} must be a root-owned regular file, mode 0600/0700", 2)
    from cryptography.hazmat.primitives import serialization
    try:
        return serialization.load_pem_private_key(Path(PRIVKEY_PATH).read_bytes(), password=None)
    except Exception as exc:  # health: allow BLE001 -- key boundary: any parse failure is a refusal (exit 2), never a silent pass
        _die(f"cannot parse {PRIVKEY_PATH}: {exc}", 2)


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
    if not (os.isatty(0) and os.isatty(2)):
        _die("an interactive terminal (stdin+stderr) is required — per-entry confirmation", 2)
    raw, filesha = _read_store(args.home, args.target)
    entries = [e.strip() for e in raw.split(ENTRY_DELIMITER) if e.strip()]
    cands = _candidates(entries, args.match, signed_only=False)
    if not cands:
        print(f"FILESHA256 {filesha}")
        return
    priv = _load_privkey()
    signed_any = False
    for idx, entry in cands:
        if _confirm("promote", idx, entry):
            body = _entry_body(entry)
            print(f"SIGNED {idx} {body_hash(body)} {sig_b64(sign_body(priv, body))}")
            signed_any = True
    if signed_any:
        print(f"FILESHA256 {filesha}")


def _cmd_revoke(args) -> None:
    if not (os.isatty(0) and os.isatty(2)):
        _die("an interactive terminal (stdin+stderr) is required — per-entry confirmation", 2)
    raw, _filesha = _read_store(args.home, args.target)
    entries = [e.strip() for e in raw.split(ENTRY_DELIMITER) if e.strip()]
    cands = _candidates(entries, args.match, signed_only=True)
    if not cands:
        return
    revoked_any = False
    for idx, entry in cands:
        if _confirm("revoke", idx, entry):
            h = body_hash(_entry_body(entry))
            try:
                with open(REVOKED_PATH, "a", encoding="utf-8") as fh:
                    fh.write(h + "\n")
            except OSError as exc:
                _die(f"cannot write {REVOKED_PATH}: {exc}", 2)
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
        p.add_argument("--match", required=True)
        p.add_argument("--home", required=True)
    args = parser.parse_args(argv)
    if args.action == "promote":
        _cmd_promote(args)
    else:
        _cmd_revoke(args)


if __name__ == "__main__":
    main()