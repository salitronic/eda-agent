# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A call the client cancels just as it finishes was answered twice, and
the MCP library's AssertionError on the second answer stopped the server
for every session using it."""
from __future__ import annotations

import anyio
import pytest
from mcp.shared.session import RequestResponder

from eda_agent import server


class _Session:
    def __init__(self):
        self.sent = []

    async def _send_response(self, request_id, response):
        self.sent.append(response)


def _answer_after(cancel: bool):
    session = _Session()

    async def run():
        responder = RequestResponder(7, None, None, session, lambda _: None)
        with responder:
            if cancel:
                await responder.cancel()
            else:
                await responder.respond({"first": 1})
            await responder.respond({"late": 1})

    anyio.run(run)
    return session.sent


@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setattr(RequestResponder, "respond", RequestResponder.respond)
    server._drop_answers_to_cancelled_requests()


def test_the_late_answer_to_a_cancelled_call_is_dropped(guarded):
    sent = _answer_after(cancel=True)
    assert len(sent) == 1
    assert sent[0].message == "Request cancelled"


def test_a_request_answered_twice_otherwise_still_raises(guarded):
    with pytest.raises(AssertionError):
        _answer_after(cancel=False)


def test_the_guard_wraps_the_library_once(guarded):
    once = RequestResponder.respond
    server._drop_answers_to_cancelled_requests()
    assert RequestResponder.respond is once


def test_the_stdio_session_applies_the_guard():
    import inspect

    src = inspect.getsource(server._CompactFastMCP.run_stdio_async)
    assert "_drop_answers_to_cancelled_requests()" in src
