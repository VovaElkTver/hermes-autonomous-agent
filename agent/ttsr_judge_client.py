"""TTSR judged-gate judge transport: HTTP client + config factory.

Separated from ttsr_judged.py (which is policy-only and "never executes
anything") because this module does I/O. Borrows the transport patterns from
plugins/supervisor/judge.py but does NOT import it (boundary rule: core never
imports a bundled plugin module) — the urllib / _clip / json-mode patterns are
re-implemented here.

LocalJudgeClient: blocking POST /chat/completions (urllib), temperature 0,
response_format json_object, timeout clamped to min(timeout_s, 30), Bearer
EMPTY (the fleet judge is a keyless local server), prompt clipped head/tail,
and truncation detected (empty content + finish_reason=length -> RuntimeError,
which the caller's check() turns into fail-open).

judge_client_from_config(): reads ttsr.judge via load_config_readonly();
enabled=false (the default) -> None, which leaves the judged gate INERT.
"""

from __future__ import annotations

import json
import logging
import urllib.request

logger = logging.getLogger("agent.ttsr_judge_client")

# Fleet judge endpoint (qwen4-35b @ fleet flash_next node) — NOT localhost. Config overrides.
from hermes_cli.fleet_endpoints import FLEET_ENDPOINTS

_DEFAULT_BASE_URL = FLEET_ENDPOINTS["flash_next"]
_DEFAULT_MODEL = "qwen4-35b"
_CLIP_CHARS = 12000
_MAX_TIMEOUT_S = 30.0


def _clip(value: str, n: int = _CLIP_CHARS) -> str:
    """Head/tail clip (pattern borrowed from plugins/supervisor/judge.py)."""
    if len(value) <= n:
        return value
    return value[: n // 2] + f"\n...[{len(value) - n} chars cut]...\n" + value[-n // 2 :]


class LocalJudgeClient:
    """Blocking judge client for an OpenAI-compatible /chat/completions endpoint."""

    def __init__(
        self,
        base_url: str = _DEFAULT_BASE_URL,
        model: str = _DEFAULT_MODEL,
        timeout_s: float = 30.0,
        max_tokens: int = 1024,
    ):
        self._base_url = str(base_url).rstrip("/")
        self._model = model
        self._timeout = min(float(timeout_s), _MAX_TIMEOUT_S)
        self._max_tokens = int(max_tokens)
        self._last_finish_reason = None  # observability: smoke asserts == "stop"

    def __call__(self, prompt: str) -> str:
        """Send the prompt to the judge; return the raw content string.

        Raises RuntimeError on truncation (empty content + finish_reason=length)
        and lets transport/parse errors propagate — both are caught by
        TtsrJudgedGate.check(), which fails open.
        """
        url = self._base_url + "/chat/completions"
        body = {
            "model": self._model,
            "messages": [{"role": "user", "content": _clip(prompt)}],
            "temperature": 0,
            # Reasoning judges spend max_tokens on hidden reasoning before the
            # JSON answer lands in content; the budget must cover both.
            "max_tokens": self._max_tokens,
            "response_format": {"type": "json_object"},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer EMPTY"},
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            data = json.loads(resp.read())
        try:
            ch0 = data["choices"][0]
            content = ch0["message"]["content"] or ""
            finish = ch0.get("finish_reason")
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"judge response malformed: {exc}") from exc
        self._last_finish_reason = finish
        if not content.strip() and finish == "length":
            raise RuntimeError(
                "judge truncated (finish_reason=length, empty content); "
                "raise ttsr.judge.max_tokens"
            )
        return content


def judge_client_from_config():
    """Return a LocalJudgeClient when ttsr.judge.enabled, else None (INERT gate).

    Reads config via load_config_readonly() (cached, no deepcopy). Never mutates
    the returned dict. Any config/import failure degrades to None (INERT), so a
    broken judge config can never break the stop path.
    """
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
    except Exception:  # fail-open: no config -> no judge -> INERT gate
        logger.debug("ttsr.judge: config load failed; gate INERT", exc_info=True)
        return None

    ttsr = cfg.get("ttsr")
    judge_cfg = ttsr.get("judge") if isinstance(ttsr, dict) else None
    if not isinstance(judge_cfg, dict) or not judge_cfg.get("enabled", False):
        return None

    return LocalJudgeClient(
        base_url=judge_cfg.get("base_url", _DEFAULT_BASE_URL),
        model=judge_cfg.get("model", _DEFAULT_MODEL),
        timeout_s=float(judge_cfg.get("timeout_s", 30)),
        max_tokens=int(judge_cfg.get("max_tokens", 1024)),
    )
