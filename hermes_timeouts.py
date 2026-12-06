"""Named timeout constants for Hermes — one place per wire budget, resolved through agent.deadline.

Import-safe, stdlib-only at module level (the ``hermes_constants.py`` pattern): every constant
resolves lazily through :func:`agent.deadline.resolve_timeout` (config ``timeouts:`` section >
legacy ``HERMES_*`` env bridge > default) and every resolved value goes through
:func:`agent.deadline.clamp_timeout`, so oversized values can never reach a platform wait
primitive.

Each :class:`TimeoutSpec` documents one budget and the call-site it replaced; the default is
always the literal that was there before this module existed (zero behavior change — see
``tests/test_hermes_timeouts.py`` value-preservation table). ``env_var`` bridges a constant to
the resolver's legacy env tier where one already exists; new constants ship config-only, never
new ``HERMES_*`` env vars for non-secret config (contribution rubric).

Pattern reference: jcode-provider-anthropic-runtime — ``TRANSPORT_MAX_RETRIES`` /
``TRANSPORT_RETRY_WINDOW`` / ``RETRY_BASE_DELAY_MS`` are named constants with doc comments
explaining the arithmetic; an OAuth preflight carries an explicit 5s timeout on every call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

__all__ = [
    "ALL_SPECS",
    "BROWSER_DISCOVERY",
    "CDP_CALL",
    "EXCHANGE_TOKEN_HTTP",
    "FAST_MODEL_CATALOG",
    "GATEWAY_DISCOVERY",
    "HTTP_CONNECT",
    "KEYCHAIN_MIRROR_WRITE",
    "KEYCHAIN_READ",
    "OAUTH_PREFLIGHT",
    "OAUTH_TOKEN_REFRESH",
    "PROVIDER_READ",
    "SHUTDOWN_GRACE",
    "TOOL_WORKER_FUTURE",
    "WS_CLOSE",
    "WS_OPEN",
    "TimeoutSpec",
    "seconds",
]


@dataclass(frozen=True)
class TimeoutSpec:
    """One named timeout budget.

    ``name`` is the stable identifier (logs, tests); ``default`` is the migrated literal as a
    ``timedelta`` (never a raw float — the Python counterpart of a Rust ``Duration`` constant);
    ``config_key`` is the dotted key under the config ``timeouts:`` section; ``env_var`` is the
    optional legacy env bridge the resolver honours between config and default.
    """

    name: str
    default: timedelta
    env_var: Optional[str]
    config_key: str

    def resolve(self) -> float:
        """Effective seconds: ``timeouts.<config_key>`` > ``env_var`` > ``default``.

        Lazy by design: the config read and the env lookup happen per call, so a config edit
        takes effect without a restart. Resolution never raises — a broken resolver (or a
        missing config section) falls back to ``default``; the resolved value is clamped by
        :func:`agent.deadline.resolve_timeout` / :func:`agent.deadline.clamp_timeout`.
        """
        from agent.deadline import resolve_timeout

        try:
            resolved = resolve_timeout(self.config_key, default=self.default.total_seconds(), env_var=self.env_var)
        except Exception:
            return self.default.total_seconds()
        if resolved is None:
            # clamp_timeout mapped a non-positive/NaN junk value to unbounded; the call-site
            # contract is a bounded budget, so the documented default wins.
            return self.default.total_seconds()
        return resolved


def seconds(spec: TimeoutSpec) -> float:
    """The spec's effective timeout in plain float seconds (convenience for call-sites)."""
    return spec.resolve()


# --- Named budgets -----------------------------------------------------------
# Defaults are the literals these call-sites carried before the migration; the
# value-preservation tests pin them one by one.

#: OAuth token-endpoint preflight (refresh/exchange POSTs). The donor runtime pins an
#: explicit 5s timeout on every OAuth preflight call — no "default by omission".
OAUTH_PREFLIGHT = TimeoutSpec(
    name="oauth_preflight", default=timedelta(seconds=5), env_var="HERMES_OAUTH_PREFLIGHT_TIMEOUT_S",
    config_key="auth.oauth_preflight",
)

#: Anthropic OAuth token refresh POST (the OAuth token endpoint round-trip).
OAUTH_TOKEN_REFRESH = TimeoutSpec(
    name="oauth_token_refresh", default=timedelta(seconds=10), env_var=None,
    config_key="auth.oauth_token_refresh",
)

#: Anthropic OAuth authorization-code exchange POST.
EXCHANGE_TOKEN_HTTP = TimeoutSpec(
    name="exchange_token_http", default=timedelta(seconds=15), env_var=None,
    config_key="auth.exchange_token_http",
)

#: macOS Keychain reads (``security find-generic-password``).
KEYCHAIN_READ = TimeoutSpec(
    name="keychain_read", default=timedelta(seconds=5), env_var=None,
    config_key="auth.keychain_read",
)

#: macOS Keychain mirror writes after a token rotation (best-effort; failure must not
#: fail the rotation itself).
KEYCHAIN_MIRROR_WRITE = TimeoutSpec(
    name="keychain_mirror_write", default=timedelta(seconds=10), env_var=None,
    config_key="auth.keychain_mirror_write",
)

#: Fast-model catalog lookup (best-effort side fetch; a miss degrades gracefully).
FAST_MODEL_CATALOG = TimeoutSpec(
    name="fast_model_catalog", default=timedelta(seconds=3), env_var=None,
    config_key="models.fast_model_catalog",
)

#: Provider client connect phase (TCP + TLS) for LLM API calls.
HTTP_CONNECT = TimeoutSpec(
    name="http_connect", default=timedelta(seconds=10), env_var="HERMES_HTTP_CONNECT_TIMEOUT_S",
    config_key="http.connect",
)

#: Provider client read budget for LLM API calls — long generations legitimately run
#: minutes; 900s is the migrated default.
PROVIDER_READ = TimeoutSpec(
    name="provider_read", default=timedelta(seconds=900), env_var="HERMES_PROVIDER_READ_TIMEOUT_S",
    config_key="http.provider_read",
)

#: DevTools ``/json/version`` liveness probe on a loopback port (a dead port must fail
#: fast so a crashed Chromium does not stall launch).
BROWSER_DISCOVERY = TimeoutSpec(
    name="browser_discovery", default=timedelta(seconds=2), env_var="HERMES_BROWSER_DISCOVERY_TIMEOUT_S",
    config_key="browser.discovery",
)

#: Gateway control-plane endpoint discovery (authority reachability probe).
GATEWAY_DISCOVERY = TimeoutSpec(
    name="gateway_discovery", default=timedelta(seconds=5), env_var="HERMES_GATEWAY_DISCOVERY_TIMEOUT_S",
    config_key="gateway.discovery",
)

#: WebSocket open (handshake) budget.
WS_OPEN = TimeoutSpec(
    name="ws_open", default=timedelta(seconds=10), env_var="HERMES_WS_OPEN_TIMEOUT_S",
    config_key="ws.open",
)

#: WebSocket close handshake budget.
WS_CLOSE = TimeoutSpec(
    name="ws_close", default=timedelta(seconds=5), env_var="HERMES_WS_CLOSE_TIMEOUT_S",
    config_key="ws.close",
)

#: Worker-thread future budget for ``model_tools._run_async`` (a tool coroutine running
#: off the main thread).
TOOL_WORKER_FUTURE = TimeoutSpec(
    name="tool_worker_future", default=timedelta(seconds=300), env_var="HERMES_TOOL_WORKER_FUTURE_TIMEOUT_S",
    config_key="tools.worker_future",
)

#: Raw CDP call default budget (the ``browser_cdp`` tool's ``timeout`` argument default).
CDP_CALL = TimeoutSpec(
    name="cdp_call", default=timedelta(seconds=30), env_var="HERMES_CDP_CALL_TIMEOUT_S",
    config_key="browser.cdp_call",
)

#: Cooperative shutdown grace for spawned subprocesses (``proc.wait`` before kill).
SHUTDOWN_GRACE = TimeoutSpec(
    name="shutdown_grace", default=timedelta(seconds=5), env_var=None,
    config_key="process.shutdown_grace",
)

#: Every spec, for validation/tests. Order is documentation order.
ALL_SPECS: tuple[TimeoutSpec, ...] = (
    OAUTH_PREFLIGHT,
    OAUTH_TOKEN_REFRESH,
    EXCHANGE_TOKEN_HTTP,
    KEYCHAIN_READ,
    KEYCHAIN_MIRROR_WRITE,
    FAST_MODEL_CATALOG,
    HTTP_CONNECT,
    PROVIDER_READ,
    BROWSER_DISCOVERY,
    GATEWAY_DISCOVERY,
    WS_OPEN,
    WS_CLOSE,
    TOOL_WORKER_FUTURE,
    CDP_CALL,
    SHUTDOWN_GRACE,
)
