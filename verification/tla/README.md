# TLA+ Verification Models

This directory contains formal verification models for the Hermes agent's core invariants, verified using the TLC model checker.

## Models

### TurnAdmission.tla

**Invariant:** At most one active turn per session (mutual exclusion).

**Abstracts:**
- `Session` — a discrete session identifier
- `TurnState` — `{ "idle", "active" }` (no waiting states in this abstraction)
- `Timer` — represents lease expiration (bounded clock)

**Actions:**
- `Acquire(session, owner)` — attempt to acquire a turn lease
- `Release(session)` — release a turn lease
- `Cancel(session)` — cancel a queued request (future: queue support)
- `TimerFire(session)` — simulate lease expiration

**Checked invariants:**
- `TypeOK` — state variables have correct types
- `NoConcurrentTurns` — no session has two active holders simultaneously
- `QueueRangeOK` — future: queue length bounds (not yet implemented)

### CompactionCutoff.tla

**Invariant:** Every kept tool_result has a paired tool_call in the kept suffix.

**Abstracts:**
- `Msg` — a message record with kind (`"call"` or `"result"`) and ids
- `transcript` — sequence of messages
- `cutoff` — the compaction boundary (messages[cutoff:] are kept)

**Actions:**
- `AdvanceCutoff(n)` — move the cutoff forward (simulate compaction)
- `AppendMsg(kind, ids)` — append a new message to the transcript

**Checked invariants:**
- `TypeOK` — state variables have correct types
- `KeptSuffixSafe` — no orphan tool results in the kept suffix

## Running the models

```bash
cd verification/tla
./run.sh
```

The script will:
1. Download TLC v1.7.4 (checksum-pinned) if not cached
2. Run all configurations for TurnAdmission
3. Report results (exit 0 = all invariants hold)

## Scope and limitations

**What is covered:**
- Core safety properties: mutual exclusion (turn lease), orphan-free suffixes (compaction)
- Bounded model checking: small state spaces exhaustively explored

**What is NOT covered:**
- Liveness properties (e.g., "a queued request eventually gets admitted") — requires temporal logic (TLA+)
- Unbounded state spaces — TLC checks bounded configurations only
- Production implementation details — models are abstractions; property tests bridge the gap

**Why abstractions?**
Formal verification is complementary to, not a replacement for, property-based testing on production code.
The TLA+ models prove design-level invariants; the Python property tests (in `tests/verification/`)
validate the actual implementation against those invariants.

## References

- Plan: `PLAN-jcode-changes-v1.md` §9 (formal verification)
- Donor pattern: `/home/qwen/projects/donor-audits/clones/jcode/verification/tla/`
- TLC documentation: https://lamport.azurewebsites.net/tla/tla.html

