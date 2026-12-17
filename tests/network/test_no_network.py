"""No-network gate: external primitives throw even inside catch; local stays usable."""
import http.client
import socket
import urllib.request

import pytest


def test_external_https_connect_throws_inside_catch():
    with pytest.raises(OSError):
        try:
            http.client.HTTPSConnection("example.org", 443).connect()
        except OSError:
            raise


def test_external_urlopen_throws():
    with pytest.raises(OSError):
        urllib.request.urlopen("http://example.org", timeout=1)


def test_external_create_connection_throws():
    with pytest.raises(OSError):
        socket.create_connection(("example.org", 80), timeout=1)


def test_external_dns_throws():
    with pytest.raises(OSError):
        socket.getaddrinfo("example.org", 443)


def test_loopback_tcp_still_works():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    cli = socket.create_connection(("127.0.0.1", port), timeout=2)
    cli.close()
    srv.close()


def test_unix_socket_still_works(tmp_path):
    p = tmp_path / "s.sock"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(p))
    srv.listen(1)
    cli = socket.socket(socket.AF_UNIX)
    cli.connect(str(p))
    cli.close()
    srv.close()