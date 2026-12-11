# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Stale editor pages must not be counted, routed to, or saved from.

Measured in one live session:

* twenty "editors connected", most of them sockets the browser had
  already closed (FIN_WAIT_2 on its side), because the bridge only
  forgot a socket once it closed it itself;
* a stale page holding the same PCB as the user's tab was the one
  routing picked, it never loaded the user's saves, and a save sent
  through it wrote its copy over the user's board outline and copper
  areas.

These drive the real bridge with real socket pairs. Nothing here
listens on a port.
"""

from __future__ import annotations

import select
import socket
import time

import pytest

from tests.conftest import wait_until
from eda_agent.bridge.easyeda_bridge import (
    EasyEdaAmbiguousEditorError,
    EasyEdaBridge,
)
from eda_agent.bridge.websocket import OPCODE_CLOSE, OPCODE_TEXT


_PAIRS: list[tuple[socket.socket, socket.socket]] = []


def _connect(made, context=None, document_uuid=None, build="b1"):
    """Register one fake editor page on ``made`` over a real socket pair."""
    ours, theirs = socket.socketpair()
    _PAIRS.append((ours, theirs))
    with made._lock:
        made._conns[ours] = {
            "buffer": bytearray(), "context": context,
            "context_at": time.time(), "at": time.time(),
            "document_uuid": document_uuid, "build": build,
        }
        made._client = ours
    return ours, theirs


@pytest.fixture()
def bridge():
    yield EasyEdaBridge()
    while _PAIRS:
        for sock in _PAIRS.pop():
            try:
                sock.close()
            except OSError:
                pass


# ---- dead sockets --------------------------------------------------------

def test_a_socket_the_peer_closed_is_evicted(bridge):
    ours, theirs = _connect(bridge)
    theirs.close()
    wait_until(lambda: bridge.status()["editors_connected"] == 0,
               message="a socket the peer closed was never evicted")
    assert ours.fileno() < 0, "an evicted socket should be closed here too"


def test_a_live_socket_is_kept(bridge):
    _connect(bridge)
    assert bridge.status()["editors_connected"] == 1


def test_waiting_data_is_not_consumed_by_the_check(bridge):
    """The check peeks; it must leave a live editor's frame for the reader."""
    ours, theirs = _connect(bridge)
    theirs.sendall(b"frame")
    wait_until(lambda: select.select([ours], [], [], 0)[0],
               message="the sent frame never became readable")
    assert bridge.status()["editors_connected"] == 1
    ours.settimeout(1.0)
    assert ours.recv(5) == b"frame"


def _client_frame(payload: bytes, opcode: int) -> bytes:
    """A masked frame as a browser sends it."""
    mask = b"\x11\x22\x33\x44"
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + masked


def test_a_page_that_sent_close_then_hung_up_is_evicted(bridge):
    """WebSocket.close() sends a close frame before FIN. Nothing reads an
    idle socket, so the frame sits ahead of the end of stream; a one-byte
    peek saw it and kept the socket, in CLOSE_WAIT, for good."""
    ours, theirs = _connect(bridge)
    theirs.sendall(_client_frame(b"\x03\xe8", OPCODE_CLOSE))
    theirs.shutdown(socket.SHUT_WR)
    wait_until(lambda: bridge.status()["editors_connected"] == 0,
               message="a page that sent close was never evicted")
    assert ours.fileno() < 0


def test_a_close_frame_split_across_the_read_buffer_is_found(bridge):
    ours, theirs = _connect(bridge)
    frame = _client_frame(b"\x03\xe8", OPCODE_CLOSE)
    with bridge._lock:
        bridge._conns[ours]["buffer"].extend(frame[:3])
    theirs.sendall(frame[3:])
    wait_until(lambda: bridge.status()["editors_connected"] == 0,
               message="a close frame split by the reader was missed")


def test_a_text_frame_waiting_keeps_the_page_and_its_bytes(bridge):
    ours, theirs = _connect(bridge)
    frame = _client_frame(b'{"id":"x"}', OPCODE_TEXT)
    theirs.sendall(frame)
    wait_until(lambda: select.select([ours], [], [], 0)[0],
               message="the sent frame never became readable")
    assert bridge.status()["editors_connected"] == 1
    ours.settimeout(1.0)
    assert ours.recv(len(frame)) == frame


def test_a_busy_socket_is_not_peeked(bridge):
    ours, theirs = _connect(bridge)
    theirs.close()
    wait_until(lambda: select.select([ours], [], [], 0)[0],
               message="the peer's close never became visible")
    with bridge._lock:
        bridge._busy.add(ours)
    assert bridge.status()["editors_connected"] == 1


def test_evicting_the_active_socket_falls_back_to_a_live_one(bridge):
    live, _ = _connect(bridge)
    dead, dead_peer = _connect(bridge)
    assert bridge._client is dead
    dead_peer.close()
    wait_until(lambda: (bridge.status(), bridge._client is live)[1],
               message="the active socket never fell back to the live one")


# ---- the save guard ------------------------------------------------------

def _refusal(bridge, command="pcb.save"):
    with bridge._lock:
        return bridge._ambiguous_save_locked(command)


def test_two_pages_on_the_same_document_refuse_a_save(bridge):
    _connect(bridge, "pcb", "doc-1")
    _connect(bridge, "pcb", "doc-1")
    message = _refusal(bridge)
    assert message and message.startswith("refusing to save")
    assert "Nothing was sent" in message


def test_a_page_that_does_not_say_its_document_refuses_a_save(bridge):
    """Builds before 0.9.29 report no document id, so cannot be ruled out."""
    _connect(bridge, "pcb", "doc-1")
    _connect(bridge, "pcb", None, build="old")
    message = _refusal(bridge)
    assert message and "unreported" in message and "old" in message


def test_pages_on_different_documents_may_save(bridge):
    _connect(bridge, "pcb", "doc-1")
    _connect(bridge, "pcb", "doc-2")
    assert _refusal(bridge) is None


def test_a_schematic_page_does_not_block_a_board_save(bridge):
    _connect(bridge, "pcb", None)
    _connect(bridge, "schematic", None)
    assert _refusal(bridge) is None
    assert _refusal(bridge, "sch.save") is None


def test_a_single_connection_is_never_checked(bridge):
    _connect(bridge, "pcb", None)
    assert _refusal(bridge) is None


def test_other_commands_are_not_refused(bridge):
    _connect(bridge, "pcb", "doc-1")
    _connect(bridge, "pcb", "doc-1")
    assert _refusal(bridge, "pcb.components") is None


def test_send_raises_the_refusal_before_sending(bridge, monkeypatch):
    """End to end through send_editor_command, with fresh contexts forced."""
    asked = []
    monkeypatch.setattr(bridge, "_learn_contexts",
                        lambda force=False: asked.append(force))
    _, peer_a = _connect(bridge, "pcb", "doc-1")
    _, peer_b = _connect(bridge, "pcb", "doc-1")
    with pytest.raises(EasyEdaAmbiguousEditorError):
        bridge.send_editor_command("pcb.save")
    assert asked == [True], "a save must re-ask every page, not use the cache"
    for peer in (peer_a, peer_b):
        peer.setblocking(False)
        with pytest.raises(BlockingIOError):
            peer.recv(1)


def test_status_reports_which_documents_are_open(bridge):
    _connect(bridge, "pcb", "doc-1")
    _connect(bridge, "pcb", None)
    assert bridge.status()["editor_documents"] == ["doc-1", "unreported"]
