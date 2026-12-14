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
    """Feature flag ``controller.grant_request.enabled`` (default ON, owner 14.12)."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return bool((cfg.get("controller") or {}).get("grant_request", {}).get("enabled", True))  # owner 14.12: default ON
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


# --------------------------------------------------------------------------
# Consumer side (plan-v1 PR2 items 2.3/2.4): card render, outbox publish,
# decision apply. The card rides the EXISTING delivery channel (outbox →
# default_deliver); the decision is a dedicated tool with the actor guard.
# --------------------------------------------------------------------------

def render_grant_card(payload: dict, key: str) -> str:
    """The approval card text: every contract field + the decision protocol.
    Pure — no I/O, testable byte-for-byte."""
    c = payload.get("containment") or {}
    lines = [
        "[grant-request] заявка на грант scope",
        f"  key: {key}",
        f"  desired: {payload.get('desired', '')}",
        f"  intent: {payload.get('intent', '') or '—'}",
        f"  containment: {c.get('verdict', '?')} — {c.get('reason', '')}",
        f"  auto_approve_forbidden: {bool(c.get('auto_approve_forbidden'))}",
        f"  ttl_policy: {payload.get('ttl_policy', TTL_POLICY)}",
        "  правило: одобряет не инициатор (инициатор не может выбрать свою заявку);",
        "  таймаут ≠ отказ — заявка остаётся в очереди,",
        "  решение: ctl_grant_decide(key, approve, actor).",
    ]
    if payload.get("operations"):
        lines.append(f"  operations: {payload['operations']}")
    return "\n".join(lines)


def publish_card(conn, payload: dict, key: str) -> bool:
    """Publish the grant card through the configured chat target via the outbox
    (durable receipt + coalescing). No target configured → silence is correct
    (the audit event already holds the truth). Returns whether queued."""
    try:
        from controller import live_ports as _lp
        target = _lp.alert_target_from_cfg()
        if not target:
            return False
        text = render_grant_card(payload, key)
        _effects, outbox = _lp.build(conn, _lp.default_deliver(target))
        ok = outbox.send(f"grant-card-{key}", text, conv_key=f"target:{target}",
                         kind="grant_card")
        # Outbox.send is write-only: commit the receipt, and don't leak an open
        # write transaction (omp-review-v2 Q2: uncommitted INSERT rolls back on
        # GC → the card never reaches the human).
        conn.commit()
        conn.close()
        return ok
    except Exception:
        return False  # card delivery must never break the request receipt


def _configured_approvers():
    """Explicit human approver list (approvals.approvers). "*" is excluded — it
    identifies no human, so it can never authorize a grant decision (fail-closed
    per omp-review-v2 Q2). Empty/absent → no verified authority → all refused."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        raw = (cfg.get("approvals") or {}).get("approvers") or []
        if isinstance(raw, str):
            raw = [raw]
        return [str(a).strip() for a in raw
                if str(a).strip() and str(a).strip() != "*"]
    except Exception:
        return []


def apply_decision(conn, key: str, approve: bool, actor: str) -> dict:
    """Apply a grant decision: actor guard → set_permission (epoch bump) →
    decision audit event. Fail-closed: actor must be a configured approver
    (approvals.approvers, explicit list) and must not be the requester
    (одобряет не инициатор); unknown requester / missing event → refusal."""
    from controller import model as _m
    actor = (actor or "").strip()
    if not actor:
        return {"ok": False, "error": "actor is required"}
    approvers = _configured_approvers()
    if not approvers or actor not in approvers:
        return {"ok": False,
                "error": "actor is not a configured approver (approvals.approvers) "
                         "— fail-closed"}
    ev = _find_event_by_key(conn, key) if _has_event_table(conn) else None
    if ev is None:
        return {"ok": False, "error": f"no grant_request event for key {key!r}"}
    import json as _json
    try:
        payload = _json.loads(ev["payload"] or "{}")
    except Exception:
        payload = {}
    requester = str(payload.get("requester") or "")
    if not requester:
        return {"ok": False, "error": "requester unknown — decision fail-closed"}
    if actor == requester:
        return {"ok": False,
                "error": "одобряет не инициатор — инициатор не может выбрать свою заявку"}
    # already-decided guard: a later decision on the same key is not silent
    already = conn.execute(
        "SELECT 1 FROM ctl_event WHERE kind='grant_decision' AND idempotency_key LIKE ?",
        (f"decide:{key}:%",)).fetchone() if _has_event_table(conn) else None
    if already:
        return {"ok": False, "error": f"grant {key!r} already decided"}
    desired = str(payload.get("desired") or "")
    if not desired:
        return {"ok": False, "error": "event payload has no desired scope"}
    # Closed-world grant source (model.set_permission, §45): a human decision is
    # "user-command"; the actor identity lives in the grant_decision audit event,
    # NOT in granted_via. Refuse does not touch the permission row at all — the
    # request stays pending (timeout ≠ refusal), the epoch is untouched.
    if approve:
        _m.set_permission(conn, desired, enabled=True, granted_via="user-command")
    epoch = _m.get_permission(conn, desired)["execution_epoch"]
    _m.emit(conn, kind="grant_decision", origin="user",
            payload={"key": key, "desired": desired, "approve": bool(approve),
                     "actor": actor},
            idempotency_key=f"decide:{key}:{actor}:{int(bool(approve))}")
    conn.commit()
    return {"ok": True, "status": "approved" if approve else "refused",
            "desired": desired, "epoch": epoch, "actor": actor}


def _has_event_table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ctl_event'").fetchone() is not None


def _find_event_by_key(conn, key: str):
    import json as _json
    for row in conn.execute(
            "SELECT payload, idempotency_key FROM ctl_event WHERE kind='grant_request' "
            "ORDER BY ts DESC LIMIT 20").fetchall():
        if (row["idempotency_key"] or "") == key:
            return row
    return None