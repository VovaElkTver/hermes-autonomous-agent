# fa_agent_redact — Rust port of `agent.redact.redact_sensitive_text`

Origin: fast-anything port session 01.12 (verify corpus 784/784, 4.85x on the
recorded corpus). This directory is the SOURCE OF TRUTH for the crate
(`src/lib.rs` is the shipped orchestrator; `lib.rs.green*` are the TDD-rung
variants kept as evidence; `recordings.jsonl` is the verify corpus).

## Runtime wiring (beta, fail-open)
`agent/redact.py:_fa_beta_install()` at import: if
`$HERMES_HOME/fa-port/enabled` exists (HERMES_HOME else `~/.hermes`), the
module-level `redact_sensitive_text` is replaced by the Rust call; any failure
loads nothing and the Python implementation stays. Rollback = delete the flag
(or `git checkout agent/redact.py`) + restart the gateway.

## Deploy (linux)
```
cargo build --release                      # in this directory
cp target/release/libfa_agent_redact_redact_sensitive_text.so \
   "$HERMES_HOME/fa-port/fa_agent_redact_redact_sensitive_text.abi3.so"
touch "$HERMES_HOME/fa-port/enabled"
```

## Deploy (windows)
Cross-built here with cargo-xwin (MSVC SDK auto-fetched); the loader accepts
`...abi3.pyd` next to the same flag. Wheel install on the node:
```
<win-python> -m pip install fa_agent_redact-*.py3-none-win_amd64.whl   # optional, or drop the .pyd
mkdir %LOCALAPPDATA%\hermes\fa-port & copy ...abi3.pyd ... & type nul > enabled
```
Acceptance on the Win node = the verify corpus (recordings replay) green +
before/after redact timing on live traffic; owner of the measurement: qwen.

## Deploy (on-node build — node has Rust + PyO3)
No cross-build needed; the node produces the same artifact itself:
```
cargo build --release        # or: maturin build --release   (in this directory)
# cdylib lands as target/release/fa_agent_redact_redact_sensitive_text.dll (.so on Linux)
copy target\release\fa_agent_redact_redact_sensitive_text.dll ^
     %LOCALAPPDATA%\hermes\fa-port\fa_agent_redact_redact_sensitive_text.abi3.pyd
type nul > %LOCALAPPDATA%\hermes\fa-port\enabled
```
The crate is abi3-py310: one build serves every Python >= 3.10 on the same
OS/arch — no per-Python rebuilds. A `maturin develop`/wheel install instead
activates the SECOND switch, `HERMES_REDACT_BACKEND=rust` in .env (import by
module NAME). Prefer the flag+path loader above: it is immune to the wheel
being installed into the wrong venv.

## Pitfalls (measured on this fleet, 04.12)
- The artifact serves the tree the gateway EXECUTES. On dual-tree or pinned
  hosts `hermes update` can move a checkout the gateway does not run from, and
  the log still prints "✓ Up to date". Proof of an applied update is the triad:
  (1) ref of the EXECUTED checkout == target sha; (2) gateway MainPID/service
  start time is after the rollout; (3) `PATCHED agent.redact... -> rust port`
  in `$HERMES_HOME/logs/fa-port.log` carries the gateway's own pid.
- `maturin develop` installs into the ACTIVE venv; if the gateway runs from a
  different one, the name-import silently falls back to Python. Successful
  import is not the verdict — replay first (below).
- Windows "Rust is installed" without MSVC BuildTools: `link.exe` from
  Git-for-Windows shadows the real one and cdylib linking fails confusingly.
  Install BuildTools first (CI pattern: ilammy/msvc-dev-cmd).
- Acceptance before enabling flag/env: corpus replay must be 100% —
  `pytest tests/gateway/test_redact_backend_switch.py` on the node (replays
  `recordings.jsonl` through the wired path). The crate calls back into
  agent.redact objects, so parity is a property of THIS tree's python side,
  not of the crate alone.
- Precedence: the flag hook (path loader) rebinds the module function and wins
  over HERMES_REDACT_BACKEND; with no flag, the env switch (wheel install)
  decides. Both are fail-open: any import or call failure leaves pure Python.
