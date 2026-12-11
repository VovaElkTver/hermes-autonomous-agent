# Memory Consolidation Cycle (B2)

**Intent:** 4.1 from fork-unimplemented-intents registry  
**Status:** Implemented (OFF by default)  
**Location:** `agent/memory_consolidation.py`

## Overview

Memory consolidation performs two maintenance phases on the SQLite memory store:

1. **Deduplication** — finds facts with near-identical embeddings (cosine similarity > threshold), keeps the newest
2. **Decay** — soft-expires facts older than a configurable age threshold

All operations are **soft** (marking via `invalid_at`, not deletion).

## Configuration

```yaml
memory:
  consolidation:
    enabled: false
    interval_days: 7
    dedup_threshold: 0.95
    decay_days: 60
    max_facts_per_pass: 1000
```

## Usage

```bash
hermes memory consolidate
hermes memory consolidate --dedup-threshold 0.98 --decay-days 30
```

## Scheduling

Besides the CLI, consolidation runs on the `hermes_events` ticker (cron is banned —
Вл 29.10): `hermes_events/handlers.py::memory_consolidation` registers as a periodic
event at gateway boot (`gateway/run_bootstrap.py` → `register_code_owned_handlers`),
gated by the same `memory.consolidation.enabled` flag and an interval gate over
`~/.hermes/events/memory_consolidation.state` (timestamp of the last successful run;
period = `interval_days * 86400`). With the flag off (default) the handler returns
without touching the state file or the DB, so disabled behavior is identical to
before the wiring. A failed pass leaves the state untouched and retries on the next
re-arm (at-least-once).

## Testing

```bash
scripts/run_tests.sh tests/agent/test_memory_consolidation.py -xvs
```

## References

- Implementation: `agent/memory_consolidation.py`
- Config: `hermes_cli/config_defaults.py` (memory.consolidation)
- Tests: `tests/agent/test_memory_consolidation.py`

