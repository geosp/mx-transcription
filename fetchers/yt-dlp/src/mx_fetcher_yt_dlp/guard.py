"""SSRF address guard for the fetcher.

Every socket this process opens is checked at connect time, on the numeric address
actually dialed. Resolving separately and connecting later (the classic mistake) is
defeated by DNS rebinding and by redirects yt-dlp follows mid-download; hooking
`socket.socket.connect` closes both, because by the time `connect` runs the address is
already a resolved numeric IP. This is the fetcher's authoritative control (issue #3);
operators may additionally block private ranges for the `egress` network at the host
firewall.
"""

from __future__ import annotations

import ipaddress
import socket

# Python's ipaddress considers 100.64.0.0/10 (CGNAT) private from 3.13; check it
# explicitly so the guard is correct on the supported 3.11/3.12 too.
_CGNAT_V4 = ipaddress.ip_network("100.64.0.0/10")


def is_refused(addr: str) -> bool:
    """True for any address that must never be dialed: loopback, private (incl. RFC1918),
    link-local, CGNAT, multicast, reserved or unspecified, IPv4 and IPv6 alike."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return True  # unparseable -> refuse
    if ip.version == 4 and ip in _CGNAT_V4:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def check_host(host: str) -> None:
    """Resolve `host` and refuse if ANY answer is refused. Raises RefusedAddressError."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        if exc.errno == socket.EAI_AGAIN:
            raise TimeoutError("temporary DNS failure") from exc
        raise RefusedAddressError(f"host {host!r} does not resolve") from exc
    for info in infos:
        ip = info[4][0]
        if is_refused(str(ip)):
            raise RefusedAddressError(f"host {host!r} resolves to refused address {ip}")


class RefusedAddressError(Exception):
    pass


_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_installed = False


def _connect(self: socket.socket, address: object) -> None:
    _guard_addr(address)
    _orig_connect(self, address)  # type: ignore[arg-type]


def _connect_ex(self: socket.socket, address: object) -> int:
    _guard_addr(address)
    return _orig_connect_ex(self, address)  # type: ignore[arg-type]


def _guard_addr(address: object) -> None:
    if not isinstance(address, tuple) or len(address) < 2:
        return  # AF_UNIX and friends: not routable, allowed
    ip = address[0]
    if isinstance(ip, str) and is_refused(ip):
        raise RefusedAddressError(f"connection to refused address {ip} blocked")


def install_guard(*, allow_private: bool = False) -> None:
    """Replace `socket.socket.connect`/`connect_ex` with the checked versions, once.

    With `allow_private=True` (tests only) nothing is patched. Call at startup; the
    guard covers Python sockets in this process.
    """
    global _installed
    if allow_private or _installed:
        return
    socket.socket.connect = _connect  # type: ignore[method-assign, assignment]
    socket.socket.connect_ex = _connect_ex  # type: ignore[method-assign, assignment]
    _installed = True
