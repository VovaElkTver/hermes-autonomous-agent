# Memory trust anchors — threat model, backup, rollback (task 8e)

`user_explicit` memory labels are Ed25519 signatures. This document is the
operator-facing security summary: what each trust anchor protects against, what
it does not, how to back up and restore the key material, and how to roll back
a promotion batch. Setup steps live in `INSTALL-memory-trust.md`; the code
contract lives in `agent/memory_provenance.py` / `agent/memory_anchor.py`.

## Anchor levels and their threat models

Anchor selection is **fixed in code** (`select_provider`): system > agency
marker > home. Selection can never be lowered from inside `$HERMES_HOME` while
a valid system anchor is present.

### 1. System (root-backed) — the only non-cooperative anchor

Key material: `/etc/hermes/memory-trust/{priv.pem,revoked}` (root:root 0600,
dir 0700) + `/etc/hermes/memory-trust.pub` (root:root 0644, re-read at every
check). Signing runs under a fixed-argv sudo rule; the unprivileged agent
process never holds the private key.

**Protects against:** any process running as the invoking user — including a
runaway agent with shell access — forging or relabeling `user_explicit`
entries. The store file, the key material, and the revocation list are all
root-owned; the agent cannot write any of them.

**Does not protect against:** root compromise (out of scope), and code
monkeypatching of the verification module itself (the seam is the harness
code; a writer that edits harness code owns the machine anyway).

**Fail-closed slot (8e):** if `/etc/hermes/memory-trust.pub` exists but is
wrong-owned, group/other-writable, or unparseable, the anchor is marked
`untrusted` and **every verification path refuses** — there is deliberately no
fallback to a weaker anchor. A planted home key must never inherit a claimed
system slot. Restore the file (correct owner/mode/content) or remove it as
admin; until then promotions and verification fail closed.

### 2. Agency marker — stub, fails closed

`$HERMES_HOME/trust/agency.marker` selects the agency provider. Nothing on a
deployment creates the marker today; every agency method raises
`AgencyNotConfigured`. If it exists, it is authoritative: no home fallback.

### 3. Home (cooperative) — mistake protection only

Key material: `$HERMES_HOME/trust/{pubkey,priv.pem,revoked}`. The private key
must be mode `0600`, owned by the invoking user; the `trust/` directory must
not be group/other-writable. **Any violation → the key is ignored with a
WARNING and verification fails closed for that entry** — a looser-permissioned
key is treated as untrusted, not used.

**Protects against:** mistakes (accidental relabeling, stale-file reuse, the
file-tool surface — `trust/` is write-protected for file tools).

**Does not protect against:** any process running with the user's uid. Such a
process can plant its own keypair and sign its own labels; the anchor cannot
distinguish it. Every home-mode promotion logs a WARNING, prints
`(anchor=home — cooperative mode, NOT root-backed)`, and appends a line to
`$HERMES_HOME/trust/audit.log` (JSON: `ts`, `persona`, `origin`, `anchor`,
`target`, `entry_index`, `sha256`, `source`). The audit log is written
**before** the store write: an unwritable audit log refuses the promotion.
Audit coverage is the CLI channel only — an agent that relabels the store
directly bypasses both signing and audit (that is the cooperative limit above).

### Signature shape and revocation

Signatures are v2: the signed tuple binds body hash + **persona id** + label
text; a signature is never transferable across personas. Verification drops an
entry to `unknown` when its persona+hash pair (or a bare machine-wide hash)
appears in the anchor's revoked list. Revocation only ever expands.

**Rotation invalidates old signatures.** Replacing the key pair makes every
existing signature verify against the new key and fail → all previously signed
entries fall back to `unknown` until re-promoted. This is by design: rotation
is a clean break, not a migration.

## Backup procedure

The trust system's security rests on key material that is **not** in any
backup by default:

- **System anchor:** back up `/etc/hermes/memory-trust/priv.pem` and
  `revoked` to offline storage (encrypted, root-only). `priv.pem` is excluded
  from routine backups on purpose — a backup copy in a user-readable location
  would hand forging capability to anything that reads backups. The public key
  and the store are reproducible; the private key is the one irreplaceable
  secret.
- **Home anchor:** same rule for `trust/priv.pem`. A home-mode deployment
  accepts the cooperative threat model; still keep the private key out of
  shared backups.
- **Revocation lists:** back them up WITH the private keys. Losing a revoked
  list means re-injected entries verify again (they read `unknown` only while
  the list exists).

Restore order after data loss: restore `priv.pem` (and `revoked`) first, then
the public key, then re-run `hermes memory trust list` to confirm the anchor
line and that previously signed entries verify.

## Rollback procedure

A promotion batch is N independent per-entry writes; there is no batch-wide
undo flag, and adding one would add a store-mutating path that bypasses
signing. Rollback is therefore:

1. **Revoke** the affected entries: `hermes memory trust revoke --match "<term>"`
   (signed entries only; the entry reads `unknown` thereafter). Revocation is
   monotonic and does not need the private key.
2. **Restore the store file** from backup if the batch itself must be undone
   byte-for-byte (the store is a plain file; `MEMORY.md.bak*` snapshots exist
   from the memory-save path).
3. **Roll back the code/flag:** `memory_provenance.enabled` is default OFF —
   flipping it off (or reverting the feature commit) stops verification from
   acting on labels; labels already in the store keep their bytes but are no
   longer produced. Reverting a feature commit is byte-identical because the
   feature is flag-gated end to end.

## Residual boundaries (documented, accepted)

- Case-folded/homoglyph-identical entry text is distinct on Linux filesystems;
  the protected-subpath checks operate on `os.path.realpath` results, so
  symlinks, `..`, and case variants are resolved before the membership test.
- TOCTOU attempts on the store are recorded as refusal reasons, never
  silently retried.
- On hosts with `umask 0002`, a store written by the agent is group-writable;
  the signer refuses group/other-writable stores for signing (by design — see
  `INSTALL-memory-trust.md`). This is a signing-channel restriction, not a
  verification restriction.