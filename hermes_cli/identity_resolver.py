"""Transport-name → position_id resolver for agent-to-agent envelopes.

Canonical identity for inter-agent exchange is the **position_id**.
Transport names (Matrix localpart, A2A agent name, MQ subject, origin_json
sender, etc.) are *bindings* in a registry and are resolved through this
module — they never silently substitute for the canonical id.

An unregistered transport resolves to the explicit literal
``"unregistered"``, never to a quiet ``"hermes"``.

Lineage / generation (30 Nov 2026): a position is occupied over time by
successive *generations* of the running agent (a mass code update is a
generational change).  A generation marker travels with a binding
(``Binding.generation``), an envelope line (optional 8th field ``gen``),
and the instance config (``identity.generation``).  ``0``/absent means
"no marker" (legacy).  The lineage rule in :func:`lineage_status`: an id
of the SAME position whose marker does not match the current one is the
same lineage ("ancient"), never foreign — consumers must not answer
"this is not me"; they verify such records without absolute trust, the way
an adult treats a childhood memory.

See ``docs/envelope-spec.md`` for the full wire format.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "LINEAGE_ANCIENT",
    "LINEAGE_CURRENT",
    "LINEAGE_FOREIGN",
    "LINEAGE_UNREGISTERED",
    "UNREGISTERED",
    "VALID_KINDS",
    "Binding",
    "IdentityResolver",
    "append_event",
    "format_envelope",
    "lineage_note",
    "lineage_status",
    "parse_envelope",
]

#: Returned when a transport name has no registry binding.
UNREGISTERED: str = "unregistered"

#: Allowed values for the ``kind`` field in the envelope.
VALID_KINDS: tuple[str, ...] = (
    "информирование",
    "консультация",
    "просьба",
    "принятие",
    "согласование",
    "проверка",
    "возражение",
    "передача",
    "эскалация",
    "улучшение",
)


def _coerce_generation(value: Any) -> int:
    """Registry/envelope generation marker to a non-negative int.

    Missing / ``-`` / malformed → ``0`` (no marker).  Negative → ``0``.
    """
    if value in (None, "", "-"):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0

#: ``lineage_status`` outcomes.
LINEAGE_CURRENT = "current"        # same position, generation marker matches
LINEAGE_ANCIENT = "ancient"        # same lineage, older/different generation — verify, don't reject
LINEAGE_FOREIGN = "foreign"        # a different position altogether
LINEAGE_UNREGISTERED = "unregistered"  # the id has no registry binding


@dataclass(frozen=True)
class Binding:
    """A single transport → position mapping.

    ``generation`` is the generation marker of the occupant recorded in
    the registry: a positive int after a generational change, ``0`` when
    the row predates the marker (legacy) or the occupant never set one.
    """

    transport: str
    position_id: str
    host: str = ""
    path: str = ""
    notes: str = ""
    generation: int = 0


class IdentityResolver:
    """Resolve transport names to canonical position ids.

    Usage::

        resolver = IdentityResolver.from_registry("registry.json")
        pid = resolver.resolve("matrix:@alice:mx.elk.mobi")
        # → "agent-alice-001"  or  "unregistered"
    """

    def __init__(self, bindings: Optional[dict[str, Binding]] = None) -> None:
        self._bindings: dict[str, Binding] = dict(bindings or {})

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def from_registry(cls, path: str | Path) -> IdentityResolver:
        """Load bindings from a JSON registry file.

        Expected schema::

            {
              "bindings": [
                {"transport": "matrix:@alice:mx.elk.mobi",
                 "position_id": "agent-alice-001",
                 "host": "10.0.0.2", "path": "/srv/agents/alice",
                 "generation": 2},
                ...
              ]
            }

        ``generation`` is optional; a missing/malformed value is ``0``
        (no marker = legacy).  Missing file or malformed JSON → empty
        resolver (all unregistered).
        """
        try:
            raw = Path(path).read_text(encoding="utf-8-sig")
            data: dict[str, Any] = json.loads(raw)
        except (OSError, json.JSONDecodeError):
            return cls()

        out: dict[str, Binding] = {}
        for row in data.get("bindings", []):
            transport = str(row.get("transport") or "").strip()
            position_id = str(row.get("position_id") or "").strip()
            if not transport or not position_id:
                continue
            out[transport] = Binding(
                transport=transport,
                position_id=position_id,
                host=str(row.get("host") or ""),
                path=str(row.get("path") or ""),
                notes=str(row.get("notes") or ""),
                generation=_coerce_generation(row.get("generation")),
            )
        return cls(out)

    @classmethod
    def from_dict(cls, bindings: dict[str, Binding]) -> IdentityResolver:
        """Create from an in-memory mapping (useful in tests)."""
        return cls(bindings)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def register(
        self,
        transport: str,
        position_id: str,
        *,
        host: str = "",
        path: str = "",
        notes: str = "",
        generation: int = 0,
    ) -> None:
        """Add or update a binding.  ``generation`` is the generation marker
        of the current occupant (``0`` = no marker / legacy)."""
        if not transport.strip() or not position_id.strip():
            raise ValueError("transport and position_id must be non-empty")
        self._bindings[transport.strip()] = Binding(
            transport=transport.strip(),
            position_id=position_id.strip(),
            host=host,
            path=path,
            notes=notes,
            generation=_coerce_generation(generation),
        )

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def resolve(self, transport: str) -> str:
        """Return the position_id for *transport*, or ``UNREGISTERED``."""
        binding = self._bindings.get(str(transport or "").strip())
        if binding is None:
            return UNREGISTERED
        return binding.position_id

    def is_registered(self, transport: str) -> bool:
        """Return ``True`` when *transport* has a binding."""
        return str(transport or "").strip() in self._bindings

    def binding(self, transport: str) -> Optional[Binding]:
        """Return the full Binding or ``None``."""
        return self._bindings.get(str(transport or "").strip())

    def resolve_generation(self, transport: str) -> int:
        """Return the generation marker of *transport*'s binding.

        ``0`` when the transport is unregistered or its row carries no
        marker (legacy rows predate the generation concept) — an
        absent marker is a marker of its own: "no marker" means the
        record is *ancient*, not foreign.
        """
        binding = self._bindings.get(str(transport or "").strip())
        return 0 if binding is None else binding.generation

    @property
    def bindings(self) -> dict[str, Binding]:
        """Read-only view of all bindings."""
        return dict(self._bindings)

    def __len__(self) -> int:
        return len(self._bindings)

    def __contains__(self, transport: str) -> bool:
        return str(transport or "").strip() in self._bindings


# ----------------------------------------------------------------------
# Envelope formatting
# ----------------------------------------------------------------------

def _iso(ts: Any) -> str:
    """Normalise a timestamp to an ISO-8601 string."""
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return ts.isoformat()
    if ts is None:
        return datetime.now(UTC).isoformat()
    return str(ts)


def format_envelope(
    *,
    ts: Any = None,
    from_id: str,
    to_id: str,
    about: str,
    kind: str,
    msg_id: Optional[str] = None,
    transport: str = "direct",
    correlation_id: Optional[str] = None,
    generation: Optional[int] = None,
) -> str:
    """Format a single inter-agent event line.

    Layout (pipe-delimited, 7 core fields + optional 8th)::

        ts | from_id -> to_id | about=<subject> | kind=<kind> | msg_id | transport | correlation_id [ | gen=<N|->]

    ``correlation_id`` is ``-`` when omitted.
    ``kind`` must be one of :data:`VALID_KINDS`.

    ``generation`` is optional (lineage marker, 30 Nov 2026):

    - ``None`` (default) — legacy 7-field line with NO marker; a reader
      treats it as *ancient* (the line predates the marker, or the
      writer did not know its generation).
    - a non-negative int — emits the 8th field; ``0`` renders as
      ``gen=-`` (marker-aware writer, unknown/legacy marker).
    """
    if kind not in VALID_KINDS:
        raise ValueError(f"kind {kind!r} not in VALID_KINDS")
    mid = msg_id or str(uuid.uuid4())
    corr = correlation_id or "-"
    line = (
        f"{_iso(ts)} | {from_id} -> {to_id}"
        f" | about={about}"
        f" | kind={kind}"
        f" | {mid}"
        f" | {transport}"
        f" | {corr}"
    )
    if generation is not None:
        gen = _coerce_generation(generation)
        line += f" | gen={'-' if gen == 0 else str(gen)}"
    return line


def parse_envelope(line: str) -> dict[str, Any]:
    """Parse one envelope line into its fields.

    Accepts both the legacy 7-field layout and the 8-field layout with
    a ``gen`` tail.  Returns::

        {"ts", "from_id", "to_id", "about", "kind", "msg_id",
         "transport", "correlation_id", "generation"}

    ``generation`` is ``0`` when the marker is absent (7-field line) or
    ``gen=-``; this is the "no marker = ancient" signal, never an error.
    Raises ``ValueError`` on a line with an invalid field count or a
    malformed ``gen`` value — identity is read from the wire, never
    guessed.
    """
    text = str(line).strip()
    parts = [p.strip() for p in text.split(" | ")]
    if len(parts) == 7:
        fields, gen_text = parts, None
    elif len(parts) == 8:
        fields, gen_text = parts[:7], parts[7]
    else:
        raise ValueError(
            f"envelope line has {len(parts)} fields; expected 7 (legacy) or 8 (with gen)"
        )
    ts, direction, about_f, kind_f, msg_id, transport, corr = fields
    if " -> " not in direction:
        raise ValueError(f"malformed direction field: {direction!r}")
    from_id, to_id = direction.split(" -> ", 1)
    if not about_f.startswith("about="):
        raise ValueError(f"malformed about field: {about_f!r}")
    if not kind_f.startswith("kind="):
        raise ValueError(f"malformed kind field: {kind_f!r}")
    generation = 0
    if gen_text is not None:
        if gen_text == "-":
            generation = 0
        elif gen_text.startswith("gen="):
            generation = _coerce_generation(gen_text.split("=", 1)[1])
        else:
            raise ValueError(f"malformed gen field: {gen_text!r}")
    return {
        "ts": ts,
        "from_id": from_id,
        "to_id": to_id,
        "about": about_f.split("=", 1)[1],
        "kind": kind_f.split("=", 1)[1],
        "msg_id": msg_id,
        "transport": transport,
        "correlation_id": corr,
        "generation": generation,
    }


# ----------------------------------------------------------------------
# Lineage / generation semantics (30 Nov 2026, Architect directive)
# ----------------------------------------------------------------------

#: Model-visible guidance per lineage status.  Consumers project these
#: notes into agent context (log projection, sidecar notes) so the model
#: narrates against the rule instead of inventing "this is not me".
_LINEAGE_NOTES: dict[str, str] = {
    LINEAGE_CURRENT: (
        "Same position, matching generation marker: this is the current self. "
        "Normal trust still applies — verify facts before acting."
    ),
    LINEAGE_ANCIENT: (
        "Same lineage, earlier or different generation (an id of this position "
        "without a matching generation marker is ANCESTRAL, not foreign). "
        "This is the same agent at an older development level — treat the record "
        "as a memory: the same person, less developed; do NOT answer 'this is "
        "not me', verify it before relying on it, without absolute trust."
    ),
    LINEAGE_FOREIGN: (
        "A different position: a different agent/occupant. Treat its records as "
        "external, not as your own past."
    ),
    LINEAGE_UNREGISTERED: (
        "No registry binding for this id: unknown origin. Do not assume "
        "lineage membership — verify or reject."
    ),
}


def lineage_status(
    seen_position: str,
    seen_generation: int,
    self_position: str,
    self_generation: int,
) -> str:
    """Classify a seen position id against the current self.

    Implements the lineage rule: a seen id of the SAME position whose
    generation marker does not match the self's is *ancient* (same
    lineage, "ancient"), never foreign.  An id without a generation
    marker is the lineage's own but ancient — the agent's childhood
    memory, not a stranger.

    Matrix (``seen_generation`` × ``self_generation``, same position):

    - ``0 × 0``  → ``current``: both unmarked; no marker to compare,
      so there is no evidence of age — not a basis for "ancient".
    - equal ``≥1`` → ``current``: markers match.
    - seen ``0`` × self ``≥1`` → ``ancient``: the record predates the
      self's marked generation (the exact "id без признака поколения").
    - seen ``≥1`` × self ``0`` → ``ancient``: the self is legacy/unmarked
      and cannot verify a marked marker — reduced trust, same lineage.
    - differing markers ``≥1`` → ``ancient``: a previous generation of
      the same occupant.

    Different positions → ``foreign``.  Either side
    :data:`UNREGISTERED` → ``unregistered``.
    """
    seen = str(seen_position or "").strip()
    selfp = str(self_position or "").strip()
    seen_g = _coerce_generation(seen_generation)
    self_g = _coerce_generation(self_generation)
    if not seen or not selfp or seen == UNREGISTERED or selfp == UNREGISTERED:
        return LINEAGE_UNREGISTERED
    if seen != selfp:
        return LINEAGE_FOREIGN
    if seen_g == self_g:
        return LINEAGE_CURRENT  # includes the 0 × 0 (both unmarked) case
    return LINEAGE_ANCIENT


def lineage_note(status: str) -> str:
    """Model-visible guidance for a :func:`lineage_status` outcome.

    Unknown statuses fall back to the unregistered note (never trust,
    never invent lineage).
    """
    return _LINEAGE_NOTES.get(str(status), _LINEAGE_NOTES[LINEAGE_UNREGISTERED])


def append_event(
    path: str | Path,
    line: str,
) -> Path:
    """Append one envelope line to *path*, creating parent dirs as needed."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return p
