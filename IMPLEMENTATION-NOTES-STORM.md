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

## Follow-up: num_tools mutation

Review follow-up on the append-only/cache-prefix invariant
(`tests/agent/test_tool_result_append_only.py`, commit 74a3123ef4): can the
per-turn budget rewrite rows the provider already saw? Mutation test + a
read-only interleave audit. Verdict: **unreachable in production — no defense
shipped; the mutation test stays as an xfail canary.**

### Task A — desync reachability: NOT reachable

`_finalize_tool_batch` slices `messages[-num_tools:]`
(`agent/tool_executor.py:1245-1256`). A violation needs `rows < num_tools` at
finalize time (the slice reaching into a previous round's already-sent rows).
All four call-sites guarantee rows == num_tools:

1. **Concurrent** — `agent/tool_executor.py:1654` `len(parsed_calls)`. One row
   per parsed call (`_append_batch_results`, `:1575-1609`); flush failure →
   `_commit_tool_result` returns None (`:1194-1195`) → batch returns early
   (`:1651-1652`) BEFORE finalize; the entry-interrupt path (`:1620-1629`)
   appends one row/tc (`:338-341`) and returns without finalizing.
2. **Sequential wrapper** — `agent/tool_executor.py:1902`
   `len(assistant_message.tool_calls)`. `terminal_approval_runs` is an exact
   groupby partition (`agent/terminal_approval_batch.py:279-289`); every early
   return is guarded by `_incremental_persistence_failed` (set only on flush
   failure, `agent/tool_executor.py:204-216`); KeyboardInterrupt re-raises
   (`:1828`) past finalize.
3. **Sequential inner** — `agent/tool_executor.py:1960` `len(tool_calls)`.
   Finalize sits after the loop; every early return (`:1913-1914, 1925, 1932,
   1947, 1956`) exits before it; a completed loop appends exactly one row per
   iteration (parse-error `:1931`, publish `:1945`, skip-remaining `:1950`).
4. **Segmented** — `agent/tool_executor.py:1987`
   `total_tools = len(assistant_message.tool_calls)`.
   `_plan_tool_batch_segments` is an exact partition
   (`agent/tool_dispatch_helpers.py:212-258`); segments run with
   `finalize=False`; flag checks at `:1977-1978, 1982-1983`.

Root invariant: `_flush_session_db_after_tool_progress` returns False ONLY when
`_incremental_persistence_failed = True` (`agent/tool_executor.py:193-216`);
`_commit_tool_result` returns None ONLY on flush failure. No path produces
`rows < num_tools`; item (3) of the task (defense behind a default-off flag)
therefore does not apply — no defense by design (no defensive clutter).

### Task A — mutation test

`tests/agent/test_tool_result_append_only.py::test_desynced_num_tools_reaches_into_the_previous_batch`,
marked `xfail(strict=True)`. Round 1 commits one 95K INLINE row (under the 100K
per-result cap → stays a budget candidate); round 2 commits two 95K rows, then
finalizes with an inflated count so the slice reaches the previous round's sent
row. Red-by-construction proven without the marker: failure localizes to
`message index 2` (the previous round's row), culprit
`enforce_turn_budget -> maybe_persist_tool_result (tools/tool_result_storage.py:488)`,
byte offset 152. xfail form justified: the violation is artificial (audit above);
`strict=True` flips to XPASS failure the moment a defense makes the desynced
count harmless, forcing a conscious conversion of the test.

Construction detail worth keeping: the task's `committed + 1` desync catches
this batch's ASSISTANT row (it sits between batches), not the previous tool row.
With the production-shaped `content=None` assistant row, `enforce_turn_budget`
raises `TypeError` (`tools/tool_result_storage.py:497`: `PERSISTED_OUTPUT_TAG
not in None`) — a loud failure, an accidental second defense. The silent
violation needs `committed + 2` with a string-content assistant row (the test's
shape). Any real desync either crashes loudly or rewrites sent rows; the audit
shows neither can occur.

### Task B — interleave audit (read-only; no edits)

Question: can a provider request happen between row insertion and batch
finalization (or otherwise rewrite sent rows mid-batch)?

1. **Streaming mid-open-batch — SAFE.** The provider request is issued only in
   `_run_api_retry_loop` (`agent/conversation_loop.py:1634-1663`,
   `perform_api_call` `:1647`), which runs BEFORE `run_tool_round`
   (`:1844-1846`) in the same iteration; the next request can only be built at
   the following loop iteration (`:1808-1810`) after the `continue` verdict
   (`:1851-1852`). `_execute_tool_calls` is synchronous
   (`run_agent.py:1324-1349`); commit → finalize is one stack
   (`agent/tool_executor.py:1651→1654`). The `stream_delta_callback(None)` at
   `agent/turn_tool_round.py:175-177` is display-only (TTS must NOT receive
   None). The opt-in prepared-compaction aux pass (`agent/turn_tool_round.py:181-182`)
   runs on `copy.deepcopy(turns)` (`agent/prepared_compaction.py:435-436`) —
   reads a copy, never rewrites live rows.
2. **/steer mid-batch — SAFE.** A steer only buffers text under a lock
   (`agent/interrupt_control.py:316-318`); it never issues a request. Drain
   points are append-only: finalize → `apply_pending_steer_to_tool_results`
   (`agent/tool_executor.py:1256` → `agent/agent_runtime_helpers.py:3674-3709`,
   appends a fresh `role:"user"` row `:3708`, requeues otherwise `:3706`);
   pre-API drain → `prepare_iteration` (`agent/turn_iteration_prep.py:188-190`)
   → `_inject_steer_after_newest_tool_result` (`:293-304`, inserts a new user
   row after the newest tool row). The budget-notice injectors append to the
   newest tool row ONLY while it lacks `_DB_PERSISTED_MARKER`
   (`agent/conversation_loop.py:155-161`;
   `agent/turn_iteration_prep.py:86-89`) — committed rows are stamped at flush
   (`agent/transcript_repair.py:415`), so sent rows are never touched.
3. **TTSR-abort retry replay — SAFE.** Redirects drain at the iteration
   boundary (`begin_iteration`, `agent/turn_iteration_prep.py:379-386`) and
   `_apply_active_turn_redirect` (`agent/conversation_loop.py:342-420`) only
   APPENDS an assistant placeholder + user correction carrying `api_content`;
   it never mutates existing rows, and the TTSR interrupt mode only adds
   checkpoint text (`:383-384`). The retried request replays previously-sent
   rows byte-identically. `_neutralise_replay_echo_ghosts`
   (`agent/turn_iteration_prep.py:119-141`) rebuilds via copies and touches
   only hidden placeholder rows, never tool rows. The TTSR gate is default-off
   (`agent/conversation_loop.py:35-51, 1898-1903`).

No unprotected case found → no new претензия, no fix.

### Verification

- `scripts/run_tests.sh tests/agent/test_tool_result_append_only.py` —
  1 passed (invariant) + 1 xfail(strict) (canary).
- Subsystems: `test_tool_batch_segmentation.py`,
  `test_tool_call_incremental_persistence.py`, `test_concurrent_interrupt.py` —
  56 passed, 0 failed, 1 skipped.