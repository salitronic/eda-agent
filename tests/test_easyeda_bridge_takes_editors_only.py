# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The EasyEDA bridge takes connections from EasyEDA's own pages.

These send real requests through the bridge's handshake over a socket
pair. Nothing here listens on a port.
"""

from __future__ import annotations

import socket

import pytest

from eda_agent.bridge.easyeda_bridge import (
    EDITOR_ORIGINS,
    EasyEdaBridge,
    EasyEdaNotReachableError,
    _HealthProbe,
)

_KEY = "dGhlIHNhbXBsZSBub25jZQ=="


@pytest.fixture()
def bridge(monkeypatch):
    for name in ("HOST", "ORIGINS"):
        monkeypatch.delenv(f"EDA_AGENT_EASYEDA_{name}", raising=False)
    return EasyEdaBridge()


def _ask(bridge, *, origin=None, host="127.0.0.1:49620", health=False) -> str:
    """The bridge's answer to one request, headers and body."""
    lines = [f"GET {'/health' if health else '/eda'} HTTP/1.1",
             f"Host: {host}"]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if not health:
        lines += ["Upgrade: websocket", "Connection: Upgrade",
                  f"Sec-WebSocket-Key: {_KEY}", "Sec-WebSocket-Version: 13"]
    ours, theirs = socket.socketpair()
    with ours, theirs:
        theirs.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        try:
            bridge._handshake(ours)
        except _HealthProbe:
            pass
        theirs.settimeout(5)
        return theirs.recv(65536).decode("latin-1")


@pytest.mark.parametrize("origin", sorted(EDITOR_ORIGINS) + [None])
def test_an_editor_connects(bridge, origin):
    assert _ask(bridge, origin=origin).startswith("HTTP/1.1 101 ")
    assert "refused" not in bridge.status()


@pytest.mark.parametrize("origin", [
    "https://example.org",
    "null",
    "",
    "http://pro.easyeda.com",
    "https://pro.easyeda.com.example.org",
    "https://pro.easyeda.com:8443",
    "https://example.org/https://client",
    "http://localhost:3000",
])
def test_another_page_does_not(bridge, origin):
    assert _ask(bridge, origin=origin).startswith("HTTP/1.1 403 ")


@pytest.mark.parametrize("host, status", [
    ("localhost:49620", "101"),
    ("[::1]:49620", "101"),
    ("192.168.1.20:49620", "101"),
    ("example.org:49620", "403"),
    ("localhost.example.org", "403"),
])
def test_only_a_local_name_or_an_address_reaches_it(bridge, host, status):
    assert _ask(bridge, host=host).startswith(f"HTTP/1.1 {status} ")


def test_a_public_name_pointed_here_is_refused_as_its_own_origin(bridge):
    assert _ask(bridge, host="example.org:49620",
                origin="http://example.org:49620").startswith("HTTP/1.1 403 ")


def test_the_name_it_listens_on_reaches_it(bridge, monkeypatch):
    monkeypatch.setenv("EDA_AGENT_EASYEDA_HOST", "bench-pc")
    assert _ask(bridge, host="bench-pc:49620").startswith("HTTP/1.1 101 ")


def test_health_is_readable_by_an_editor_only(bridge):
    editor = _ask(bridge, origin="https://client", health=True)
    assert editor.startswith("HTTP/1.1 200 ")
    assert "Access-Control-Allow-Origin: https://client\r\n" in editor

    other = _ask(bridge, origin="https://example.org", health=True)
    assert other.startswith("HTTP/1.1 403 ")
    assert "eda-agent" not in other

    # The desktop client's own proxy names the address it asks.
    proxied = _ask(bridge, origin="http://127.0.0.1:49620", health=True)
    assert "eda-agent-bridge" in proxied

    local = _ask(bridge, health=True)
    assert "eda-agent-bridge" in local
    assert "Access-Control-Allow-Origin" not in local


def test_an_added_origin_connects(bridge, monkeypatch):
    monkeypatch.setenv("EDA_AGENT_EASYEDA_ORIGINS",
                       "https://eda.example.org/, https://other.example.org")
    assert _ask(bridge, origin="https://eda.example.org").startswith(
        "HTTP/1.1 101 ")
    assert _ask(bridge, origin="https://third.example.org").startswith(
        "HTTP/1.1 403 ")


def test_a_refused_editor_is_named_where_the_user_looks(bridge):
    # An EasyEDA on an address the list does not know would otherwise look
    # like an editor that never connected.
    for n in range(8):
        _ask(bridge, origin=f"https://e{n}.example.org")
    note = bridge.status()["refused"]
    assert "https://e7.example.org" in note
    assert "https://e0.example.org" not in note
    assert "EDA_AGENT_EASYEDA_ORIGINS" in note
    with pytest.raises(EasyEdaNotReachableError, match="e7.example.org"):
        bridge.send_editor_command("pcb.components", {})
