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
