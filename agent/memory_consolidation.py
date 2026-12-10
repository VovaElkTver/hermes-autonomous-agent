"""Memory consolidation cycle for SQLite memory provider (B2).

Implements scheduled consolidation: deduplication and age-based decay.
Temporal invalidation is already handled by the provider (invalid_at IS NOT NULL
excludes facts from search). This module focuses on:

1. Deduplication — find facts with near-identical embeddings (cosine similarity > threshold),
   keep the newest, mark older duplicates as superseded
2. Decay — facts older than decay_days → set invalid_at = now (soft expiration)

All operations are soft (marking, not deletion), preserving history.

Usage:
    from agent.memory_consolidation import run_consolidation
    summary = run_consolidation(db_path, config)

Config (hermes_cli/config_defaults.py):
    memory.consolidation.enabled: false (default off)
    memory.consolidation.interval_days: 7
    memory.consolidation.dedup_threshold: 0.95
    memory.consolidation.decay_days: 60
"""

from __future__ import annotations

import logging
import sqlite3
import struct
from datetime import datetime, UTC, timedelta
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    """Parse ISO timestamp to datetime, return None if invalid."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, AttributeError):
        return None


def _unpack_vec(blob: bytes) -> list[float]:
    """Unpack float32 blob to list."""
    if not blob:
        return []
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity. Returns 0.0 if vectors invalid."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def deduplicate_facts(
    conn: sqlite3.Connection,
    threshold: float = 0.95,
    max_facts: int = 1000,
) -> dict:
    """Phase 1: Find near-duplicate facts by embedding similarity.

    For each fact with an embedding, compare to all other active facts.
    If cosine_similarity > threshold, they are near-duplicates.
    Keep the newest (by created_at), mark older as superseded.

    Returns summary dict with:
    - duplicates_found: count of pairs found
    - duplicates_invalidated: count of facts marked as superseded
    """
    # Fetch active facts with embeddings, ordered by created_at DESC (newest first)
    cur = conn.execute(
        "SELECT id, text, embedding, created_at FROM facts "
        "WHERE invalid_at IS NULL AND embedding IS NOT NULL "
        "ORDER BY created_at DESC LIMIT ?",
        (max_facts,)
    )
    facts = cur.fetchall()

    if len(facts) < 2:
        return {"duplicates_found": 0, "duplicates_invalidated": 0}

    # Build list of (id, text, vec, created_at)
    fact_list = []
    for fid, text, blob, created in facts:
        vec = _unpack_vec(blob)
        if vec:
            fact_list.append((fid, text, vec, created))

    duplicates_found = 0
    duplicates_invalidated = 0
    superseded_ids: set[str] = set()

    # For each fact, check against all older facts (already sorted DESC)
    for i, (id1, text1, vec1, created1) in enumerate(fact_list):
        if id1 in superseded_ids:
            continue  # Skip if already marked as superseded

        for j in range(i + 1, len(fact_list)):
            id2, _text2, vec2, _created2 = fact_list[j]

            if id2 in superseded_ids:
                continue  # Skip if already marked

            similarity = _cosine_similarity(vec1, vec2)
            if similarity > threshold:
                duplicates_found += 1
                # id1 is newer (DESC order), so invalidate id2
                cur = conn.execute(
                    f"UPDATE facts SET invalid_at=?, text='[SUPERSEDED BY {id1}]' "
                    "WHERE id=? AND invalid_at IS NULL",
                    (_now_iso(), id2)
                )
                if cur.rowcount > 0:
                    duplicates_invalidated += 1
                    superseded_ids.add(id2)
                    logger.debug(
                        "consolidation: dedup %s (duplicate of %s, similarity=%.3f)",
                        id2, id1, similarity
                    )

    conn.commit()

    if duplicates_invalidated > 0:
        logger.info(
            "consolidation: invalidated %d near-duplicate facts (threshold=%.2f)",
            duplicates_invalidated, threshold
        )

    return {
        "duplicates_found": duplicates_found,
        "duplicates_invalidated": duplicates_invalidated,
    }


def decay_old_facts(
    conn: sqlite3.Connection,
    decay_days: int = 60,
    min_age_days: int = 0,
) -> dict:
    """Phase 2: Soft-expire facts older than decay_days.

    A fact is expired if:
    - Older than decay_days (based on created_at)
    - Not already invalidated

    Returns summary dict with:
    - facts_expiring: count of facts that would expire
    - facts_expired: count of facts actually marked as expired
    """
    cutoff = datetime.now(UTC) - timedelta(days=decay_days)
    cutoff_iso = cutoff.isoformat()

    # Find facts older than cutoff
    cur = conn.execute(
        "SELECT id, created_at FROM facts "
        "WHERE invalid_at IS NULL AND created_at < ?",
        (cutoff_iso,)
    )
    old_facts = cur.fetchall()

    if not old_facts:
        return {"facts_expiring": 0, "facts_expired": 0}

    facts_expiring = len(old_facts)
    facts_expired = 0

    for fid, created_at in old_facts:
        # Double-check age (in case of timezone issues)
        created_dt = _parse_iso(created_at)
        if not created_dt or created_dt >= cutoff:
            continue

        cur = conn.execute(
            f"UPDATE facts SET invalid_at=?, text='[EXPIRED: AGE > {decay_days} DAYS]' "
            "WHERE id=? AND invalid_at IS NULL",
            (_now_iso(), fid)
        )
        if cur.rowcount > 0:
            facts_expired += 1
            logger.debug("consolidation: decay %s (created %s)", fid, created_at)

    conn.commit()

    if facts_expired > 0:
        logger.info(
            "consolidation: expired %d old facts (decay_days=%d)",
            facts_expired, decay_days
        )

    return {
        "facts_expiring": facts_expiring,
        "facts_expired": facts_expired,
    }


def run_consolidation(
    db_path: Path,
    config: Optional[dict] = None,
) -> dict:
    """Run a full consolidation pass on memory.sqlite.

    Args:
        db_path: Path to memory.sqlite
        config: Config dict with keys:
            - dedup_threshold: float (default 0.95)
            - decay_days: int (default 60)
            - max_facts: int (default 1000)

    Returns summary dict with stats from both phases.
    """
    config = config or {}
    dedup_threshold = config.get("dedup_threshold", 0.95)
    decay_days = config.get("decay_days", 60)
    max_facts = config.get("max_facts", 1000)

    logger.info(
        "consolidation: starting (dedup_threshold=%.2f, decay_days=%d, max_facts=%d)",
        dedup_threshold, decay_days, max_facts
    )

    conn = sqlite3.connect(str(db_path))
    try:
        # Phase 1: Deduplication
        dedup_stats = deduplicate_facts(conn, threshold=dedup_threshold, max_facts=max_facts)

        # Phase 2: Decay
        decay_stats = decay_old_facts(conn, decay_days=decay_days)

        summary = {
            "duplicates_found": dedup_stats["duplicates_found"],
            "duplicates_invalidated": dedup_stats["duplicates_invalidated"],
            "facts_expiring": decay_stats["facts_expiring"],
            "facts_expired": decay_stats["facts_expired"],
            "db_path": str(db_path),
            "timestamp": _now_iso(),
        }

        logger.info("consolidation: complete — %s", summary)
        return summary

    finally:
        conn.close()
