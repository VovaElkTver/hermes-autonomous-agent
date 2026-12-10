# A2c / W6 — agent_session verification checklist (post-restart)

**Date:** 10.12.2026 · **Status:** DOCUMENTED — NOT EXECUTED (restart is owner-gated per fleet return-to-base protocol; Вл's word required)

Precondition: A2a (session_manager API fix: `store()`/`search_similar()` + `AsyncEmbeddingProvider` wiring) and A2b (`invoke_hook("on_session_finalize")` dispatch in `gateway/run_shutdown_session_end.py`) committed on `main`. The live dev gateway predates these commits — nothing below can pass until the gateway is restarted from the updated tree.

## 1. Plugin registered

- [ ] Log line present after boot:
  ```
  grep "AgentSession plugin registered" ~/.hermes-dev/logs/agent.log | tail -1
  ```
  Expected: one line with a timestamp after the restart. If missing → check `agent_session.enabled: true` in `~/.hermes-dev/config.yaml` (it is set) and that the plugin loader reached `plugins/agent_session` (W1 manifest `kind: standalone`, `provides_hooks` present).
- [ ] No `AttributeError: ... 'store_episode'` / `'search_relevant'` in the log (the pre-fix A2a signature mismatch):
  ```
  grep -E "store_episode|search_relevant" ~/.hermes-dev/logs/agent.log | tail -5
  ```
  Expected: empty (or only pre-restart history lines).

## 2. LanceDB store present

- [ ] Directory exists with the episodes table:
  ```
  ls ~/.hermes-dev/agent_session_lancedb/
  ```
  Expected: `episodes.lance` present (already true pre-restart — 252 MB stale store from ≤07.12; the fix is that it now GROWS).
- [ ] Table opens without error in the log (no `RuntimeError: agent_session: lancedb/pyarrow/numpy not installed`):
  ```
  grep "LanceDB table 'episodes'" ~/.hermes-dev/logs/agent.log | tail -2
  ```
  Expected: `opened` (table already exists) — `created` only on a fresh home.

## 3. Embedding endpoint alive

- [ ] No dead-local-default warning storm in the log:
  ```
  grep "falling back to dead local default" ~/.hermes-dev/logs/agent.log | tail -3
  ```
  Expected: absent (config names `http://192.168.9.100:8003/v1/embeddings`). If present, the config override isn't reaching the plugin — F7 drift.
- [ ] Endpoint reachable from the gateway host (probe 10.12 was healthy on .99/.100):
  ```
  curl -s -m 5 http://192.168.9.100:8003/v1/embeddings -H 'Content-Type: application/json' \
    -d '{"model": "qwen3-vl-embedding-2b-fp8", "input": ["ping"]}' | head -c 120
  ```
  Expected: JSON with `"embedding"` array (dim 2048).

## 4. Episodes are being stored

- [ ] `Stored episode` debug lines appear as sessions receive messages (log level must allow DEBUG for `plugins.agent_session`; at INFO you instead see no errors — check row count growth):
  ```
  grep "Stored episode" ~/.hermes-dev/logs/agent.log | tail -5
  ```
  Ground truth — row count grows after a test message in any session:
  ```
  ~/.hermes-dev/installs/*/environments/*/venv/bin/python - <<'EOF'
  import lancedb
  db = lancedb.connect("/home/qwen/.hermes-dev/agent_session_lancedb")
  print("rows:", db.open_table("episodes").count_rows())
  EOF
  ```
  Expected: count strictly greater than the pre-restart baseline (stale store: no writes since 07.12 22:41).
- [ ] No `embedding unavailable` / `embedding failed` warnings accumulating:
  ```
  grep -E "embedding (unavailable|failed)" ~/.hermes-dev/logs/agent.log | tail -5
  ```
  Expected: empty. Repeated lines → endpoint down or dim mismatch (EMBED_DIM=2048).

## 5. on_session_finalize hook fires (W3)

- [ ] After a `/new` reset or shutdown, the agent_session cleanup path runs without warning:
  ```
  grep -E "Session finalize hooks .* failed|on_session_finalize" ~/.hermes-dev/logs/agent.log | tail -5
  ```
  Expected: no `failed` line naming the agent_session callback. (The hook itself is silent by design — `logger.debug` only; absence of failure IS the pass signal.)
- [ ] Optional trace: temporarily raise log level for `plugins.agent_session` to DEBUG and confirm `AgentSession: session <id> finalized` appears after `/new`.

## 6. search_similar returns non-empty (end-to-end recall)

- [ ] Start a session, send ≥2 messages, then in a NEW session with a related query, confirm `memory_context` is non-empty. Quick probe (same interpreter as the gateway):
  ```
  ~/.hermes-dev/installs/*/environments/*/venv/bin/python - <<'EOF'
  import asyncio, numpy as np, sys
  sys.path.insert(0, "/home/qwen/hermes-dev")
  from plugins.agent_session.embedding_provider import AsyncEmbeddingProvider
  from plugins.agent_session.memory_store import LanceDBMemoryStore
  cfg = {"embedding": {"endpoint": "http://192.168.9.100:8003/v1/embeddings",
                       "model": "qwen3-vl-embedding-2b-fp8"}}
  store = LanceDBMemoryStore(db_path="/home/qwen/.hermes-dev/agent_session_lancedb")
  emb = AsyncEmbeddingProvider(cfg)
  q = asyncio.run(emb.get_embedding("test query text"))
  hits = store.search_similar(query_vector=q, threshold=0.3, limit=5)
  print("hits:", len(hits), "| top:", hits[0]["text"][:60] if hits else None)
  EOF
  ```
  Expected: `hits ≥ 1` once episodes exist. Empty with rows present → threshold too high for fp16 cosine (config `threshold: 0.3` is the plan's L4 value; do not raise blindly — F11).

## Failure routing

- Plugin not registered → W1 manifest / config issue (not this fix).
- `AttributeError` on store/search → A2a not actually deployed (check `git log -1 -- plugins/agent_session/session_manager.py`).
- Hook never fires → A2b not deployed or session never finalizes (test with `/new`, not just shutdown).
- Endpoint dead → A5/F7 endpoint unification; do not paper over with the local default (verified dead).

**Owner gate:** the restart itself follows the fleet return-to-base protocol (DEPLOY-NOTE.md + docs/design/reanimation-protocol.md); health after boot is verified by `python -m hermes_rescue run-once --report`, never by the deploying agent's promise.