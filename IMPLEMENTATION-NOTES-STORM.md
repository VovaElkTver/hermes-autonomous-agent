# Storm-proof service notices — implementation notes (19.12)

Root fix for the service-notice echo storm (645 msgs / 7 min, 4 bots): gateway
service notices (shutdown copy, HTTP-400 unknown-alias failure copy, retry
warnings, not-processed stubs) reached the room through the same path as
ordinary replies, and peer gateways re-ingested them as human turns — each echo
minted a session row, a lease and a forced reply.

Fix: every service send carries a structural machine-readable marker
(`[svc:<family>]` tail line, written at the delivery boundary), admission drops
any body ending with a canonical marker before session/lease mint, and the
regex dictionary (`service_echo_guard._NOTICE_FAMILIES`) stays as layer 2 for
unmarked legacy notices.

## Changes

### Marker machinery — `gateway/service_echo_guard.py`
- `:22` — `from gateway.service_form import service_form` (ServiceForm gives
  `m.notice` on Matrix for free; the text marker is transport-agnostic).
- `:116` — `_MARKER_LINE_RE = ^\[svc:([a-z][a-z-]*)\]$` — the canonical tail line.
- `:119-131` — `_bare_body` now also strips a **trailing** marker line (guarded by
  `"[svc:" in body` so the human path pays nothing). Trailing-only: a marker
  followed by human words is a quote-paste, not transport, and stays unmatched.
- `:142-146` — `SERVICE_NOTICE_FAMILIES`: `shutdown`, `diagnostic`, `turn-error`
  (delivery-funnel ids) ∪ every dictionary template id. Admission validates
  against it; unknown family → not canonical → falls through to layer 2.
- `:149-159` — `mark_service_notice(text, family) -> ServiceForm`: appends the
  canonical tail; idempotent (a body already ending with a canonical marker is
  only class-upgraded — corrective duplicate sends exist, e.g.
  `run_turn.py:delivered_final_matches`); empty body stays unmarked.
- `:163-179` — `service_notice_marker_family(text)`: strips quote decoration
  (`_QUOTE_BLOCK_RE`, `_REPLY_FALLBACK_LINE_RE`) first, then the family is the
  match iff the **last non-empty line** is a canonical marker. Words after the
  paste → `None` (turn).
- `:182-193` — `service_notice_admission_drop(body) -> (family, marked) | None`:
  marker layer first, dictionary as layer 2 — one call site keeps `admit_message`
  at a single drop branch (health CC ratchet).

### Marking points (delivery boundary only — transcripts keep clean text)
- `gateway/run_shutdown.py:926-928` — `_send_notice_logged` marks every
  shutdown/restart notice family `shutdown` before `adapter.send` (the single
  funnel; notices at `:944` and restart variants included).
- `gateway/run.py:742-745` — `_prepare_gateway_status_message` marks warning /
  diagnostic statuses family `diagnostic`, after the local-surface raw
  early-return and after the provider-error rewrite. Covers the incident forms
  (HTTP-400 unknown-alias copy, retry warnings). Non-warning statuses pass
  through untouched.
- `gateway/platforms/base.py:4269-4272` — `send_final_ledgered`: when the
  turn-final text is a dictionary-recognized form (`notice_template_id`), it is
  marked **before** `_record_delivery_obligation`, so ledger and redelivery
  carry the marked text consistently. This is THE convergence point of every
  turn-final: `_process_message_background` → `_send_final_text` (base.py:4516),
  `session_ingress.deliver_response` → `_send_final_text` (session_ingress.py:543),
  queued lane (`run_notifications.py:401`) directly. Covers the not-processed
  stub, every known failure copy and ephemeral acks riding the ledger.
- `gateway/platforms/base.py:4321-4324` — `_notify_turn_error` marks the
  last-resort failure notice family `turn-error`.

### Admission drop — `gateway/session_ingress.py:55-67`
`admit_message`: `service_notice_admission_drop(body)` (marker family first,
regex dictionary as layer 2) drops with log `admission: service-notice|echo …
dropped family=…` before `admit_native` (no session, no lease, no queue).
The FILE_LINES growth in the three facades (+4..+10 lines) carries
`# health: allow FILE_LINES` comments at line 1 — marking belongs at the
existing delivery funnels; the machinery lives in the sibling guard.

## Flow

```
notice source                mark (delivery boundary)         deliver                 ingest (peer/self)
──────────────────────────────────────────────────────────────────────────────────────────────────────
shutdown/restart copies  →  run_shutdown._send_notice_logged  →  adapter.send      →  admit_message
status warnings/diag.    →  run._prepare_gateway_status_msg   →  send_or_update    →    ├─ marker family found → DROP (log, no session)
turn-final known forms   →  base.send_final_ledgered          →  _send_with_retry  →    └─ else regex dictionary → DROP (legacy)
last-resort turn error   →  base._notify_turn_error           →  adapter.send      →       └─ else → admit_native → TURN
```

Human contract (v4 docstring, unchanged): quoting a marked line WITH own words
is a turn — Matrix in-reply embeds no text; quote-fallback `> ` lines die with
the decoration; words after the paste keep the turn. Episode dedup
(`notice_episode_gate`) runs on the raw text at `deliver_response` before
marking, and now also recognizes marked legacy forms (trailing-marker strip).

## Tests
- New: `tests/gateway/test_service_notice_marker.py` — mark append/idempotence/
  empty; marker-family detection (words-after → turn, unknown family → None,
  quote-fallback + in-reply quote → turn); marked legacy form recognized by the
  dictionary; admission: marked unknown-form dropped pre-`admit_native`,
  unmarked legacy still dropped, quoted marked notice with human words is a turn.
- Updated to the new contract (warn statuses leave marked):
  `tests/gateway/test_run_status_filter.py` (4 assertions),
  `tests/gateway/test_telegram_noise_filter.py:187`,
  `tests/gateway/test_handoff_thread_session_key.py:234`,
  `tests/agent/test_turn_context_overflow_warning.py:265`.
- Pre-existing failures (baseline-verified via `git stash`, unrelated):
  `test_handoff_thread_session_key.py::test_matrix_handoff_key_matches_the_thread_reply_key[dm|room]`
  (`:$seed` suffix mismatch), `test_api_delegation_delivery_contract.py::
  test_detached_dispatch_requires_a_declared_consumer`
  (`APIServerAdapter._bind_api_server_session` undefined anywhere in the tree).

## What stays uncovered (residual)
- **Chunked sends**: a transport that splits a long body (Matrix truncate) may
  put the marker line in a later chunk — earlier chunks ride layer 2 only.
- **Non-Matrix transports**: no notice class there; the text marker is the only
  structural signal (admission drop still works — that is the point).
- **Interrupt notices** (`RESTART/SHUTDOWN/AUTOMATION_INTERRUPTED_NOTICE`):
  not room broadcasts — they ride the `complete['warning']` event stream
  (Ink line, Desktop toast, CLI stderr) + transcript boundary rows; nothing to
  mark (verified: `tests/gateway/test_restart_interrupt_notice.py` asserts
  event frames + transcript, never `adapter.send`).
- **Acks via bare `adapter.send`** outside the ledger: they are already
  `ServiceForm` (`m.notice` on Matrix) and dictionary-covered; a non-Matrix
  peer re-ingesting one unmarked relies on layer 2.
- **Human pasting notice+marker with a leading comment and no trailing words**:
  last-line rule drops it by design (indistinguishable from transport without
  decoration). Quoted forms (in-reply / `> `) are always turns.