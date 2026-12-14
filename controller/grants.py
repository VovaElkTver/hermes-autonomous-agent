"""Grant-request containment (TZ deny→grant, mechanism B; plan-v1 PR2).

``desired`` is ALWAYS a scope-row (a path string) — never a glob, never an opaque
alias (Вл 13.12 23:51). Containment-lite: decidable without a prover — subset /
superset / overlap via ``os.path.commonpath``, plus prefix flags for the
credential/wildcard class. Inconclusive → fail-closed (human), never auto-approve;
a flagged path never auto-approves even when otherwise clean (Вл review rtx5090,
I2 fail-closed).
"""
from __future__ import annotations

import os
from pathlib import Path

#: Path parts that never auto-approve (credential/wildcard class, Вл I2).
FORBIDDEN_PARTS = {".hermes", ".ssh", "credentials", "tokens", "secrets", "hermes"}
FORBIDDEN_PREFIXES = ("credential", "token", "secret")

IN, OUT, INCONCLUSIVE = "IN", "OUT", "INCONCLUSIVE"

#: Approval-window policy for a grant row: a timeout is NOT a refusal (Вл доктрина —
#: блокировка по таймауту ≠ отказ); expiry is fixed as an explicit decision.
TTL_POLICY = "eternal-until-decision"


def grant_request_enabled() -> bool:
    """Feature flag ``controller.grant_request.enabled`` (default OFF)."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return bool((cfg.get("controller") or {}).get("grant_request", {}).get("enabled", False))
    except Exception:
        return False


def is_glob(scope: str) -> bool:
    return any(ch in (scope or "") for ch in "*?[")


def has_forbidden_prefix(path: str) -> bool:
    try:
        parts = Path(path).parts
    except Exception:
        return False
    for p in parts:
        pl = p.lower()
        if pl in FORBIDDEN_PARTS or pl.startswith(FORBIDDEN_PREFIXES):
            return True
    return False


def classify(desired: str, enabled_scopes) -> dict:
    """Containment verdict for a grant request.

    IN     — desired is inside an already-enabled scope (no grant needed);
    OUT    — widening or brand-new scope (human decision);
    INCONCLUSIVE — undecidable (glob / relative / partial overlap) → fail-closed.

    ``auto_approve_forbidden`` is True for the credential/wildcard class REGARDLESS
    of the verdict: a flagged path never auto-approves, even when otherwise clean.
    """
    d = (desired or "").strip()
    if not d:
        return {"verdict": INCONCLUSIVE, "auto_approve_forbidden": True,
                "reason": "empty desired scope"}
    if is_glob(d):
        return {"verdict": INCONCLUSIVE, "auto_approve_forbidden": True,
                "reason": "glob in desired scope — contract forbids globs (scope-row only)"}
    if not os.path.isabs(d):
        return {"verdict": INCONCLUSIVE, "auto_approve_forbidden": True,
                "reason": "relative desired scope — not a scope-row"}
    forbidden = has_forbidden_prefix(d)
    enabled = [s for s in (enabled_scopes or []) if s]

    # pass 1: already contained → IN (cp == s means s is an ancestor of d)
    for s in enabled:
        try:
            cp = os.path.commonpath([d, s])
        except ValueError:
            continue  # different drives — no relation
        if cp == s:
            return {"verdict": IN, "auto_approve_forbidden": forbidden,
                    "reason": f"desired is inside enabled scope {s}"}

    # pass 2: relation to the closest enabled scope (cp == d means s ⊆ d → widening;
    # a common prefix of only the filesystem root is no relation at all)
    subsets = overlaps = False
    for s in enabled:
        try:
            cp = os.path.commonpath([d, s])
        except ValueError:
            continue
        if cp == d:
            subsets = True
        elif cp != os.path.sep:
            overlaps = True  # genuine partial overlap → undecidable
    if subsets:
        return {"verdict": OUT, "auto_approve_forbidden": forbidden,
                "reason": "widening: an enabled scope is a subset of desired"}
    if overlaps:
        return {"verdict": INCONCLUSIVE, "auto_approve_forbidden": forbidden,
                "reason": "partial overlap with an enabled scope — fail-closed"}
    return {"verdict": OUT, "auto_approve_forbidden": forbidden,
            "reason": "new scope — no enabled scope covers or contains it"}