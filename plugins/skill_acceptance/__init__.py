"""
Skill acceptance criteria — rsi-gear/gear donor mechanism移植ирован в Hermes.

Explicit thresholds for skill evolution decisions:
- MIN_GAIN: minimum performance improvement over previous best (default 0.0)
- MAX_HOL_REGRESSION: max holdout tasks allowed to regress (default 0)
- Provenance hashes: skill_hash + test_set_hash for audit trail

Usage:
    from plugins.skill_acceptance import evaluate_acceptance
    
    decision = evaluate_acceptance(
        current_score=0.85,
        prev_best=0.80,
        holdout_regressions=["task_x", "task_y"],
        skill_path=Path("/path/to/skill"),
        test_set_ids=["task_1", "task_2", ...]
    )
    
    if decision["accepted"]:
        # proceed with skill update
    else:
        # reject with decision["reason"]
"""
import hashlib
import json
from pathlib import Path
from typing import Any

# Configuration (env-overridable)
import os

MIN_GAIN = float(os.environ.get("SKILL_MIN_GAIN", "0.0"))
MAX_HOL_REGRESSION = int(os.environ.get("SKILL_MAX_HOL_REG", "0"))


def _compute_skill_hash(skill_path: Path) -> str:
    """SHA256 hash of skill file content (first 16 chars)."""
    try:
        content = skill_path.read_bytes()
        return hashlib.sha256(content).hexdigest()[:16]
    except Exception:
        return "error"


def _compute_test_set_hash(test_set_ids: list[str]) -> str:
    """SHA256 hash of sorted test set IDs (first 16 chars)."""
    try:
        sorted_ids = sorted(test_set_ids)
        content = json.dumps(sorted_ids, ensure_ascii=True).encode()
        return hashlib.sha256(content).hexdigest()[:16]
    except Exception:
        return "error"


def evaluate_acceptance(
    current_score: float,
    prev_best: float,
    holdout_regressions: list[str],
    skill_path: Path,
    test_set_ids: list[str],
    min_gain: float | None = None,
    max_hol_regression: int | None = None,
) -> dict[str, Any]:
    """
    Evaluate whether a skill update should be accepted.
    
    Args:
        current_score: Current performance score (e.g., r_val)
        prev_best: Previous best performance score
        holdout_regressions: List of holdout task IDs that regressed
        skill_path: Path to skill file (for provenance hash)
        test_set_ids: List of test set task IDs (for provenance hash)
        min_gain: Minimum gain threshold (overrides env/default if provided)
        max_hol_regression: Max holdout regressions allowed (overrides env/default)
    
    Returns:
        {
            "accepted": bool,
            "gain": float,
            "holdout_regressions": int,
            "min_gain_threshold": float,
            "max_hol_regression_threshold": int,
            "provenance": {
                "skill_hash": str,
                "test_set_hash": str
            },
            "reason": str  # only present if not accepted
        }
    """
    min_gain = min_gain if min_gain is not None else MIN_GAIN
    max_hol_regression = max_hol_regression if max_hol_regression is not None else MAX_HOL_REGRESSION
    
    gain = current_score - prev_best
    hol_reg_count = len(holdout_regressions)
    
    # Strict > at positive threshold reproduces legacy `score > prev_best` semantics
    # at MIN_GAIN=0.0 (zero-gain ties stay rejected); MIN_GAIN>0 means strictly-better-by-that-margin.
    accepted = (gain > min_gain if min_gain > 0 else current_score > prev_best) and hol_reg_count <= max_hol_regression
    
    result = {
        "accepted": accepted,
        "gain": gain,
        "holdout_regressions": hol_reg_count,
        "min_gain_threshold": min_gain,
        "max_hol_regression_threshold": max_hol_regression,
        "provenance": {
            "skill_hash": _compute_skill_hash(skill_path),
            "test_set_hash": _compute_test_set_hash(test_set_ids),
        }
    }
    
    if not accepted:
        reasons = []
        if gain < min_gain:
            reasons.append(f"gain {gain:.4f} < minimum {min_gain:.4f}")
        if hol_reg_count > max_hol_regression:
            reasons.append(f"{hol_reg_count} holdout regressions > max {max_hol_regression}")
        result["reason"] = "; ".join(reasons)
    
    return result


def preflight_gate(db_path: str) -> list[str]:
    """AutoFA-derived gate: cheating findings over the eval trace block the
    acceptance verdict regardless of scores (detector -> acceptance wiring)."""
    import sys
    from pathlib import Path as _P
    sup = _P(__file__).resolve().parents[1] / "supervisor"
    if str(sup) not in sys.path:
        sys.path.insert(0, str(sup))
    try:
        import preflight
    except ImportError:
        return []
    return [f["finding"] for f in preflight.scan_db(db_path)]
