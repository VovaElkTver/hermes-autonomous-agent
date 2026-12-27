"""Layer C: LLM curator pass — wake handler for agent-channel skill-health reviews.

This module is the consequence side of the skill-health feedback loop:
1. Layer A (aggregator) writes failure_patterns + skill_gap_registry
2. Layer B (dispatcher) creates ctl_followup (kind=review, period_s=86400)
3. ticker.run_followups (15s) → _agent_deliver → ctl_agent_event
4. **This module** (Layer C): wake handler reads ctl_agent_event, calls LLM, writes proposals

Doctrine (Вл 12.12):
- Cadence: ticker-based 15s (through ctl_followup already wired)
- LLM endpoint: env HERMES_CURATOR_* > config curator.health_llm.* > disabled (no
  host pins in code; see tests/gateway/test_curator_endpoint_portability.py)
- Evidence limit: 50 rows from selection_log
- Confidence threshold: log ALL proposals (unaccepted for future analysis)
- Ledger location: $HERMES_HOME/skills/.curator_ledger.jsonl

The curator pass is the FIRST LLM touchpoint in the loop — everything upstream
is deterministic (selection_log → aggregate → dispatcher → ctl_followup →
ctl_agent_event). This module analyzes the data and PROPOSES fixes; a human
reviews and decides (merge via rtx5090).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Resolution order = env (HERMES_CURATOR_*) > config (curator.health_llm.*) > ""
# (disabled). Never pin a deploy-specific host here again: endpoints belong to
# configuration so every node pulling the update stays portable.
DEFAULT_LLM_ENDPOINT = ""
DEFAULT_LLM_MODEL = ""
LLM_TIMEOUT_S = 30


def _resolved_pair() -> tuple[str, str]:
    """env > config WITHOUT any code-level fallback; import-time contract."""
    from hermes_cli.config import cfg_get, load_config_readonly

    try:
        cfg = load_config_readonly()
    except Exception:
        cfg = {}
    endpoint = (
        os.environ.get("HERMES_CURATOR_ENDPOINT")
        or cfg_get(cfg, "curator", "health_llm", "endpoint")
        or ""
    )
    model = (
        os.environ.get("HERMES_CURATOR_MODEL")
        or cfg_get(cfg, "curator", "health_llm", "model")
        or ""
    )
    return str(endpoint), str(model)


LLM_ENDPOINT, LLM_MODEL = _resolved_pair()


def _llm_configured() -> bool:
    """True only when the deployment actually pointed us at an LLM."""
    return bool(LLM_ENDPOINT)


def _llm_settings() -> tuple[str, str, int]:
    """Resolve curator LLM endpoint/model/timeout.

    Precedence: env (HERMES_CURATOR_*) > config (curator.*) > fleet default.
    Lesson of 1a3cbefdb6: a deploy-specific constant silently breaks every other
    node after they pull the update — endpoints belong in configuration.
    """
    from hermes_cli.config import cfg_get, load_config_readonly

    try:
        cfg = load_config_readonly()
    except Exception:
        cfg = {}
    endpoint = (
        os.environ.get("HERMES_CURATOR_ENDPOINT")
        or cfg_get(cfg, "curator", "health_llm", "endpoint")
        or DEFAULT_LLM_ENDPOINT
    )
    model = (
        os.environ.get("HERMES_CURATOR_MODEL")
        or cfg_get(cfg, "curator", "health_llm", "model")
        or DEFAULT_LLM_MODEL
    )
    raw_timeout = (
        os.environ.get("HERMES_CURATOR_TIMEOUT_S")
        or cfg_get(cfg, "curator", "health_llm", "timeout_s")
        or LLM_TIMEOUT_S
    )
    try:
        timeout = max(1, int(raw_timeout))
    except (TypeError, ValueError):
        timeout = LLM_TIMEOUT_S
    return str(endpoint), str(model), timeout

# Evidence limit (50 rows per skill per Вл 12.12)
EVIDENCE_LIMIT = 50


def _get_ledger_path() -> Path:
    """Resolve ledger path: <HERMES_HOME>/skills/.curator_ledger.jsonl (profile-aware)."""
    from hermes_constants import get_hermes_home
    
    home = get_hermes_home()
    skills_dir = home / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    return skills_dir / ".curator_ledger.jsonl"


def _read_evidence(selection_db_path: str, skill_name: str, limit: int = EVIDENCE_LIMIT) -> list[dict[str, Any]]:
    """Read last N selection rows for a skill from selection_evaluation.db.

    Args:
        selection_db_path: path to selection_evaluation.db
        skill_name: the skill to analyze
        limit: max rows to read (default 50)

    Returns:
        list of dicts with keys: timestamp, query, status, quality, execution_time
    """
    conn = sqlite3.connect(selection_db_path)
    conn.row_factory = sqlite3.Row
    
    rows = conn.execute("""
        SELECT timestamp, query, result_status, result_quality, execution_time, error_message
        FROM selection_log
        WHERE selected_skill = ?
        ORDER BY timestamp DESC
        LIMIT ?
    """, (skill_name, limit)).fetchall()
    conn.close()
    
    return [
        {
            "timestamp": r["timestamp"],
            "query": (r["query"] or "")[:200],  # truncate long queries, handle NULL
            "status": r["result_status"],
            "quality": r["result_quality"],
            "execution_time": r["execution_time"],
            "error": (r["error_message"] or "")[:200] if r["error_message"] else None,
        }
        for r in rows
    ]


def _call_llm_curator(skill_name: str, evidence: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Call LLM (flash .100:8002) to analyze evidence and propose a fix.

    Args:
        skill_name: the flagged skill
        evidence: list of selection rows (last 50)

    Returns:
        dict with keys: problem, analysis, proposed_fix, confidence
        or None if LLM call failed
    """
    import requests
    
    # Build prompt (show first 10 evidence rows as example)
    evidence_sample = evidence[:10]
    prompt = f"""Skill '{skill_name}' has a failure pattern. Analyze the last {len(evidence)} selections:

Evidence sample (first 10 rows):
{json.dumps(evidence_sample, indent=2, ensure_ascii=False)}

Propose a fix. Respond in JSON with keys:
- problem: one-line description of the issue
- analysis: 2-3 sentences analyzing the pattern
- proposed_fix: concrete action (e.g., "disable skill", "fix timeout", "adjust selection threshold")
- confidence: 0.0-1.0 (how confident you are in this diagnosis)
"""
    
    endpoint, model, timeout = _llm_settings()
    try:
        response = requests.post(
            endpoint,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 500,
                "temperature": 0.3,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        
        content = response.json()["choices"][0]["message"]["content"]
        
        # Parse JSON from LLM response (try to extract JSON block)
        # Look for ```json ... ``` or raw JSON
        json_match = re.search(r"```json\s*(\{.*?\})\s*```", content, re.DOTALL)
        if json_match:
            proposal = json.loads(json_match.group(1))
        else:
            # Try raw JSON
            proposal = json.loads(content)
        
        # Validate schema
        required_keys = {"problem", "analysis", "proposed_fix", "confidence"}
        if not required_keys.issubset(proposal.keys()):
            logger.warning("LLM response missing keys: %s", required_keys - proposal.keys())
            return None
        
        # Validate confidence range
        confidence = float(proposal.get("confidence", 0.5))
        if not (0.0 <= confidence <= 1.0):
            logger.warning("LLM confidence out of range: %s", confidence)
            proposal["confidence"] = 0.5  # default
        
        return proposal
        
    except Exception as exc:
        logger.error("LLM curator call failed for skill %s: %s", skill_name, exc)
        return None


# Identity of the default dispatcher at import time. Tests/extensions may
# monkeypatch module attr `_call_llm_curator`; a non-default object means the
# caller supplied its own transport, so the pass runs its full flow (including
# bounded-retry bookkeeping) even when env/config carry no credentials.
_DEFAULT_LLM_CALL = _call_llm_curator


def _llm_dispatch_ready() -> bool:
    """True when a real or injected LLM dispatcher is available."""
    return _llm_configured() or _call_llm_curator is not _DEFAULT_LLM_CALL


def _append_to_ledger(proposal: dict[str, Any], skill_name: str, evidence_count: int) -> None:
    """Append one proposal to $HERMES_HOME/skills/.curator_ledger.jsonl.

    Args:
        proposal: dict with problem, analysis, proposed_fix, confidence
        skill_name: the skill this proposal is for
        evidence_count: how many selection rows were analyzed
    """
    ledger_path = _get_ledger_path()
    
    endpoint, model, _ = _llm_settings()
    entry = {
        "ts": datetime.now(UTC).isoformat(),
        "skill": skill_name,
        "problem": proposal.get("problem"),
        "analysis": proposal.get("analysis"),
        "proposed_fix": proposal.get("proposed_fix"),
        "confidence": proposal.get("confidence"),
        "evidence_count": evidence_count,
        "llm_model": model,
        "llm_endpoint": endpoint,
    }
    
    with ledger_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    
    logger.info("Curator proposal appended to ledger: skill=%s, confidence=%s", skill_name, proposal.get("confidence"))


def run_curator_pass(state_db_path: str, selection_db_path: str) -> int:
    """Wake handler: read pending ctl_agent_event, call LLM, write proposals.

    Args:
        state_db_path: path to state.db (holds ctl_agent_event)
        selection_db_path: path to selection_evaluation.db (holds selection_log)

    Returns:
        number of events processed (acked)
    """
    if not _llm_dispatch_ready():
        # Portability contract: unconfigured deployment = deterministic no-op.
        # Events stay 'pending' so a later configured pass can pick them up.
        # (An injected _call_llm_curator counts as configured — see above.)
        logger.info("Curator pass: LLM endpoint not configured, skipping")
        return 0
    conn = sqlite3.connect(state_db_path)
    conn.row_factory = sqlite3.Row
    
    # Find pending ctl_agent_event (kind=followup-wake)
    # Cap: max 10 per pass to prevent LLM avalanche on backlog (prevents 100+ sequential calls)
    MAX_EVENTS_PER_PASS = 10
    
    events = conn.execute("""
        SELECT msg_id, payload FROM ctl_agent_event
        WHERE state='pending' AND kind='followup-wake'
        ORDER BY created_at ASC
        LIMIT ?
    """, (MAX_EVENTS_PER_PASS,)).fetchall()
    
    if not events:
        logger.info("Curator pass: no pending events")
        conn.close()
        return 0
    
    processed = 0
    
    for event in events:
        msg_id = event["msg_id"]
        payload_json = event["payload"]
        
        try:
            payload = json.loads(payload_json)
            text = payload.get("text", "")
            
            # Parse skill names from text (format: "- skill_name: metrics")
            # Guard: only match if text contains skill-health marker
            if "SKILL HEALTH" not in text.upper():
                logger.debug("Curator pass: event %s skipped (no SKILL HEALTH marker)", msg_id)
                # Ack non-skill-health events to avoid reprocessing
                conn.execute(
                    "UPDATE ctl_agent_event SET state='acked' WHERE msg_id=?",
                    (msg_id,)
                )
                conn.commit()
                continue
            
            skill_matches = re.findall(r"- (\w+):", text)
            
            if not skill_matches:
                logger.warning("Curator pass: no skills found in event %s — acking", msg_id)
                conn.execute("UPDATE ctl_agent_event SET state='acked' WHERE msg_id=?", (msg_id,))
                conn.commit()
                continue
            
            logger.info("Curator pass: event %s flagged %d skills", msg_id, len(skill_matches))
            
            # For each flagged skill: read evidence, call LLM, write proposal
            for skill in skill_matches:
                evidence = _read_evidence(selection_db_path, skill, limit=EVIDENCE_LIMIT)
                
                if not evidence:
                    logger.warning("Curator pass: no evidence for skill %s", skill)
                    continue
                
                proposal = _call_llm_curator(skill, evidence)
                
                if proposal is None:
                    logger.warning("Curator pass: LLM failed for skill %s", skill)
                    continue
                
                _append_to_ledger(proposal, skill, len(evidence))
            
            # Ack the event
            conn.execute("UPDATE ctl_agent_event SET state='acked' WHERE msg_id=?", (msg_id,))
            processed += 1
            
        except Exception as exc:
            logger.error("Curator pass: event %s failed: %s", msg_id, exc, exc_info=True)
            # Bounded retry: increment retry_count in payload, ack after N=3
            try:
                payload_dict = json.loads(event["payload"])
                retry_count = payload_dict.get("retry_count", 0) + 1
                if retry_count < 3:
                    # Update payload with incremented retry_count
                    payload_dict["retry_count"] = retry_count
                    conn.execute(
                        "UPDATE ctl_agent_event SET payload=? WHERE msg_id=?",
                        (json.dumps(payload_dict), msg_id)
                    )
                    conn.commit()
                    logger.info("Curator pass: event %s retry_count=%d (will retry)", msg_id, retry_count)
                else:
                    # Ack after 3 failures
                    conn.execute("UPDATE ctl_agent_event SET state='acked' WHERE msg_id=?", (msg_id,))
                    conn.commit()
                    logger.warning("Curator pass: event %s acked after 3 retries (permanent failure)", msg_id)
            except Exception as retry_exc:
                logger.error("Curator pass: failed to update retry_count for %s: %s", msg_id, retry_exc)
                # Fallback: ack to prevent infinite reprocessing
                conn.execute("UPDATE ctl_agent_event SET state='acked' WHERE msg_id=?", (msg_id,))
                conn.commit()

    conn.commit()
    conn.close()
    
    logger.info("Curator pass: processed %d events", processed)
    return processed


def main() -> None:
    """CLI entry: run one curator pass. Exits 0 always (informational)."""
    import argparse
    from hermes_constants import get_hermes_home
    
    parser = argparse.ArgumentParser(description="LLM curator pass (one pass)")
    parser.add_argument("--state-db", default=None, help="state.db path (default: HERMES_HOME/state.db)")
    parser.add_argument("--selection-db", default=None, help="selection_evaluation.db path")
    args = parser.parse_args()
    
    home = get_hermes_home()
    state_db = args.state_db or str(home / "state.db")
    selection_db = args.selection_db or str(home / "cache" / "selection_evaluation.db")
    
    processed = run_curator_pass(state_db, selection_db)
    print(f"Curator pass: processed {processed} events")


if __name__ == "__main__":
    main()