# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""A symbol's pins made and removed in bulk: rows.create_rows and
rows.delete_rows for schlib/pin. A symbol generator erases what is there and
sends the new set; editing single pins stays with rows.write_rows."""
import asyncio
from pathlib import Path

from eda_agent.tools import rows as rows_tools

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class _Bridge:
    KINDS = {"kinds": [
        {"doc": "schlib", "kind": "pin", "container_guard": "symbol", "fields": [
            {"name": "id", "type": "s"}, {"name": "symbol", "type": "s"},
            {"name": "part", "type": "i"}, {"name": "mode", "type": "i"},
            {"name": "designator", "type": "s", "writable": True},
            {"name": "name", "type": "s", "writable": True},
            {"name": "x", "type": "l", "writable": True},
            {"name": "y", "type": "l", "writable": True},
            {"name": "description", "type": "s", "writable": True},
            {"name": "functions", "type": "s", "writable": True}]}]}

    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, *a, **k):
        if command == "rows.list_kinds":
            return {"success": True, "data": self.KINDS}
        self.sent.append((command, dict(params)))
        return {"success": True, "data": {"created": 2, "removed": 2}}


def _tools(monkeypatch):
    mcp, bridge = _Mcp(), _Bridge()
    monkeypatch.setattr(rows_tools, "get_bridge", lambda: bridge)
    monkeypatch.setattr(rows_tools, "_KINDS", {})
    rows_tools.register_rows_tools(mcp)
    return mcp.tools, bridge


def _rows(text):
    return [dict(f.split("=", 1) for f in r.split("`")) for r in text.split("~~")]


def test_pins_are_created_in_a_named_symbol(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["rows_create"](kind="pin", symbol="IC-X", like="3:1", part=2, rows=[
        {"designator": "1", "name": "VCC", "x": 0, "y": 0},
        {"designator": "2", "name": "GND", "x": 0, "y": -100, "part": 0}]))
    command, params = bridge.sent[-1]
    assert command == "rows.create_rows"
    assert (params["doc"], params["kind"], params["like"]) == ("schlib", "pin", "3:1")
    assert params["part"] == "2" and params["mode"] == "0"
    assert "functions_from" not in params
    sent = _rows(params["rows"])
    assert all(r["?symbol"] == "IC-X" for r in sent) and [r["id"] for r in sent] == ["1", "2"]
    # a row may name its own part, which an ordinary write may not
    assert sent[1]["part"] == "0"


def test_the_function_split_is_asked_by_name(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["rows_create"](kind="pin", symbol="IC-X", functions_from_description=True,
                                     rows=[{"designator": "1", "name": "PA0",
                                            "description": "PA0/TX/SDA"}]))
    assert bridge.sent[-1][1]["functions_from"] == "description"


def test_pin_create_refuses_before_sending(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    for kw in ({"kind": "pin", "symbol": "", "rows": [{"name": "A"}]},
               {"kind": "pin", "symbol": "S", "rows": []},
               {"kind": "pin", "symbol": "S", "part": -1, "rows": [{"name": "A"}]},
               {"kind": "pin", "symbol": "S", "rows": [{"id": "1:1", "name": "A"}]},
               {"kind": "pin", "symbol": "S", "rows": [{"symbol": "OTHER", "name": "A"}]}):
        out = asyncio.run(tools["rows_create"](**kw))
        assert out["success"] is False, kw
    assert bridge.sent == []


def test_pins_are_removed_by_symbol_part_and_condition(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["rows_delete"](doc="schlib", kind="pin", symbol="IC-X"))
    command, params = bridge.sent[-1]
    assert command == "rows.delete_rows" and params["symbol"] == "IC-X"
    assert "part" not in params and "mode" not in params and "where" not in params
    asyncio.run(tools["rows_delete"](doc="schlib", kind="pin", symbol="IC-X", part=0, mode=1,
                                     where=["designator~P*"]))
    params = bridge.sent[-1][1]
    assert (params["part"], params["mode"], params["where"]) == ("0", "1", "designator~P*")
    sent = len(bridge.sent)
    for kw in ({"doc": "schlib", "kind": "pin", "symbol": " "},
               {"doc": "pcblib", "kind": "pad", "symbol": "X"},
               {"doc": "schlib", "kind": "pin", "symbol": "X", "part": -2}):
        assert asyncio.run(tools["rows_delete"](**kw))["success"] is False, kw
    assert len(bridge.sent) == sent


def test_the_bridge_routes_pins_and_lets_a_create_set_the_part():
    rows = (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    assert "Else If Key = 'schlib/pin' Then" in rows
    assert "Else If Action = 'delete_rows' Then" in rows
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    spec = src[src.index("Function RowsSchLibPinCreateSpec"):src.index("Function RowsCreateSymbol")]
    assert "'|part:i:r|mode:i:r'" in spec and "'|part:i:w|mode:i:w'" in spec
    assert rows_tools.create_fields("schlib", "pin") == ("part", "mode")


def test_a_pin_goes_in_by_the_bridge_own_route_with_its_part_set_first():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = src[src.index("Function RowsSchLibPinCreate("):src.index("Function RowsCreatePinsOf")]
    # the symbol is found by a walk, never by a by-name lookup (which can save
    # and reopen the library)
    assert "RowsCreateSymbol(SchLib, SymName, SymPos, Problem)" in body
    assert "LookupLibComponent" not in src
    assert body.count("AddLibSymbolPrim(SchLib, Comp, PinNew);") == 2
    for add in ("PinNew.OwnerPartId := DefPart;", "PinNew.OwnerPartId := RowPart;"):
        assert body.index(add) < body.index("AddLibSymbolPrim(SchLib, Comp, PinNew);", body.index(add))
    # the function list only where the row gave none and the description spells one
    assert ("If (FuncFrom = 'description') And (Not HasFunc) And (Pos('/', Desc) > 0) Then"
            in body)
    # one symbol a call
    assert "(SymNames.Count <> 1)" in body


def test_removal_counts_what_a_fresh_walk_no_longer_finds():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = src[src.index("Function RowsSchLibPinDelete"):src.index("{ UnitStamp_RowsCreate")]
    comp, lib = body.index("Comp.RemoveSchObject(Pin);"), body.index("SchLib.RemoveSchObject(Pin);")
    assert comp < lib
    # a walk between the two routes and one after: the reply is not the count of calls made
    assert body.count("RowsCreatePinsOf(Comp, SymName, WantPart, WantMode") == 3
    assert "IntToStr(Before - Remain)" in body
    assert "'symbol (the exact name) is required; nothing was removed'" in body
