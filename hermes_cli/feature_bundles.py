"""Feature bundles: named groups of config flags flipped together.

``hermes config features <bundle> on|off|status`` — one command activates a
coherent feature surface (e.g. ``steering``) without the user having to know
every flag name. Writes go through :func:`set_config_value` (the same dotted-key
writer as ``hermes config set``), so comment-preserving save semantics,
fail-closed write guards and auto bool-coercion all apply unchanged. Overrides
outside the bundle keys are never touched.

Adding a bundle = one entry in :data:`FEATURE_BUNDLES`. Keys must be known
config paths; unknown/renamed keys fail loudly at flip time instead of silently
writing a dead value.
"""

from __future__ import annotations

from typing import Any, Callable

# Bundle registry: bundle name -> ordered dotted-key -> value-when-"on".
# "off" writes the complement (True <-> False); non-bool entries would need an
# explicit off-value — keep every entry boolean until such a need appears.
FEATURE_BUNDLES: dict[str, dict[str, bool]] = {
    # Steering / system-reminders surface (levels A+B): unified <system-reminder>
    # tag + steering rule registry seams + repeat-failure seed rule.
    "steering": {
        "context_steer.enabled": True,
        "steer_repeat.enabled": True,
        "steering_reminders_enabled": True,
        "steering.enabled": True,
        "steering_empty_result_nudge": True,
        "steering_context_threshold_nudge": True,
    },
}


def bundle_names() -> list[str]:
    return sorted(FEATURE_BUNDLES)


def _resolved_value(key: str, root_cfg: dict[str, Any]) -> Any:
    node: Any = root_cfg
    for segment in key.split("."):
        if not isinstance(node, dict) or segment not in node:
            return None
        node = node[segment]
    return node


def _read_raw_safe() -> dict[str, Any]:
    from hermes_cli.config import read_raw_config

    try:
        return read_raw_config() or {}
    except Exception:
        return {}


def apply_bundle(name: str, turn_on: bool, *, log: Callable[[str], None] | None = None) -> list[tuple[str, bool]]:
    """Flip every key of bundle *name* to *turn_on*; returns the written pairs.

    Idempotent: keys already at the target value are still written (set is cheap and
    `save` semantics keep explicit user intent visible), so re-running ``on`` never
    half-applies after a manual partial edit.
    """
    from hermes_cli.config import set_config_value

    keys = FEATURE_BUNDLES.get(name)
    if keys is None:
        raise KeyError(f"unknown feature bundle: {name!r} (known: {', '.join(bundle_names())})")
    written: list[tuple[str, bool]] = []
    for key in keys:
        set_config_value(key, "true" if turn_on else "false")
        written.append((key, turn_on))
        if log is not None:
            log(f"{'✓' if turn_on else '✗'} {key} = {'true' if turn_on else 'false'}")
    return written


def status_bundle(name: str) -> list[tuple[str, Any]]:
    """Current raw-config value of every bundle key (None = absent)."""
    keys = FEATURE_BUNDLES.get(name)
    if keys is None:
        raise KeyError(f"unknown feature bundle: {name!r} (known: {', '.join(bundle_names())})")
    raw = _read_raw_safe()
    return [(key, _resolved_value(key, raw)) for key in keys]
