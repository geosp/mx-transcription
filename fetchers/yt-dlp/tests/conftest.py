"""Shared fetcher test fixtures: the real address guard, installed without leaking."""

from __future__ import annotations

import socket
from collections.abc import Iterator

import pytest

from mx_fetcher_yt_dlp import guard

_ORIGINAL = (guard._orig_connect, guard._orig_connect_ex)


@pytest.fixture(autouse=True)
def _guard_never_leaks() -> Iterator[None]:
    """Fail any test that leaves the guard on `socket.socket` for the tests after it."""
    yield
    assert (socket.socket.connect, socket.socket.connect_ex) == _ORIGINAL, "guard leaked"


@pytest.fixture()
def installed_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real connect-time guard, installed in-process the way the server does it.

    monkeypatch restores `connect`, `connect_ex` and `_installed` afterwards.
    """
    monkeypatch.setattr(socket.socket, "connect", socket.socket.connect)
    monkeypatch.setattr(socket.socket, "connect_ex", socket.socket.connect_ex)
    monkeypatch.setattr(guard, "_installed", False)
    guard.install_guard()
