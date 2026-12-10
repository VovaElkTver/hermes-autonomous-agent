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

## Testing

```bash
scripts/run_tests.sh tests/agent/test_memory_consolidation.py -xvs
```

## References

- Implementation: `agent/memory_consolidation.py`
- Config: `hermes_cli/config_defaults.py` (memory.consolidation)
- Tests: `tests/agent/test_memory_consolidation.py`

