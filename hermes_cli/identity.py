"""Instance identity: identity.name / identity.id / identity.generation in config.yaml.

A HERMES_HOME *instance* is the concrete running agent behind one home
directory.  Its identity is three config keys:

- ``identity.name`` — external label of the instance (a slug).  Default
  ``"hermes"`` means "unset" so legacy consumers keep their hardcoded
  strings.  Must match ``^[a-z0-9][a-z0-9._-]{0,30}[a-z0-9]$`` (1-32 chars).
- ``identity.id``   — optional stable instance identifier used by the
  registry (``identity_resolver``) for transport-name → position binding.
- ``identity.generation`` — optional positive int marking the current
  *generation* of the instance at its position.  ``0`` / absent means
  "no marker" (legacy / pre-generation era).  Bumped by one on a
  generational change of the running agent (a mass code update that the
  owner treats as a new generation, 30 Nov 2026).

  Lineage rule (Architect directive, 30 Nov 2026): an id of the SAME
  position without a matching generation marker is the *same lineage*
  ("ancient"), never a foreign agent.  An agent meeting its own id from a
  previous generation must not answer "this is not me"; it treats that
  information as a memory — same person, older development level — and
  verifies it before relying on it, without absolute trust.

Paths are NOT derived from these values.  ``HERMES_HOME=~/.hermes-<label>``
remains a *convention*, not an identity (Architect decision, 20 Oct 2025).
"""

from __future__ import annotations

import re

__all__ = [
    "DEFAULT_INSTANCE_NAME",
    "identity_generation",
    "identity_id",
    "identity_name",
    "instance_label",
    "validate_instance_slug",
]

DEFAULT_INSTANCE_NAME: str = "hermes"

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,30}[a-z0-9])?$")


def validate_instance_slug(value: str) -> bool:
    """Return ``True`` when *value* is a valid instance-name slug."""
    return bool(_SLUG_RE.match(str(value or "")))


def _identity_block() -> dict:
    """Return the ``identity`` dict from the active profile config.

    Returns an empty dict on any failure so callers fall back to defaults.
    """
    try:
        from hermes_cli.config import load_config_readonly  # noqa: WPS433

        cfg = load_config_readonly() or {}
    except Exception:
        return {}
    block = cfg.get("identity")
    return block if isinstance(block, dict) else {}


def identity_name() -> str:
    """Return the configured ``identity.name``, defaulting to ``"hermes"``."""
    name = str(_identity_block().get("name") or "").strip()
    return name or DEFAULT_INSTANCE_NAME


def instance_label() -> str | None:
    """Return the configured name, or ``None`` when unset / default.

    Consumers that must NOT change behaviour when identity is left at the
    default use this: ``instance_label() or "<legacy default>"``.
    """
    name = str(_identity_block().get("name") or "").strip()
    if not name or name == DEFAULT_INSTANCE_NAME:
        return None
    return name


def identity_id() -> str | None:
    """Return ``identity.id`` or ``None``."""
    ident = str(_identity_block().get("id") or "").strip()
    return ident or None


def identity_generation() -> int:
    """Return ``identity.generation`` as a non-negative int.

    ``0`` means "no generation marker" (legacy install / pre-generation
    era — treat records from this state as *ancient*, not foreign).
    Malformed values are clamped to ``0`` rather than raising: identity
    helpers must never take a consumer down (same contract as
    ``_identity_block``).
    """
    raw = _identity_block().get("generation")
    if raw in (None, ""):
        seed = 0
    else:
        try:
            seed = max(0, int(raw))
        except (TypeError, ValueError):
            seed = 0
    # Genome doctrine (Architect, 20 Dec 2026): the deployed code itself
    # determines the generation at boot time; the config value is only a
    # first-boot seed.  Any failure here degrades to the config seed.
    try:
        from hermes_cli.genome import boot_generation  # noqa: WPS433

        return boot_generation(seed)
    except Exception:
        return seed


def node_identity() -> str:
    """Canonical short label for THIS node in graph/recall lineage (Вл 13.12).

    Precedence: ``identity.id`` (short name, e.g. ``rtx5090``) → a non-default
    ``identity.name`` → short hostname. Used as the writer-side identity label
    on conversation-graph messages so readers can separate «своё» from «не моё
    → под сомнение». Never raises (same contract as the helpers above).
    """
    try:
        ident = identity_id()
        if ident:
            return ident
        name = identity_name()
        if name and name != "hermes":
            return name
    except Exception:
        pass
    import socket
    return socket.gethostname().split(".")[0] or "hermes"
