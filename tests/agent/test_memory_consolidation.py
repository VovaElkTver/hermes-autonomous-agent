"""Unit tests for B2: Memory consolidation cycle (dedup + decay)."""

import sqlite3
import struct
from datetime import datetime, UTC, timedelta
from pathlib import Path
import pytest

from agent.memory_consolidation import (
    deduplicate_facts,
    decay_old_facts,
    run_consolidation,
    _cosine_similarity,
    _unpack_vec,
)


def _make_embedding(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _create_test_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test_memory.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE facts(
            id TEXT PRIMARY KEY, text TEXT NOT NULL, kind TEXT DEFAULT 'fact',
            source_profile TEXT, author TEXT, created_at TEXT, valid_at TEXT,
            invalid_at TEXT, embedding BLOB, norm TEXT);
    """)
    conn.commit()
    conn.close()
    return db_path


class TestCosineSimilarity:
    def test_identical_vectors(self):
        a = [1.0, 0.0, 0.0]
        assert _cosine_similarity(a, a) == pytest.approx(1.0)

    def test_orthogonal_vectors(self):
        a = [1.0, 0.0, 0.0]
        b = [0.0, 1.0, 0.0]
        assert _cosine_similarity(a, b) == pytest.approx(0.0)

    def test_similar_vectors(self):
        a = [1.0, 0.0, 0.0]
        b = [0.99, 0.1, 0.0]
        assert _cosine_similarity(a, b) > 0.99


class TestDeduplicateFacts:
    def test_exact_duplicate(self, tmp_path):
        db_path = _create_test_db(tmp_path)
        conn = sqlite3.connect(str(db_path))
        now = datetime.now(UTC).isoformat()
        old_date = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        vec = _make_embedding([1.0, 0.0, 0.0])
        
        conn.execute("INSERT INTO facts VALUES('f_new', 'New', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (now, now, vec))
        conn.execute("INSERT INTO facts VALUES('f_old', 'Old', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (old_date, old_date, vec))
        conn.commit()
        
        stats = deduplicate_facts(conn, threshold=0.95)
        row = conn.execute("SELECT invalid_at, text FROM facts WHERE id='f_old'").fetchone()
        conn.close()
        
        assert stats["duplicates_invalidated"] == 1
        assert row[0] is not None
        assert "[SUPERSEDED BY" in row[1]


class TestDecayOldFacts:
    def test_old_fact_expires(self, tmp_path):
        db_path = _create_test_db(tmp_path)
        conn = sqlite3.connect(str(db_path))
        old_date = (datetime.now(UTC) - timedelta(days=90)).isoformat()
        vec = _make_embedding([1.0, 0.0, 0.0])
        
        conn.execute("INSERT INTO facts VALUES('f_old', 'Old fact', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (old_date, old_date, vec))
        conn.commit()
        
        stats = decay_old_facts(conn, decay_days=60)
        row = conn.execute("SELECT invalid_at, text FROM facts WHERE id='f_old'").fetchone()
        conn.close()
        
        assert stats["facts_expired"] == 1
        assert row[0] is not None
        assert "[EXPIRED: AGE >" in row[1]


class TestRunConsolidation:
    def test_full_pass(self, tmp_path):
        db_path = _create_test_db(tmp_path)
        conn = sqlite3.connect(str(db_path))
        now = datetime.now(UTC).isoformat()
        old_date = (datetime.now(UTC) - timedelta(days=90)).isoformat()
        vec1 = _make_embedding([1.0, 0.0, 0.0])
        vec2 = _make_embedding([0.0, 1.0, 0.0])
        
        conn.execute("INSERT INTO facts VALUES('f1', 'New unique', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (now, now, vec1))
        conn.execute("INSERT INTO facts VALUES('f2', 'Old dup', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (old_date, old_date, vec1))
        conn.execute("INSERT INTO facts VALUES('f3', 'Old diff', 'fact', 'p', NULL, ?, ?, NULL, ?, NULL)", (old_date, old_date, vec2))
        conn.commit()
        conn.close()
        
        summary = run_consolidation(db_path, {"dedup_threshold": 0.95, "decay_days": 60})
        
        assert summary["duplicates_invalidated"] >= 1
        assert summary["facts_expired"] >= 1

