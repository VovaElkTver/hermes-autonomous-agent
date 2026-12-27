"""llmlog: offline capture of model reasoning for self-improvement loops.

Owner-facing contract (Вл, 25.12): reasoning streams are machine-only material
for GEPA/reflection pipelines — never shown to humans by this module. The
gateway turn path calls ``capture_turn`` after ``agent:end`` (off the event
loop via ``asyncio.to_thread``); everything here fails closed and silent:
capture errors must never break a chat turn.

Storage lives in its own sqlite file ``$HERMES_HOME/llmlog.db`` (the default
home is ``~/.hermes`` on Linux/macOS and ``%LOCALAPPDATA%\\hermes`` on Windows)
so the heavy
reasoning blobs never bloat state.db and can be retained/pruned on their own
schedule. The reasoning text arrives already normalized
(``agent_result["last_reasoning"]``, produced by agent/turn_finalizer.py);
this module owns filtering (redact/clamp) and storage only.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time

from hermes_cli.config import get_hermes_home

DB_NAME = "llmlog.db"
DEFAULT_MAX_CHARS = 200_000
DEFAULT_RETENTION_DAYS = 30

_CLAMP_MARKER = "\n...[llmlog-clamp]...\n"

# Credential-looking substrings redacted before anything hits disk.
# Covers: OpenAI-style sk- keys (incl. sk-proj-/sk-ant-), GitHub tokens
# (ghp_/gho_/ghu_/ghs_/ghr_ and github_pat_), Slack xox*, AWS AKIA, Google
# AIza, HuggingFace hf_, generic key/value assignments (quoted or bare), and
# Bearer headers (case-insensitive).
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|token|password|secret)\s*[:=]\s*(\"[^\"]*\"|'[^']*'|\S+)"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}"),
)


def db_path() -> str:
    return str(get_hermes_home() / DB_NAME)


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path()), exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(conn: sqlite3.Connection | None = None) -> None:
    """Create the llmlog schema (v2). Idempotent.

    Tables:
      reasoning_turns — filtered reasoning text blobs (big, one per captured turn).
      turns           — turn-level structured record for mining: outcome, exit
                        reason, api_calls; FK-chains to its reasoning row.
    Tool-call detail is NOT duplicated here: state.db already persists
    messages.tool_calls; correlate via session_id + ts.
    """
    own = conn is None
    conn = conn or _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reasoning_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                session_id TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                n_chars INTEGER NOT NULL DEFAULT 0,
                sha1 TEXT NOT NULL DEFAULT '',
                reasoning TEXT NOT NULL,
                meta TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reasoning_turns_ts ON reasoning_turns(ts)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                session_id TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL DEFAULT 'ok',
                turn_exit_reason TEXT NOT NULL DEFAULT '',
                api_calls INTEGER NOT NULL DEFAULT 0,
                n_reasoning_chars INTEGER NOT NULL DEFAULT 0,
                reasoning_id INTEGER REFERENCES reasoning_turns(id)
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_ts ON turns(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id)")
        conn.commit()
    finally:
        if own:
            conn.close()


def redact(text: str) -> str:
    """Mask credential-looking substrings before anything hits disk."""
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def clamp(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Head+tail clamp keeping both ends; the result is <= max_chars."""
    if len(text) <= max_chars:
        return text
    budget = max_chars - len(_CLAMP_MARKER)
    half = budget // 2
    return text[:half] + _CLAMP_MARKER + text[-half:]


_last_sweep = 0.0


def configured_block() -> dict:
    """The [llmlog] config block, or {} when config is unreadable."""
    try:
        from hermes_cli.config import load_config

        cfg = load_config()
        blk = cfg.get("llmlog") if isinstance(cfg, dict) else None
        return blk if isinstance(blk, dict) else {}
    except Exception:
        return {}


def configured_enabled(config_getter=None) -> bool:
    """Env-first gate so the owner can force either way without editing yaml."""
    env = os.environ.get("HERMES_LLMLOG")
    if env is not None:
        return env.strip().lower() not in ("", "0", "false", "no")
    if config_getter is not None:
        try:
            return bool((config_getter() or {}).get("enabled", False))
        except Exception:
            return False
    return bool(configured_block().get("enabled", False))


def capture_turn(
    session_id: str,
    model: str = "",
    provider: str = "",
    reasoning_text: str = "",
    *,
    enabled: bool | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    outcome: str = "ok",
    turn_exit_reason: str = "",
    api_calls: int = 0,
) -> int | None:
    """Filter and store one turn's structured record + reasoning.

    Writes a `turns` row (mining surface) and, when reasoning text is present,
    a `reasoning_turns` row linked from it — in one transaction. Returns the
    turns row id or None when gated off / empty. Never raises; runs OFF the
    event loop (callers wrap in asyncio.to_thread).
    """
    empty_reasoning = not (reasoning_text or "").strip()
    if empty_reasoning and outcome == "ok":
        return None
    if enabled is None:
        enabled = configured_enabled()
    if not enabled:
        return None
    block = configured_block()
    if max_chars == DEFAULT_MAX_CHARS:
        try:
            max_chars = int(block.get("max_chars") or DEFAULT_MAX_CHARS)
        except Exception:
            pass
    try:
        ts = time.time()
        ensure_schema()
        conn = _connect()
        try:
            conn.execute("BEGIN")
            cur = conn.execute(
                "INSERT INTO turns(ts, session_id, model, provider, outcome,"
                " turn_exit_reason, api_calls) VALUES(?,?,?,?,?,?,?)",
                (ts, session_id, model or "", provider or "", outcome,
                 turn_exit_reason[:64], int(api_calls or 0)),
            )
            turn_id = cur.lastrowid
            reasoning_id = None
            if not empty_reasoning:
                filtered = clamp(redact(reasoning_text.strip()), max_chars)
                sha1 = hashlib.sha1(f"{session_id}|{filtered}".encode()).hexdigest()[:16]
                rcur = conn.execute(
                    "INSERT INTO reasoning_turns(ts, session_id, model, provider,"
                    " n_chars, sha1, reasoning) VALUES(?,?,?,?,?,?,?)",
                    (ts, session_id, model or "", provider or "", len(filtered), sha1, filtered),
                )
                reasoning_id = rcur.lastrowid
                conn.execute(
                    "UPDATE turns SET n_reasoning_chars=?, reasoning_id=? WHERE id=?",
                    (len(filtered), reasoning_id, turn_id),
                )
            conn.commit()
            _maybe_sweep(block)
            return turn_id
        finally:
            conn.close()
    except Exception:
        return None


def _maybe_sweep(block: dict) -> None:
    """Sweep at most once per day, honoring [llmlog].retention_days."""
    global _last_sweep
    now = time.time()
    if now - _last_sweep < 86400:
        return
    _last_sweep = now
    try:
        days = int(block.get("retention_days") or DEFAULT_RETENTION_DAYS)
    except Exception:
        days = DEFAULT_RETENTION_DAYS
    sweep_retention(days)


def sweep_retention(retention_days: int = DEFAULT_RETENTION_DAYS) -> int:
    """Delete rows older than the retention window. Returns deleted count."""
    cutoff = time.time() - retention_days * 86400
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM reasoning_turns WHERE ts < ?", (cutoff,))
        conn.commit()
        return cur.rowcount or 0
    finally:
        conn.close()
