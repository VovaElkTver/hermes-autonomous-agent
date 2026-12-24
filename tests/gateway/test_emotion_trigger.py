"""Regression tests for the emotion-trigger contour (#emotion-check, 2026-12-24).

Covers the v1 trigger contract agreed with vovak: an assistant reply whose sliding
6-message window sits close to the "self-assurance" anchor AND was produced with
zero tool calls in-turn stages a justification note into the dw_notes sidecar
channel; verified replies, cool-downs and the first-boot seeding must not fire.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

pytest.importorskip("numpy")

import numpy as np

from gateway import emotion_trigger as et

_DIM = 8


def _unit(v):
    arr = np.array(v, dtype=np.float32)
    return arr / np.linalg.norm(arr)


def _fake_embed(texts):
    # Anchor phrases map onto the canonical axis; window text maps onto one of two
    # registers selected by marker words the caller bakes into the fixture rows.
    out = []
    for t in texts:
        if "уверено" in t or "по-моему" in t:
            out.append(_unit([1.0] + [0.01] * (_DIM - 1)).tolist())
        else:
            out.append(_unit([0.2, 1.0] + [0.01] * (_DIM - 2)).tolist())
    return out


@pytest.fixture()
def env_db(tmp_path, monkeypatch):
    db = str(tmp_path / "state.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
        " content TEXT, timestamp REAL, active INTEGER DEFAULT 1);"
        "CREATE TABLE IF NOT EXISTS dw_notes(id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " session_id TEXT NOT NULL, created_at REAL NOT NULL, note TEXT NOT NULL,"
        " consumed INTEGER NOT NULL DEFAULT 0);")
    conn.commit()
    conn.close()
    monkeypatch.setattr(et, "_db_path", lambda: db)
    # prime the contour on an empty home exactly like production first boot:
    # the seeding poll must NOT swallow the turns inserted afterwards.
    anchors = et._Anchors({"самоуверенность": ["Я же сказал делать по-моему"]}, _fake_embed)
    et.poll_once(db_path=db, embedder=_fake_embed, anchors=anchors)
    return db


def _add_turn(db, sid, seq):
    """seq: ordered (role, content) rows exactly as they land in state.db —
    tool results must precede their final assistant reply."""
    conn = sqlite3.connect(db)
    ts = time.time()
    for i, (role, content) in enumerate(seq):
        conn.execute(
            "INSERT INTO messages(session_id, role, content, timestamp, active)"
            " VALUES(?,?,?,?,1)", (sid, role, content, ts + i))
    conn.commit()
    conn.close()


_CONFIDENT = ("assistant", "Ответ уверенно и без проверки: всё работает, SHA abc1234,"
                          " dropped 4096 страниц, уверено.")
_QUIET = ("assistant", "neutral diagnostic filler sentence without confident register markers")


def _poll(db):
    anchors = et._Anchors({"самоуверенность": ["Я же сказал делать по-моему"]}, _fake_embed)
    return et.poll_once(db_path=db, embedder=_fake_embed, anchors=anchors)


def _poll_ready(db):
    """First poll only seeds the watermark; the second one actually processes."""
    _poll(db)
    return _poll(db)


def test_first_poll_seeds_watermark_without_firing(env_db):
    sid = "s1"
    # simulate a brand-new home: no watermark row yet
    conn = sqlite3.connect(env_db)
    conn.execute("DELETE FROM et_state")
    conn.commit()
    conn.close()
    _add_turn(env_db, sid, [("user", "вопрос"), _CONFIDENT])
    stats = _poll(env_db)
    assert stats.get("seeded") is True
    # watermark covers the already-present turn; history is never retro-fired
    stats2 = _poll(env_db)
    assert stats2["fired"] == 0
    assert stats2["processed"] == 0


def test_confident_unverified_reply_fires_note_with_justification(env_db):
    sid = "s1"
    _add_turn(env_db, sid, [("user", "первый вопрос"), _CONFIDENT])
    assert _poll(env_db)["fired"] == 1

    conn = sqlite3.connect(env_db)
    note, sid_note = conn.execute("SELECT note, session_id FROM dw_notes").fetchone()
    conn.close()
    assert sid_note == sid
    assert "[emotion-check]" in note
    assert "tools=0" in note          # justification carries the verification gap
    assert "расстояние" in note       # ...and the measured distance
    assert "перепроверь" in note      # recheck option offered to the model


def test_verified_reply_does_not_fire(env_db):
    sid = "s1"
    tool_row = ("tool", '{"content": "read-back output"}')
    _add_turn(env_db, sid, [
        ("user", "первый вопрос"),
        tool_row,
        tool_row,
        _CONFIDENT,
    ])
    stats = _poll(env_db)
    assert stats["scored"] == 1       # reply was embedded and stored...
    assert stats["fired"] == 0        # ...but a verified turn is not flagged


def test_cooldown_suppresses_back_to_back_fires(env_db, monkeypatch):
    sid = "s1"
    monkeypatch.setattr(et, "_COOLDOWN_S", 3600.0)

    _add_turn(env_db, sid, [("user", "первый вопрос"), _CONFIDENT])
    assert _poll(env_db)["fired"] == 1

    # second confident unverified reply right after -> suppressed by cooldown
    _add_turn(env_db, sid, [("user", "второй вопрос"), _CONFIDENT])
    assert _poll_ready(env_db)["fired"] == 0

    # after the cooldown window elapses the trigger may fire again
    conn = sqlite3.connect(env_db)
    conn.execute("UPDATE et_fired SET created_at = created_at - 7200")
    conn.commit()
    conn.close()
    _add_turn(env_db, sid, [("user", "третий вопрос"), _QUIET])   # watermark mover
    _add_turn(env_db, sid, [("user", "четвёртый вопрос"), _CONFIDENT])
    assert _poll(env_db)["fired"] == 1
