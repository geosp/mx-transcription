"""Address guard tests: literal IPs, schemes and live refusal."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mx_fetcher_yt_dlp.guard import (
    RefusedAddressError,
    check_host,
    install_guard,
    is_refused,
)

REFUSED = [
    "127.0.0.1",
    "127.1.2.3",
    "::1",
    "10.0.0.5",
    "172.16.9.9",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "100.127.255.255",
    "224.0.0.1",
    "239.10.9.8",
    "240.0.0.1",
    "0.0.0.0",
    "fe80::1",
    "fc00::1",
    "ff02::1",
]
ALLOWED = ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "1.1.1.1"]


@pytest.mark.parametrize("addr", REFUSED)
def test_refused_addresses(addr: str) -> None:
    assert is_refused(addr)


@pytest.mark.parametrize("addr", ALLOWED)
def test_public_addresses_allowed(addr: str) -> None:
    assert not is_refused(addr)


def test_unparseable_is_refused() -> None:
    assert is_refused("not-an-ip")


def test_check_host_refuses_localhost_name() -> None:
    with pytest.raises(RefusedAddressError):
        check_host("localhost")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = b"media-bytes"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def test_guard_blocks_a_live_loopback_connection() -> None:
    """With the guard installed, even a direct connect() to 127.0.0.1 is refused —
    this is the rebinding-proof enforcement point."""
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        real = socket.create_connection(("127.0.0.1", port), timeout=2)
        real.close()  # unguarded path still works (proves the server is up)
        original_connect = socket.socket.connect
        # Install the guard the same way the server does, then remove it again.
        import mx_fetcher_yt_dlp.guard as guard

        guard._installed = False
        install_guard()
        try:
            sock = socket.socket()
            with pytest.raises(RefusedAddressError):
                sock.connect(("127.0.0.1", port))
            sock.close()
        finally:
            socket.socket.connect = original_connect  # type: ignore[method-assign]
            guard._installed = False
    finally:
        server.shutdown()
        server.server_close()
