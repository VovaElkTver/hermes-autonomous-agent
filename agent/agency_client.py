"""Task 8d phase 2: agency-layer client stubs (fail-closed by construction).

The agency layer (position, certificate, envelope verification, agency signing)
does not exist yet: nothing on a deployment creates the agency marker, so
``agent.memory_anchor.select_provider`` never reaches ``AgencyAnchor``. These
stubs are the layer's public surface — every call raises
:class:`AgencyNotConfigured` so that any accidental future wiring fails closed
instead of silently degrading. Product code does not call them; the only caller
is ``agent.memory_anchor.AgencyAnchor``, which re-raises the same exception.
"""
from __future__ import annotations

from typing import Any


class AgencyNotConfigured(Exception):
    """The agency layer is not configured on this deployment (design 8d: it is
    always so today). Failing closed means: no position, no certificate, no
    envelope verification, no agency signature — the caller must fall back to
    a lower anchor or refuse."""


def get_position():
    """The agency position id this deployment runs under (later the v2 tuple's
    position_id). Not configured: raises."""
    raise AgencyNotConfigured("agency layer not configured — get_position() is a stub")


def request_certificate():
    """Request a position certificate from the agency. Not configured: raises."""
    raise AgencyNotConfigured("agency layer not configured — request_certificate() is a stub")


def verify_envelope(envelope: Any):
    """Verify an agency-signed envelope. Not configured: raises."""
    raise AgencyNotConfigured("agency layer not configured — verify_envelope() is a stub")


def sign(payload: Any):
    """Sign a payload under the agency's key. Not configured: raises."""
    raise AgencyNotConfigured("agency layer not configured — sign() is a stub")
