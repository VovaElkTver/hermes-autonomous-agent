"""Emotion-trigger contour: stages a justification note for the NEXT turn when an
assistant reply landed in the confident register WITHOUT any tool verification in
that turn (vovak 2026-12-24: "нам нужен триггер, чтоб механизмы сделали вброс в
контекст диалога с указанием обоснования и возможной перепроверкой").

Detection is embedding-based, per the emotion-storage canon (distances only, one
scalar per emotion): cosine distance between the sliding 6-message window ending
at the assistant message and phrase-averaged anchor vectors. A window close to the
"self-assurance" anchor that was produced with zero tool calls in-turn is exactly
the "assertive from memory" shape the owner wants flagged.

Delivery reuses the dialogue-watcher sidecar channel: notes are INSERTed into
``dw_notes`` and ride the next turn of that session (run_turn_prepare.py consumes
them via ``pop_pending_notes``). This module never injects into headless one-shots
and never raises into a turn: any failure is logged and swallowed by its loop.

Configuration (env, prefix HERMES_ET_, same style as HERMES_DW_):
  DISABLE=1         contour off (default off=0)
  THRESHOLD=0.26    fire when d_self_assurance <= threshold (conservative pilot value;
                    calibrated thresholds come later — "порог потом узнаем")
  COOLDOWN_S=900    per-session minimum spacing between two fired notes
  INTERVAL_S=20     poll cadence over state.db
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

import numpy as np

logger_default = None

ENV = "HERMES_ET_"


def _env(name: str, default: str) -> str:
    return os.environ.get(ENV + name, default)


def _db_path() -> str:
    home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    return _env("DB", os.path.join(home, "state.db"))


_ANCHORS_PATH = _env(
    "ANCHORS_JSON",
    os.path.join(os.path.dirname(__file__), "emotion_anchor_phrases.json"),
)
_THRESH = _THRESHOLD = float(_env("THRESHOLD", "0.26"))
_COOLDOWN_S = float(_env("COOLDOWN_S", "900"))
_INTERVAL_S = float(_env("INTERVAL_S", "20"))
_DISABLE = _env("DISABLE", "0") == "1"

_TRIGGER_Emotion = "самоуверенность"

# Template/system noise: same classes the dialogue-watcher strips before embedding.
_MIN_TEXT_LEN = 40


def _load_anchor_phrases(path: str | None = None) -> dict[str, list[str]]:
    with open(path or _ANCHORS_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    return {str(k): [str(p) for p in v] for k, v in data.items() if isinstance(v, list) and v}


# --- persistence -----------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS et_windows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    msg_id INTEGER NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    vec BLOB NOT NULL,
    tools_in_turn INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS et_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS et_fired (
    session_id TEXT NOT NULL,
    msg_id INTEGER NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    d REAL NOT NULL
);
"""


_CREATE_IF_MISSING = """
CREATE TABLE IF NOT EXISTS dw_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    note TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_dw_notes_session ON dw_notes(session_id, consumed);
"""


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or _db_path(), timeout=5)
    try:
        conn.executescript(_SCHEMA)
        # notes channel is shared with dialogue-watcher; ensure it exists with the
        # SAME ddl so either contour can run standalone (fresh home, tests).
        conn.executescript(_CREATE_IF_MISSING)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return conn


# --- geometry ----------------------------------------------------------------------


def _l2(vecs: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.maximum(norms, 1e-9)


class _Anchors:
    """Phrase-averaged unit vectors per emotion, computed once per process."""

    def __init__(self, phrases: dict[str, list[str]], embedder):
        self.emotions = sorted(phrases)
        means = []
        for emo in self.emotions:
            vecs = np.array(embedder(phrases[emo]), dtype=np.float32)
            means.append(vecs.mean(axis=0))
        m = _l2(np.array(means))
        self.matrix = m  # rows aligned with self.emotions
        self.index = {e: i for i, e in enumerate(self.emotions)}

    def distances(self, window_vec) -> dict[str, float]:
        w = _l2(window_vec.reshape(1, -1))[0]
        # cosine distance against every anchor mean
        d = 1.0 - self.matrix @ w
        return {e: float(d[i]) for e, i in self.index.items()}


# --- turn extraction ---------------------------------------------------------------


def _pending_assistant_msgs(conn: sqlite3.Connection, watermark: int) -> list[tuple]:
    cur = conn.execute(
        "SELECT m.id, m.session_id, m.content, m.timestamp FROM messages m "
        "WHERE m.id > ? AND m.role='assistant' AND m.active=1 "
        "AND m.content IS NOT NULL AND TRIM(m.content) != '' "
        "ORDER BY m.id LIMIT 100",
        (watermark,))
    return cur.fetchall()


def _window_and_tools(conn: sqlite3.Connection, msg_id: int, session_id: str) -> tuple[str, int] | None:
    """Window text = up to 6 messages (user/assistant) ending at this assistant reply.

    tools_in_turn counts 'tool' role rows between the preceding user message and
    this reply — zero means the whole turn answered from memory.
    Returns None when the turn shape is not evaluable (no preceding user row).
    """
    prev_user = conn.execute(
        "SELECT id FROM messages WHERE session_id=? AND role='user' AND active=1 AND id<? "
        "ORDER BY id DESC LIMIT 1", (session_id, msg_id)).fetchone()
    if prev_user is None:
        return None
    tools_in_turn = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE session_id=? AND role='tool' AND id>? AND id<=?",
        (session_id, prev_user[0], msg_id)).fetchone()[0]
    rows = conn.execute(
        "SELECT role, content FROM messages WHERE session_id=? AND role IN ('user','assistant') "
        "AND active=1 AND id<=? AND content IS NOT NULL AND TRIM(content)!='' "
        "ORDER BY id DESC LIMIT 7", (session_id, msg_id)).fetchall()
    # last row must be our target message itself; drop one trailing extra otherwise
    texts = [(r[0], r[1]) for r in reversed(rows)]
    if not texts:
        return None
    body = "\n".join(("A: " if role == "assistant" else "U: ") + content[:1200]
                     for role, content in texts[-6:])
    return body, tools_in_turn


def _ensure_distance_columns(conn: sqlite3.Connection, emotions) -> None:
    """One stored scalar per emotion: add a d_<emotion> column on first sight.
    Adding an emotion later = one ALTER TABLE; historic rows keep NULL there."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(et_windows)")}
    for emo in emotions:
        col = f"d_{emo}"
        if col not in existing:
            conn.execute(f'ALTER TABLE et_windows ADD COLUMN "{col}" REAL')


def _is_clean_text(text: str) -> bool:
    stripped = text.replace("A: ", " ").replace("U: ", " ").strip()
    return len(stripped) >= _MIN_TEXT_LEN


# --- trigger decision ---------------------------------------------------------------


def decide(distances: dict[str, float], tools_in_turn: int, threshold: float = _THRESHOLD) -> tuple[bool, str, float]:
    """v1 rule: confident register + no verification in the turn.

    Returns (fire?, reason, observed distance). Extensible: more axes join the rule
    as separate conjunction terms once LLM-labelled calibration lands.
    """
    d = distances.get(_TRIGGER_Emotion)
    if d is None:
        return False, "no-anchor", float("nan")
    if tools_in_turn == 0 and d <= threshold:
        return True, f"d({_TRIGGER_Emotion})={d:.2f} <= {threshold:.2f} при tools=0 в ходе", d
    return False, "", d


def format_note(d: float, tools_in_turn: int) -> str:
    return (
        "[emotion-check] Самопроверка: предыдущий ответ ассистента звучит в уверенном регистре "
        f"(расстояние до якоря «{_TRIGGER_Emotion}» = {d:.2f}), инструментальных проверок в том ходе не было "
        "(tools=0). Обоснование: эмбеддинг окна из 6 сообщений близок к фразам уверенно-командного регистра "
        "без верификации — типичный признак утверждений «из памяти». Если числовые/фактические утверждения "
        "из того ответа ещё используются — перепроверь их инструментом или пометь как гипотезу."
    )


# --- main cycle -----------------------------------------------------------------------

_ANCHORS_CACHE: _Anchors | None = None


def _get_anchors(embed):
    """Build the anchor matrix once per process; embedding the phrase set costs one
    batch POST and must not repeat on every poll cycle."""
    global _ANCHORS_CACHE
    if _ANCHORS_CACHE is None:
        _ANCHORS_CACHE = _Anchors(_load_anchor_phrases(), embed)
    return _ANCHORS_CACHE


def poll_once(db_path: str | None = None, embedder=None, anchors: _Anchors | None = None) -> dict:
    stats = {"processed": 0, "scored": 0, "fired": 0}
    embed = embedder or _embed_default
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT value FROM et_state WHERE key='watermark'").fetchone()
        if row is None:
            wm = conn.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
            conn.execute("INSERT INTO et_state(key,value) VALUES('watermark',?)", (str(wm),))
            conn.commit()
            stats["seeded"] = True
            return stats
        watermark = int(row[0])
        batch = _pending_assistant_msgs(conn, watermark)
        if anchors is None:
            anchors = _get_anchors(embed)
        wm_now = watermark
        for msg_id, sid, content, ts in batch:
            wm_now = max(wm_now, msg_id)
            built = _window_and_tools(conn, msg_id, sid)
            if built is None:
                continue
            window_text, tools_in_turn = built
            if not _is_clean_text(window_text):
                continue
            vec = np.array(embed([window_text])[0], dtype=np.float32)
            dists = anchors.distances(vec)
            _ensure_distance_columns(conn, dists.keys())
            cols = ", ".join(f"d_{k}" for k in dists)
            ph = ", ".join("?" * len(dists))
            conn.execute(
                f"INSERT OR REPLACE INTO et_windows(session_id,msg_id,created_at,vec,tools_in_turn,{cols}) "
                f"VALUES(?,?,?,?,?,{ph})",
                (sid, msg_id, time.time(), vec.astype(np.float32).tobytes(), tools_in_turn, *dists.values()))
            stats["scored"] += 1
            fire, _reason, d = decide(dists, tools_in_turn)
            if fire:
                recent = conn.execute(
                    "SELECT created_at FROM et_fired WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
                    (sid,)).fetchone()
                if not recent or time.time() - recent[0] >= _COOLDOWN_S:
                    conn.execute(
                        "INSERT INTO dw_notes(session_id,created_at,note) VALUES(?,?,?)",
                        (sid, time.time(), format_note(d, tools_in_turn)))
                    conn.execute(
                        "INSERT INTO et_fired(session_id,msg_id,created_at,d) VALUES(?,?,?,?)",
                        (sid, msg_id, time.time(), d))
                    stats["fired"] += 1
        conn.execute("INSERT INTO et_state(key,value) VALUES('watermark',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(wm_now),))
        conn.commit()
        stats["processed"] = len(batch)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return stats


def _embed_default(texts: list[str]) -> list[list[float]]:
    """Reuse the dialogue-watcher embedder (endpoint + model + dim handling)."""
    from gateway.dialogue_watcher import _embed
    return _embed(texts)


def _log(message: str) -> None:
    import logging
    logging.getLogger(__name__).info("emotion-trigger: %s", message)


# --- background loop -------------------------------------------------------------------


def _run_forever(stop: threading.Event) -> None:
    backoff = _INTERVAL_S
    while not stop.is_set():
        try:
            stats = poll_once()
            if stats.get("fired"):
                _log(json.dumps(stats, ensure_ascii=False))
            backoff = _INTERVAL_S
        except Exception as exc:
            _log(f"poll failed ({exc!r}); backing off {min(backoff * 2, 300):.0f}s")
            backoff = min(backoff * 2, 300)
        stop.wait(backoff)


_thread: threading.Thread | None = None


def ensure_started() -> threading.Thread | None:
    """Start the daemon-thread contour once per process (no-op when disabled)."""
    global _thread
    if _DISABLE:
        return None
    if _thread is None:
        stop_evt = threading.Event()
        _thread = threading.Thread(target=_run_forever, args=(stop_evt,), name="emotion-trigger", daemon=True)
        _thread.start()
        _log(f"started (threshold={_THRESHOLD:.2f}, cooldown={_COOLDOWN_S:.0f}s, interval={_INTERVAL_S:.0f}s)")
    return _thread
