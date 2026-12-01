# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""Any tool call can name its document: target_document / target_project (#491).

The bridge's Ensure (#428) puts a named document in front, inside its
project, or refuses before a command runs; a direct bridge request could
use it, but the MCP tools refused the two names as arguments no tool
takes. The server now takes them off any call, has Altium ensure the
target before the tool's first command, makes it the session's document
so every command of the call runs on it, and does not run the tool when
Altium refuses.
"""
from __future__ import annotations

import asyncio
import typing
from types import SimpleNamespace

import pytest

from eda_agent import server as srv
from eda_agent.bridge import altium_bridge
from eda_agent.bridge.exceptions import AltiumError

DOC = "C:\\work\\A\\Board.PcbDoc"
PRJ = "C:\\work\\A\\Board.PrjPcb"


class _Bridge:
    """Records what reaches Altium; answers as the dispatcher would."""

    ensure_target_async = altium_bridge.AltiumBridge.ensure_target_async

    def __init__(self, workspace, refuse: str = "", front: str = DOC):
        self.config = SimpleNamespace(workspace_dir=workspace)
        self._session_doc = ""
        self._session_doc_at = -1.0
        self.sent: list = []
        self.refuse = refuse
        self.front = front

    async def send_command_direct(self, command, params=None, timeout=None):
        self.sent.append((command, dict(params or {})))
        if self.refuse and ("target_document" in (params or {})
                            or "target_project" in (params or {})):
            raise AltiumError(self.refuse + " message. Nothing was run.", code=self.refuse)
        return {"file_path": self.front}

    async def send_command_async(self, command, params=None, timeout=None):
        return await self.send_command_direct(command, params, timeout)


def _server(bridge):
    from eda_agent.server import _CompactFastMCP
    from eda_agent.tools.folds import FoldingServer
    from eda_agent.tools import register_meta_tools
    server = _CompactFastMCP("target-test")
    mcp = FoldingServer(server)

    @mcp.tool()
    async def pcb_count_vias(layer: typing.Optional[str] = None) -> dict:
        await bridge.send_command_async("generic.get_object_count",
                                        {"object_type": "via"})
        return {"count": 3}

    register_meta_tools(mcp)
    mcp.finish()
    return server


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    from eda_agent.config import get_config
    monkeypatch.setattr(get_config(), "workspace_dir", tmp_path, raising=False)
    fake = _Bridge(tmp_path)
    monkeypatch.setattr(altium_bridge, "get_bridge", lambda: fake)
    monkeypatch.setattr(srv, "ACTIVE_BACKEND", "altium")
    return fake


def test_the_target_is_taken_off_the_arguments():
    args, target = srv._take_target("pcb_count_vias", {
        "layer": "Top", "target_document": " C:/work/A/Board.PcbDoc ",
        "target_project": PRJ})
    assert args == {"layer": "Top"}
    assert target == {"target_document": DOC, "target_project": PRJ}
    args, target = srv._take_target("pcb_count_vias", {"layer": "Top"})
    assert args == {"layer": "Top"} and target is None
    args, target = srv._take_target("pcb_count_vias", {"target_document": ""})
    assert args == {} and target is None


def test_a_target_that_is_not_text_is_refused():
    with pytest.raises(ValueError, match="target_document is a full path"):
        srv._take_target("pcb_count_vias", {"target_document": ["a"]})


def test_tool_invoke_takes_it_from_the_tool_s_arguments_too():
    args, target = srv._take_target("tool_invoke", {
        "name": "pcb_count_vias", "arguments": {"target_document": DOC, "layer": "x"}})
    assert args == {"name": "pcb_count_vias", "arguments": {"layer": "x"}}
    assert target == {"target_document": DOC}
    with pytest.raises(ValueError, match="named twice"):
        srv._take_target("tool_invoke", {
            "target_document": DOC,
            "name": "pcb_count_vias", "arguments": {"target_document": "C:\\b.PcbDoc"}})


def test_another_backend_refuses_it(monkeypatch):
    monkeypatch.setattr(srv, "ACTIVE_BACKEND", "kicad")
    with pytest.raises(ValueError, match="names an Altium document"):
        srv._take_target("pcb_count_vias", {"target_document": DOC})


def test_the_target_is_ensured_before_the_tool_s_first_command(bridge):
    server = _server(bridge)
    asyncio.run(server.call_tool("pcb_count_vias",
                                 {"target_document": DOC, "target_project": PRJ}))
    first, then = bridge.sent
    assert first == ("application.get_active_document",
                     {"target_document": DOC, "target_project": PRJ})
    # the tool's own commands carry no target: the session's document is it
    assert then[0] == "generic.get_object_count" and "target_document" not in then[1]
    assert bridge._session_doc == DOC


def test_a_refused_target_runs_nothing_of_the_tool(bridge):
    bridge.refuse = "NOT_IN_PROJECT"
    server = _server(bridge)
    with pytest.raises(Exception, match="NOT_IN_PROJECT"):
        asyncio.run(server.call_tool("pcb_count_vias", {"target_document": DOC}))
    assert [c for c, _ in bridge.sent] == ["application.get_active_document"]
    assert bridge._session_doc == ""


def test_a_project_alone_makes_its_front_document_the_session_s(bridge):
    bridge.front = "C:\\work\\A\\Main.SchDoc"
    server = _server(bridge)
    asyncio.run(server.call_tool("pcb_count_vias", {"target_project": PRJ}))
    assert bridge.sent[0] == ("application.get_active_document", {"target_project": PRJ})
    assert bridge._session_doc == "C:\\work\\A\\Main.SchDoc"


def test_tool_invoke_ensures_once_for_the_tool_it_runs(bridge):
    server = _server(bridge)
    asyncio.run(server.call_tool("tool_invoke", {
        "name": "pcb_count_vias", "arguments": {"target_document": DOC}}))
    assert [c for c, _ in bridge.sent] == ["application.get_active_document",
                                           "generic.get_object_count"]


def test_a_call_without_a_target_is_untouched(bridge):
    server = _server(bridge)
    asyncio.run(server.call_tool("pcb_count_vias", {}))
    assert [c for c, _ in bridge.sent] == ["generic.get_object_count"]


def test_the_briefings_say_so():
    from eda_agent.briefings import briefing
    for kind in ("board", "schematic", "project"):
        assert "target_document" in briefing(kind, "altium")
