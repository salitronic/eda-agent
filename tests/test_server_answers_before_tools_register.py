# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A server started to serve answers the client's handshake first and
registers its tools in the background; whatever reads the tools waits.

Registration takes tens of seconds on a loaded machine and an MCP client
gives a server about 30 to answer, so a server that registered before
answering failed to connect whenever the machine was busy.
"""

from __future__ import annotations

import threading

import anyio
import pytest

import eda_agent.server as srv


@pytest.mark.parametrize("argv, as_main, serves", [
    (["C:/Py/Scripts/eda-agent.exe"], False, True),
    (["eda-agent"], False, True),
    (["eda-agent", "serve", "--no-dashboard"], False, True),
    (["eda-agent", "--backend", "kicad"], False, True),
    (["eda-agent", "--toolset", "minimal", "serve"], False, True),
    (["C:/src/eda_agent/__main__.py"], False, True),
    (["C:/src/eda_agent/server.py"], True, True),
    (["eda-agent", "doctor"], False, False),
    (["eda-agent", "install-scripts", "--force"], False, False),
    (["C:/Py/Scripts/pytest.exe", "-q"], False, False),
    (["-c"], False, False),
])
def test_only_a_server_started_to_serve_defers_registration(argv, as_main, serves):
    assert srv._starts_to_serve(argv, as_main) is serves


def test_an_import_for_anything_else_has_every_tool_at_once():
    assert srv._TOOLS_READY.is_set()
    assert srv.mcp._tool_manager.list_tools()


@pytest.fixture
def unregistered(monkeypatch):
    """The module as a serving process sees it before registration ends."""
    event = threading.Event()
    monkeypatch.setattr(srv, "_TOOLS_READY", event)
    monkeypatch.setattr(srv, "_TOOLS_FAILED", [])
    return event


def test_the_tool_list_waits_for_registration(unregistered):
    order = []

    async def ask():
        tools = await srv.mcp.list_tools()
        order.append(("listed", len(tools)))

    def finish():
        order.append(("registered", 0))
        unregistered.set()

    async def main():
        async with anyio.create_task_group() as tg:
            tg.start_soon(ask)
            await anyio.sleep(0.2)
            assert order == []
            finish()

    anyio.run(main)
    assert order[0] == ("registered", 0)
    assert order[1][0] == "listed" and order[1][1] > 0


def test_a_registration_failure_is_told_to_the_caller(unregistered):
    srv._TOOLS_FAILED.append("ImportError: boom")
    unregistered.set()
    with pytest.raises(RuntimeError, match="failed to register: ImportError: boom"):
        anyio.run(srv.mcp.list_tools)
    with pytest.raises(RuntimeError, match="failed to register"):
        anyio.run(srv.mcp.call_tool, "length_units", {})


def test_wait_for_tools_reports_readiness(unregistered):
    assert srv.wait_for_tools(0.01) is False
    unregistered.set()
    assert srv.wait_for_tools(0.01) is True


# -- the answer given before the MCP library loads (early.py) --------------

import io
import json

from eda_agent import __version__, early


def _init(request_id=1, version="2025-06-18"):
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "initialize",
                       "params": {"protocolVersion": version, "capabilities": {},
                                  "clientInfo": {"name": "t", "version": "0"}}}).encode() + b"\n"


@pytest.fixture
def fresh_early(monkeypatch):
    monkeypatch.setattr(early, "state", early._Early())
    return early.state


def test_the_early_answer_is_the_answer_the_session_gives(fresh_early):
    # The client sees only the early answer; it must say what the MCP
    # session itself would have said.
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS

    assert list(early.SUPPORTED_PROTOCOL_VERSIONS) == list(SUPPORTED_PROTOCOL_VERSIONS)
    assert early.LATEST_PROTOCOL_VERSION == types.LATEST_PROTOCOL_VERSION

    async def ask():
        async with create_connected_server_and_client_session(srv.mcp._mcp_server) as client:
            return client.get_server_capabilities(), await client.send_ping()

    capabilities, _ = anyio.run(ask)
    options = srv.mcp._mcp_server.create_initialization_options()
    ours = early.initialize_result({"protocolVersion": "2025-06-18"}, srv.mcp.name,
                                   __version__, srv.SERVER_INSTRUCTIONS)
    assert ours["capabilities"] == capabilities.model_dump(by_alias=True, mode="json",
                                                           exclude_none=True)
    assert ours["serverInfo"] == {"name": options.server_name,
                                  "version": options.server_version}
    assert ours["instructions"] == options.instructions


def test_the_early_answer_goes_out_and_the_session_gets_a_copy(fresh_early):
    out = io.BytesIO()
    early.answer(io.BytesIO(_init(7) + b'{"jsonrpc":"2.0","method":"x"}\n'), out,
                 name="eda-agent-altium", version="9", instructions="I")
    reply = json.loads(out.getvalue())
    assert reply["id"] == 7
    assert reply["result"]["serverInfo"] == {"name": "eda-agent-altium", "version": "9"}
    assert reply["result"]["protocolVersion"] == "2025-06-18"
    copy = json.loads(fresh_early.first)
    assert copy["id"] == early.REPLAY_ID and copy["method"] == "initialize"
    assert early.answered()
    answer = json.dumps({"jsonrpc": "2.0", "id": early.REPLAY_ID, "result": {}})
    assert early.drops(answer)
    assert not early.drops(json.dumps({"jsonrpc": "2.0", "id": 7, "result": {}}))


def test_a_first_message_that_is_not_initialize_is_passed_on_as_read(fresh_early):
    out = io.BytesIO()
    line = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    early.answer(io.BytesIO(line), out, name="n", version="v", instructions="")
    assert out.getvalue() == b""
    assert fresh_early.first == line
    assert not early.answered()


@pytest.mark.parametrize("argv, answers", [
    (["eda-agent"], True),
    (["eda-agent", "--backend", "kicad"], False),
    (["eda-agent", "--toolset=minimal"], False),
])
def test_a_flag_restart_leaves_the_request_to_the_new_server(argv, answers, monkeypatch):
    monkeypatch.setattr(srv.sys, "stdin", io.TextIOWrapper(io.BytesIO(b"")))
    assert early.should_answer(argv) is answers


def test_the_session_runs_on_from_the_early_answer(fresh_early):
    # The copy of initialize reaches the session first, its answer is not
    # written, and the client's next request is answered as usual.
    out = io.BytesIO()
    early.answer(io.BytesIO(_init(1)), out, name="n", version="v", instructions="")
    sink = io.BytesIO()

    class Rest:
        def __aiter__(self):
            return self._lines()

        async def _lines(self):
            yield '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            yield '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
            while True:
                await anyio.sleep(1)
                if False:
                    yield ""

    from mcp.server.stdio import stdio_server

    async def main():
        stdin = srv._FirstLine(fresh_early.first.decode(), Rest())
        stdout = srv._DropEarlyAnswer(sink)
        with anyio.move_on_after(20):
            async with stdio_server(stdin=stdin, stdout=stdout) as (r, w):
                async with anyio.create_task_group() as tg:
                    tg.start_soon(lambda: srv.mcp._mcp_server.run(
                        r, w, srv.mcp._mcp_server.create_initialization_options()))
                    while b'"id":2' not in sink.getvalue():
                        await anyio.sleep(0.05)
                    tg.cancel_scope.cancel()

    anyio.run(main)
    written = sink.getvalue().decode().splitlines()
    ids = [json.loads(t).get("id") for t in written]
    assert ids == [2], written


# -- the lists answered from the ones the last server saved -----------------

def test_the_saved_lists_are_the_lists_the_session_gives():
    async def both():
        from mcp.shared.memory import create_connected_server_and_client_session
        ours = await srv._list_results()
        async with create_connected_server_and_client_session(srv.mcp._mcp_server) as client:
            tools = await client.list_tools()
            prompts = await client.list_prompts()
            resources = await client.list_resources()
        return ours, tools, prompts, resources

    ours, tools, prompts, resources = anyio.run(both)
    assert ours["tools/list"] == tools.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert ours["prompts/list"] == prompts.model_dump(by_alias=True, mode="json", exclude_none=True)
    assert ours["resources/list"] == resources.model_dump(by_alias=True, mode="json",
                                                          exclude_none=True)
    assert len(ours["tools/list"]["tools"]) > 100


def _relay(tmp_path, lines, saved_key_parts, key_parts):
    path = tmp_path / "lists.json"
    early.save_lists(path, early.lists_key(*saved_key_parts),
                     {"tools/list": {"tools": [{"name": "saved"}]}})
    out = io.BytesIO()
    early.state.out = out
    pipe = early.relay(io.BytesIO(b"".join(lines)), out, lists_path=path,
                       key_parts=key_parts)
    passed = pipe.read()
    return out.getvalue(), passed


def test_a_list_request_is_answered_from_the_saved_lists(fresh_early, tmp_path):
    ask = b'{"jsonrpc":"2.0","id":5,"method":"tools/list"}\n'
    call = b'{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{}}\n'
    out, passed = _relay(tmp_path, [ask, call], ("v", "altium", "full"), ("v", "altium", "full"))
    assert json.loads(out) == {"jsonrpc": "2.0", "id": 5,
                               "result": {"tools": [{"name": "saved"}]}}
    assert passed == call
    assert fresh_early.served == {"tools/list": {"tools": [{"name": "saved"}]}}


def test_lists_saved_for_another_server_are_not_used(fresh_early, tmp_path):
    ask = b'{"jsonrpc":"2.0","id":5,"method":"tools/list"}\n'
    out, passed = _relay(tmp_path, [ask], ("v", "kicad", "full"), ("v", "altium", "full"))
    assert out == b"" and passed == ask
    assert fresh_early.served == {}


def test_the_lists_follow_the_source_files(tmp_path, monkeypatch):
    before = early.lists_key("v", "altium", "full")
    assert early.lists_key("v", "altium", "full") == before
    assert early.lists_key("w", "altium", "full") != before
    monkeypatch.setenv("EDA_AGENT_SOMETHING", "1")
    assert early.lists_key("v", "altium", "full") != before


def test_a_refused_save_leaves_no_temporary_file(tmp_path, monkeypatch):
    def refuse(src, dst):
        raise PermissionError("in use")
    monkeypatch.setattr(early, "replace_with_retry", refuse)
    with pytest.raises(PermissionError):
        early.save_lists(tmp_path / "lists.json", "k", {})
    assert list(tmp_path.iterdir()) == []
