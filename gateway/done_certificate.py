"""Done-certificate: machine re-read of the artifacts a final response claims.

2026-11-24 incident contract (LoRA line stopped at step <20, "v1 ckpt
quarantine") and the 2026-11-03 declaration-gate incident share one root
fault: "done" was asserted on narrative, and the claim was not re-read
against the machine. AgentSkeptic/dos-kernel overclaim probes freeze the
other side of the same coin: a "done" verdict is only trustworthy when its
evidence is re-produced, not re-stated.

This gate is the machine layer next to ``gateway/declaration_gate.py``
(which only flags artifact-less declarations in the text). It extracts the
artifacts the final response actually cites and re-reads each one:

- git hashes  -> ``git cat-file -e <hash>^{commit}`` in the configured repo
- absolute paths -> existence check
- ``N/N`` test counts and ``tests/...`` paths -> recorded as cited, NOT
  re-run (re-running a test suite at delivery time is a separate authority)

Verdicts: ``trusted`` (>=1 cited artifact, all re-reads pass),
``not_trusted`` (any re-read failed), ``unknown`` (no checkable artifact
cited). Default OFF; when ON the verdict is appended to the final text,
never blocks, and any error degrades to the unannotated response.

Provenance: AgentSkeptic (jwekavanagh/agentskeptic) done-gate +
dos-kernel overclaim probes; donor audit elie222 sweep item C (01.12).
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Optional

_DEFAULT_REPO_ROOT_ENV = "HERMES_DONE_CERT_REPO"
_GIT_HASH_RE = re.compile(r"\b[0-9a-f]{10,40}\b")
_DECIMAL_RUN_RE = re.compile(r"^\d+$")
_PATH_RE = re.compile(r"(?<![\w/])(/(?:[\w.~-]+/){2,}[\w.~-]+)")
_TEST_COUNT_RE = re.compile(r"\b(\d+)\s*/\s*(\d+)\b")


def enabled() -> bool:
    return os.environ.get("HERMES_DONE_CERTIFICATE", "0").strip().lower() in (
        "1", "true", "yes", "on")


def _repo_root() -> Optional[str]:
    root = os.environ.get(_DEFAULT_REPO_ROOT_ENV)
    if root and os.path.isdir(root):
        return root
    return None


def _git_commit_exists(root: str, h: str) -> Optional[bool]:
    try:
        r = subprocess.run(
            ["git", "-C", root, "cat-file", "-e", f"{h}^{{commit}}"],
            capture_output=True, timeout=3,
        )
        return r.returncode == 0
    except Exception:
        return None


def check_artifacts(response: str) -> dict:
    """Re-read every artifact the response cites. Pure: no network, bounded I/O.

    Returns ``{"verdict", "artifacts": [{kind, value, status}]}`` where status is
    one of verified / failed / unknown.
    """
    artifacts = []
    root = _repo_root()
    seen = set()
    for h in _GIT_HASH_RE.findall(response or ""):
        key = ("git", h)
        if key in seen:
            continue
        seen.add(key)
        if _DECIMAL_RUN_RE.match(h):
            # Pure-decimal 10-40 digit runs (epoch seconds, ids) read as hashes
            # but fail cat-file as noise — never assert a false claim on them.
            artifacts.append({"kind": "git", "value": h, "status": "unknown"})
            continue
        root_ok = None if not root else _git_commit_exists(root, h)
        # In a configured repo a hash that fails ``cat-file`` is a FALSE claim,
        # not an unknown — fabricated hashes are the 03.11 incident shape.
        status = ("verified" if root_ok else "failed" if root_ok is False
                  else "unknown")
        artifacts.append({"kind": "git", "value": h, "status": status})
    for p in _PATH_RE.findall(response or ""):
        key = ("path", p)
        if key in seen:
            continue
        seen.add(key)
        status = "verified" if os.path.lexists(p) else "failed"
        artifacts.append({"kind": "path", "value": p, "status": status})
    for m in _TEST_COUNT_RE.findall(response or ""):
        a, b = m
        if int(b) > 0:  # ignore 1/0 and the like
            artifacts.append({"kind": "test_count", "value": f"{a}/{b}", "status": "unknown"})

    if not artifacts:
        return {"verdict": "unknown", "artifacts": []}
    if any(a["status"] == "failed" for a in artifacts):
        return {"verdict": "not_trusted", "artifacts": artifacts}
    checkable = [a for a in artifacts if a["status"] != "unknown"]
    if checkable:
        return {"verdict": "trusted", "artifacts": artifacts}
    return {"verdict": "unknown", "artifacts": artifacts}


_MARKER = "📜 done-certificate: {verdict} — {detail}"


def annotate(response: str) -> str:
    """Append the certificate block when enabled; never raises, never blocks."""
    if not enabled() or not response:
        return response
    try:
        cert = check_artifacts(response)
    except Exception:
        return response
    if not cert["artifacts"]:
        return response
    detail = " ".join(
        {"verified": "✓", "failed": "✗", "unknown": "?"}[a["status"]]
        + (a["value"][:24] if a["kind"] != "test_count" else a["value"])
        for a in cert["artifacts"][:8]
    )
    return f"{response}\n\n{_MARKER.format(verdict=cert['verdict'], detail=detail)}"


__all__ = ["enabled", "check_artifacts", "annotate"]
