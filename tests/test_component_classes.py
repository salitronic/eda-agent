# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Component classes are read, made and added to by designator.

The designators go to Altium as one comma-separated list. A part is added
only when it is on the board, and is read back afterwards.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import pcb
from tests.pascal_source import load

_ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _tools(monkeypatch, reply=None):
    sent = []

    class _Bridge:
        async def send_command_async(self, command, params=None, **kwargs):
            sent.append((command, dict(params or {})))
            return reply or {"success": True}

    monkeypatch.setattr(pcb, "get_bridge", lambda: _Bridge())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def reg(fn):
                tools[fn.__name__] = fn
                return fn
            return reg

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())
    return tools, sent


def test_a_component_class_takes_its_parts_as_a_list(monkeypatch):
    tools, sent = _tools(monkeypatch)
    asyncio.run(tools["pcb_create_component_class"](name="DirectConnect",
                                                    components=["C50", " C58"]))
    assert sent[-1] == ("pcb.create_component_class",
                        {"name": "DirectConnect", "components": "C50,C58"})


def test_user_component_classes_are_counted_apart_from_altiums_own(monkeypatch):
    tools, sent = _tools(monkeypatch, {"component_classes": [
        {"name": "All Components", "super_class": True},
        {"name": "DirectConnect", "super_class": False}], "count": 2})
    result = asyncio.run(tools["pcb_get_component_classes"](members=False))
    assert sent[-1] == ("pcb.get_component_classes", {"members": False})
    assert result["count"] == 2 and result["user_class_count"] == 1


def test_both_commands_are_dispatched():
    text = (_ALTIUM / "PCB.pas").read_text(encoding="utf-8")
    assert "'get_component_classes':   Result := PCB_GetComponentClasses(" in text
    assert "'create_component_class':  Result := PCB_CreateComponentClass(" in text


def test_a_part_is_added_only_when_it_is_on_the_board_and_read_back():
    body = load(_ALTIUM / "PCB.pas")["PCB_CreateComponentClass"]
    assert "PCBClassFactoryByClassMember(eClassMemberKind_Component)" in body
    found = body.index("Comp := Board.GetPcbComponentByRefDes(Des);")
    added = body.index("CompClass.AddMemberByName(Des);")
    assert found < added < body.index("If CompClass.IsMember(Comp) Then", added)
    assert "'SUPER_CLASS'" in body
