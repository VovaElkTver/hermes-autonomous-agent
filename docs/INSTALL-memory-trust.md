# Memory trust anchor — installation (task 8c step 2b)

`user_explicit` memory labels are Ed25519-signed by a **root-only** key pair. The
unprivileged agent process can read the store but can never produce a label it
would verify; promotion runs through a sudo-gated root signer with per-entry
human confirmation. Everything below is one-time root setup; the agent process
itself never holds the private key.

## Layout (root-owned, fail-closed)

| Path | Owner/mode | Purpose |
|---|---|---|
| `/etc/hermes/memory-trust/` | root:root, `0700` | key material directory |
| `/etc/hermes/memory-trust/priv.pem` | root:root, `0600` | Ed25519 private key (signer only) |
| `/etc/hermes/memory-trust/revoked` | root:root, `0600` | revoked body hashes (one sha256-hex per line) |
| `/etc/hermes/memory-trust.pub` | root:root, `0644` | verifying public key — read at EVERY check |
| `/usr/lib/hermes/venv/` | root:root | fixed venv with `cryptography` (signer interpreter) |
| `/usr/lib/hermes/memory-sign-tool.py` | root:root, `0644` | the signer tool (this repo, `scripts/`) |

**Backup policy: `priv.pem` is EXCLUDED from backups.** Rotate by generating a new
key pair and replacing both files; rotation invalidates every existing signature —
all signed entries fall back to `unknown` until re-promoted.

## One-time setup

```sh
# 1. key material (root)
sudo mkdir -p /etc/hermes/memory-trust
sudo chmod 0700 /etc/hermes/memory-trust
sudo openssl genpkey -algorithm ed25519 -out /etc/hermes/memory-trust/priv.pem
sudo chmod 0600 /etc/hermes/memory-trust/priv.pem
sudo openssl pkey -in /etc/hermes/memory-trust/priv.pem -pubout \
  -out /etc/hermes/memory-trust.pub
sudo chmod 0644 /etc/hermes/memory-trust.pub
sudo touch /etc/hermes/memory-trust/revoked && sudo chmod 0600 /etc/hermes/memory-trust/revoked

# 2. fixed venv + signer tool (root)
sudo python3 -m venv /usr/lib/hermes/venv
sudo /usr/lib/hermes/venv/bin/pip install 'cryptography>=42,<51'
sudo install -m 0644 -o root -g root \
  /path/to/hermes-agent/scripts/memory-sign-tool.py /usr/lib/hermes/memory-sign-tool.py

# 3. sudoers (root): the CLI may invoke ONLY this interpreter+tool, no shell,
#    no NOPASSWD — every promotion still asks for the user's sudo password.
echo 'ps ALL=(root) /usr/lib/hermes/venv/bin/python -I /usr/lib/hermes/memory-sign-tool.py' \
  | sudo tee /etc/sudoers.d/hermes-memory-signer
sudo chmod 0440 /etc/sudoers.d/hermes-memory-signer
# optional, recommended: force a password prompt every time (no timestamp reuse)
echo 'Defaults!/usr/lib/hermes/venv/bin/python -I /usr/lib/hermes/memory-sign-tool.py timestamp_timeout=0' \
  | sudo tee -a /etc/sudoers.d/hermes-memory-signer
```

Verify the refusal path (must fail without sudo): `sudo -n true` → password
required; `hermes memory trust promote ...` without the signer installed refuses
with a `signer unavailable` message and leaves the store byte-identical.

## Enabling verification

Verification (signed vs forged labels at read time) is ON unconditionally — it is
the parse contract, not a feature flag. Promotion to `user_explicit` additionally
requires `memory_provenance.enabled: true` in `~/.hermes/config.yaml`; the default
remains OFF. A flag change is surfaced through a canary log line
(`agent.memory_provenance`, WARNING) on the next store load.

## Promotion flow (per entry — there is no `--all`)

```sh
hermes memory trust list                      # entries awaiting review
hermes memory trust promote --match "term"    # each match: one confirmation
hermes memory trust revoke  --match "term"    # signed entries only; root-owned list
```

The CLI invokes `sudo /usr/lib/hermes/venv/bin/python -I
/usr/lib/hermes/memory-sign-tool.py ...` (fixed argv; env/config never redirect
it). The tool reads the store with `O_NOFOLLOW` + owner/type/mode checks, shows
each candidate with control/invisible characters escaped, asks for the word
`promote` per entry, and prints machine lines; the unprivileged CLI then relabels
only the entries the root signer signed, keyed by entry index + body hash, with a
file-hash TOCTOU guard (all-or-nothing). Nothing is written to the store by root.

Revocation: the tool appends the body hash to `/etc/hermes/memory-trust/revoked`;
verification drops the entry to `unknown`. This is the answer to re-injection: a
deleted signed entry pasted back in verifies only if its hash is on the list —
and then it reads as unknown.

## Residual risks (accepted)

- `agent_inferred`/`external_derived` labels are forgeable by any writer — they
  carry no claim of user authorship and are not trusted as such.
- The protection is against forging `user_explicit` **via store files**; it is not
  a defense against an agent that edits harness code itself (a monkeypatched
  module constant would bypass verification — test seams are monkeypatch-only and
  every verification path re-reads the root-owned key file).
- Root compromise is out of the threat model.
- The flag canary is best-effort (a writer that disables logging entirely is not
  caught).