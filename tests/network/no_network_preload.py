"""No-network preload (agent-fleet recipe #3 port).

Installing this module makes every external network primitive throw inside the
process: socket.connect, create_connection and getaddrinfo for non-local
targets, and AF_INET/AF_INET6 sockets to non-local addresses. Unix sockets and
loopback remain usable (tests need them). Restored by the returned callable.
Turns the local-only rule from declaration into an executable check.
"""
from __future__ import annotations

import socket
from typing import Callable

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


def _local_target(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        try:
            host = host.decode()
        except Exception:
            return False
    return str(host).lower() in _LOCAL_HOSTS


def install() -> Callable[[], None]:
    orig_connect = socket.socket.connect
    orig_create = socket.create_connection
    orig_getaddr = socket.getaddrinfo

    def guarded_connect(self, address, *a, **k):
        if self.family not in (socket.AF_UNIX,) and not _local_target(
                address[0] if isinstance(address, tuple) else None):
            raise OSError("no-network gate: external connect blocked")
        return orig_connect(self, address, *a, **k)

    def guarded_create(address, *a, **k):
        if not _local_target(address[0] if isinstance(address, tuple) else None):
            raise OSError("no-network gate: external create_connection blocked")
        return orig_create(address, *a, **k)

    def guarded_getaddrinfo(host, *a, **k):
        if not _local_target(host):
            raise OSError("no-network gate: external DNS blocked")
        return orig_getaddr(host, *a, **k)

    socket.socket.connect = guarded_connect          # type: ignore[assignment]
    socket.create_connection = guarded_create        # type: ignore[assignment]
    socket.getaddrinfo = guarded_getaddrinfo         # type: ignore[assignment]

    def restore():
        socket.socket.connect = orig_connect         # type: ignore[assignment]
        socket.create_connection = orig_create       # type: ignore[assignment]
        socket.getaddrinfo = orig_getaddr            # type: ignore[assignment]

    return restore