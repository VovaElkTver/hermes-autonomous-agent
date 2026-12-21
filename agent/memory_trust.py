"""Task 9 П2/П5: consolidation trust metadata — computed in code, never from record text.

The level model is ordered in code (П1/П2): ``trusted > user_attested > unknown >
untrusted``. :func:`merge_trust` is the ONLY producer of consolidation metadata: a
merged record's level is the MIN of its inputs' levels, its origins are the lossless
first-seen union, and a signature appears only when EVERY input is validly signed
AND a signer re-signs the merged body. The model can never set level, origin union,
or signature — they are function outputs of the input set, audited per merge (П5).

Import direction: the origin→level table is read from ``agent.memory_provenance``
(task 10b П1); that module imports nothing from here, so there is no cycle.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Optional, Sequence

from agent.memory_provenance import ORIGIN_TRUST_MAP, _ORIGIN_RANK

logger = logging.getLogger("hermes.memory.consolidation")

TRUSTED = "trusted"
USER_ATTESTED = "user_attested"
UNKNOWN = "unknown"
UNTRUSTED = "untrusted"
LEVELS = (TRUSTED, USER_ATTESTED, UNKNOWN, UNTRUSTED)  # most trusted first
_LEVEL_RANK = {lv: i for i, lv in enumerate(LEVELS)}
# _ORIGIN_RANK (imported): a level tie resolves to the least-trusted origin so a
# rendered label never overstates.


@dataclass(frozen=True)
class TrustInput:
    """One input to a consolidation: a record body plus the STRUCTURAL metadata its
    label verified to (origin, writer, signature status, full origins union)."""
    body: str
    origin: str
    created_by: str
    signed: bool = False
    origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergedRecord:
    body: str
    level: str
    origins: tuple[str, ...]
    signed: bool
    sig: Optional[str]
    label_origin: str


def level_of(origin: str, created_by: str, signed: bool) -> str:
    """The trust level of one record — a pure function of its verified metadata.
    The origin dimension reads agent.memory_provenance.ORIGIN_TRUST_MAP (task 10b П1).

    Authority rule (task 9b A): ``by=user`` label text carries NO authority — a
    byte-exact label is forgeable through any file-edit path. Only the signer-verified
    ``user_explicit`` shape (``hermes memory trust promote``) is a structural human
    path; everything else reads its origin's own level.

    Task 9b B: with provenance ON, an entry WITHOUT a valid label
    (``unknown``/``unrecorded`` — legacy, label-stripped, or a demoted forgery) is
    untrusted in every authority decision; removing a label can never raise the
    level. The unknown/untrusted distinction survives in display text only."""
    if origin == "user_explicit":
        return TRUSTED if signed else UNKNOWN  # unsigned user_explicit never parses (8c strips it)
    if origin == "unknown" and created_by == "unrecorded":
        from agent.memory_provenance import enabled  # late import: the test seam patches the module attr
        if enabled():
            return UNTRUSTED
    return ORIGIN_TRUST_MAP[origin]


def min_level(*levels: str) -> str:
    """Minimum trust of the inputs; empty ⇒ unknown (the floor). _LEVEL_RANK is most
    trusted first, so the minimum trust is the MAXIMUM rank."""
    if not levels:
        return UNKNOWN
    return max(levels, key=lambda lv: _LEVEL_RANK[lv])


def union_origins(*lists: Sequence[str]) -> tuple[str, ...]:
    """Lossless first-seen union of the inputs' origins — no duplicates, no drops."""
    seen: dict[str, None] = {}
    for lst in lists:
        for o in lst:
            seen.setdefault(o)
    return tuple(seen)


def merge_trust(inputs: Sequence[TrustInput], *, persona_id: str, merged_body: str,
                source: str,
                signer: Optional[Callable[[str, str, Sequence[str]], str]] = None) -> MergedRecord:
    """П2: consolidation metadata as a function of the input set. Refuses empty input;
    fail-closed: trusted content that cannot be re-signed is not trusted."""
    if not inputs:
        raise ValueError("merge_trust: no inputs")
    levels = [level_of(i.origin, i.created_by, i.signed) for i in inputs]
    level = min_level(*levels)
    origins = union_origins(*[(i.origins or (i.origin,)) for i in inputs])
    best = max(inputs, key=lambda i: (_LEVEL_RANK[level_of(i.origin, i.created_by, i.signed)],
                                      -_ORIGIN_RANK.get(i.origin, 0)))
    all_signed = all(i.signed and i.origin == "user_explicit" for i in inputs)
    sig = None
    if all_signed and signer is not None:
        try:
            sig = signer(persona_id, merged_body, origins)
        except Exception:  # health: allow BLE001 -- signer boundary: a signer failure is a refusal (fail-closed), never a crash
            sig = None
    signed = sig is not None
    if sig is None and level == TRUSTED:
        level = UNKNOWN  # trusted content that cannot be re-signed is not trusted
    _audit(inputs, merged_body, level, source)
    return MergedRecord(body=merged_body, level=level, origins=origins, signed=signed,
                        sig=sig, label_origin=best.origin)


def _audit(inputs: Sequence[TrustInput], merged_body: str, level: str, source: str) -> None:
    """П5: one line per consolidation — input body hashes, result hash, level, source, ts."""
    def h(s): return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]
    logger.info("ts=%s source=%s level=%s inputs=%s result=%s",
                datetime.now(UTC).isoformat(), source, level,
                ",".join(h(i.body) for i in inputs), h(merged_body))