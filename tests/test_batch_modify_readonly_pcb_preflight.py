# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Read-only PCB properties fail at batch preflight before any item mutates.

Measured on AD 26.11: a two-item obj_modify batch ([eViaObject ..., ePolyObject
Poured=true]) ran and committed item 0 with no rollback before item 1 failed
with unknown:["Poured"]. Preflighting read-only PCB properties on both Python
and Pascal sides refuses the batch before touching the board.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import generic as generic_tools
from tests.pascal_source import load, strip_comments

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *args, **kwargs):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


def test_pascal_batch_modify_preflights_readonly_pcb_properties():
    pcbg = load(_SCRIPTS / "PCBGeneric.pas", minimum=20)
    ro = strip_comments(pcbg["ReadOnlyPCBPropertyInSet"])
    for prop in ("Poured", "PourIndex", "BoundsLeft", "IsTestpoint_Top", "UniqueID"):
        assert f"(PropName = '{prop}')" in ro, prop

    gen = load(_SCRIPTS / "Generic.pas")
    pre = strip_comments(gen["BatchModifyPreflight"])
    assert "ReadOnlyPCBPropertyInSet(Sets)" in pre
    assert "ObjectTypeFromStringPCB(RawTyp)" in pre
    bm = strip_comments(gen["Gen_BatchModify"])
    assert bm.index("BatchModifyPreflight(") < bm.index("ProcessActivePCBDoc(")


def test_python_obj_modify_refuses_readonly_pcb_property_before_sending(monkeypatch):
    def forbidden():
        raise AssertionError("bridge must not be called when preflight fails")

    monkeypatch.setattr(generic_tools, "get_bridge", forbidden)
    mcp = _Mcp()
    generic_tools.register_generic_tools(mcp)

    batch = asyncio.run(mcp.tools["obj_modify"](items=[
        {"object_type": "eViaObject", "set": ["IsTenting_Top=true"]},
        {"object_type": "ePolyObject", "set": ["Poured=true"]},
    ]))
    assert batch["success"] is False
    assert batch["error"] == "UNSUPPORTED_PROPERTY"
    assert batch["stage"] == "preflight"
    assert batch["partial"] is False
    assert batch["operations_processed"] == 0
    assert [r["status"] for r in batch["results"]] == ["skipped", "failed"]

    single = asyncio.run(mcp.tools["obj_modify"](
        object_type="ePolyObject", set="PourIndex=0"
    ))
    assert single["success"] is False
    assert single["error"] == "UNSUPPORTED_PROPERTY"
    assert single["stage"] == "preflight"
