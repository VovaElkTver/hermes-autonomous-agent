"""Durable platform send (plan PR3 send_message channel; TZ I4 acceptance:
a restart between enqueue and send loses nothing).

Under the flag ``controller.effect_send.enabled`` (default OFF → byte-identical
behavior), send_message_tool's final _send_to_platform call is replaced by an
effect row: a crash between enqueue and send loses nothing, and the pump
replays the send with retry/backoff for free.

Credentials never enter the row — the handler re-resolves the platform config
at delivery time and re-runs the SAME send primitive (no duplicated send
logic). Relay authorization is re-checked at delivery (fail-closed; config may
have changed since enqueue).
"""
import hashlib
import json

FLAG_SECTION = "effect_send"


def effect_send_enabled() -> bool:
    """Feature flag ``controller.effect_send.enabled`` (default ON, owner 14.12)."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return bool((cfg.get("controller") or {}).get(FLAG_SECTION, {}).get("enabled", True))  # owner 14.12: default ON
    except Exception:
        return False


def send_key(payload: dict) -> str:
    """Stable coalescing key over the FULL intent (omp-review-v2 Q3a: hashing
    only target+text let a second pending send with different mentions/
    force_document/args overwrite the first — two intents, one row)."""
    h = hashlib.sha1()
    h.update(json.dumps(payload, sort_keys=True, default=str).encode())
    return f"send:{h.hexdigest()[:16]}"


def enqueue_send(conn, platform_name, chat_id, thread_id, text,
                 media_files=None, force_document=False, mentions=None,
                 args=None) -> str:
    """Record the send as a durable effect row. Returns the effect key.
    Producer-side: pure writer — no send, no config resolution, no secrets."""
    from controller.effects import Effects
    payload = {"platform": platform_name, "chat_id": chat_id,
               "thread_id": thread_id or "", "text": text,
               "media_files": list(media_files or []),
               "force_document": bool(force_document),
               "mentions": (list(mentions) if isinstance(mentions, list)
                            else ([mentions] if mentions else None))}
    if args is not None:
        payload["args"] = args  # plugin send_message_handler needs the typed request
    key = send_key(payload)
    Effects(conn).enqueue("platform_send", key, payload)
    conn.commit()  # Effects.enqueue is write-only; the caller commits
    return key


def handle_send(conn):
    """Handler factory for live_ports: replay one platform_send row.
    Returns True on delivery (row consumed by the pump), raises on failure
    (effect queue retries with backoff)."""
    def _run(payload: dict, key: str) -> bool:
        from gateway.config import load_gateway_config
        from model_tools import _run_async
        from tools.send_message_tool import (_resolve_platform_config,
                                             _send_to_platform,
                                             _authorize_relay_target,
                                             _mirror_sent_message)
        platform_name = payload["platform"]
        config = load_gateway_config()
        platform, pconfig, entry, err = _resolve_platform_config(platform_name, config)
        if err:
            raise RuntimeError(err)  # config broken now → retry with backoff
        denial = _authorize_relay_target(platform_name, payload["chat_id"],
                                         payload.get("thread_id") or None,
                                         native_token=getattr(pconfig, "token", None))
        if denial:
            raise RuntimeError(str(denial))
        handler_args = {}
        if payload.get("mentions") and entry is not None \
                and entry.standalone_send is not None and entry.standalone_send.mentions:
            handler_args["mentions"] = payload["mentions"]
        if payload.get("args") is not None and entry is not None \
                and entry.send_message_handler is not None:
            handler_args["args"] = payload["args"]
        result = _run_async(_send_to_platform(platform, pconfig, payload["chat_id"],
                                              payload["text"],
                                              thread_id=payload.get("thread_id") or None,
                                              media_files=payload.get("media_files") or [],
                                              force_document=payload.get("force_document", False),
                                              **handler_args))
        if isinstance(result, dict) and result.get("success"):
            try:
                _mirror_sent_message(platform_name, payload["chat_id"],
                                     payload["text"], payload.get("thread_id") or None)
            except Exception:
                pass  # mirror is best-effort; the send itself succeeded
            return True
        raise RuntimeError((result or {}).get("error", "send failed")
                           if isinstance(result, dict) else "send failed")
    return _run