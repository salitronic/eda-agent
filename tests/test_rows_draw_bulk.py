# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""Drawings made and removed in bulk: rows.create_rows and rows.delete_rows
for the line, polyline, arc, polygon, rectangle and text of a sheet or a
symbol. A table or a piece of artwork is erased and drawn again, not edited."""
import asyncio
from pathlib import Path

from eda_agent.tools import rows as rows_tools

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"

_STYLE = [{"name": "width", "type": "i", "writable": True},
          {"name": "color", "type": "i", "writable": True}]
_LIB = [{"name": "id", "type": "s"}, {"name": "symbol", "type": "s"},
        {"name": "part", "type": "i"}, {"name": "mode", "type": "i"}]
_LINE = [{"name": n, "type": "l", "writable": True} for n in ("x1", "y1", "x2", "y2")]
_TEXT = [{"name": "x", "type": "l", "writable": True}, {"name": "y", "type": "l", "writable": True},
         {"name": "text", "type": "s", "writable": True},
         {"name": "font_id", "type": "i", "writable": True},
         {"name": "color", "type": "i", "writable": True}]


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
        {"doc": "sch", "kind": "line", "container_guard": "",
         "fields": [{"name": "id", "type": "s"}] + _LINE + _STYLE},
        {"doc": "sch", "kind": "text", "container_guard": "",
         "fields": [{"name": "id", "type": "s"}] + _TEXT},
        {"doc": "schlib", "kind": "line", "container_guard": "symbol",
         "fields": _LIB + _LINE + _STYLE},
        {"doc": "schlib", "kind": "polygon", "container_guard": "symbol", "fields": _LIB + [
            {"name": "vertices", "type": "v", "writable": True},
            {"name": "fill", "type": "i", "writable": True},
            {"name": "solid", "type": "b", "writable": True}] + _STYLE}]}

    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, *a, **k):
        if command == "rows.list_kinds":
            return {"success": True, "data": self.KINDS}
        self.sent.append((command, dict(params)))
        return {"success": True, "data": {"created": 1, "removed": 1}}


def _tools(monkeypatch):
    mcp, bridge = _Mcp(), _Bridge()
    monkeypatch.setattr(rows_tools, "get_bridge", lambda: bridge)
    monkeypatch.setattr(rows_tools, "_KINDS", {})
    rows_tools.register_rows_tools(mcp)
    return mcp.tools, bridge


def _rows(text):
    return [dict(f.split("=", 1) for f in r.split("`")) for r in text.split("~~")]


def test_a_drawing_goes_on_the_sheet_unless_a_symbol_is_named(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    row = {"x1": 0, "y1": 0, "x2": 100, "y2": 0, "width": 1, "color": 128}
    asyncio.run(tools["rows_create"](kind="line", rows=[row], units="mil"))
    params = bridge.sent[-1][1]
    assert (params["doc"], params["kind"]) == ("sch", "line")
    assert "document_path" in params and "part" not in params
    sent = _rows(params["rows"])
    assert sent[0]["id"] == "1" and not any(k.startswith("?") for k in sent[0])
    asyncio.run(tools["rows_create"](kind="line", symbol="IC-X", part=2, units="mil",
                                     rows=[dict(row, part=0)]))
    params = bridge.sent[-1][1]
    assert (params["doc"], params["part"]) == ("schlib", "2")
    sent = _rows(params["rows"])
    assert sent[0]["?symbol"] == "IC-X" and sent[0]["part"] == "0"


def test_a_drawing_create_refuses_before_sending(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    for kw in ({"kind": "line", "rows": []},
               {"kind": "line", "like": "3@0,0", "rows": [{"x1": 0}]},
               {"kind": "line", "rows": [{"x1": 0, "part": 2}]},          # no part on a sheet
               {"kind": "text", "rows": [{"x": 0, "y": 0, "text": "A", "font_id": 0}]},
               {"kind": "line", "rows": [{"x1": 0, "width": 9}]}):
        out = asyncio.run(tools["rows_create"](**kw))
        assert out["success"] is False, kw
    assert bridge.sent == []


def test_a_sheet_is_never_emptied_by_default(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    out = asyncio.run(tools["rows_delete"](doc="sch", kind="line"))
    assert out["success"] is False and bridge.sent == []
    asyncio.run(tools["rows_delete"](doc="sch", kind="line", where=["color=128"]))
    params = bridge.sent[-1][1]
    assert params["where"] == "color=128" and "all" not in params and "symbol" not in params
    asyncio.run(tools["rows_delete"](doc="sch", kind="line", everything=True))
    assert bridge.sent[-1][1]["all"] == "true"
    asyncio.run(tools["rows_delete"](doc="schlib", kind="polygon", symbol="IC-X", part=1))
    params = bridge.sent[-1][1]
    assert (params["symbol"], params["part"]) == ("IC-X", "1") and "all" not in params
    assert asyncio.run(tools["rows_delete"](doc="schlib", kind="polygon"))["success"] is False


def test_the_bridge_routes_every_drawing_kind():
    rows = (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    assert rows.count("(RowsSGObjectId(Kind) <> 0) Then") == 2
    assert "Result := RowsSGCreate(Doc, Kind, Params, RequestId)" in rows
    assert "Result := RowsSGDelete(Doc, Kind, Params, RequestId)" in rows
    graph = (SCRIPTS / "RowsSchGraph.pas").read_text(encoding="utf-8")
    for kind, obj in (("polygon", "ePolygon"), ("rectangle", "eRectangle"), ("text", "eLabel")):
        assert f"Else If Kind = '{kind}' Then Result := {obj}" in graph
        for doc in ("sch", "schlib"):
            assert f"RowsKindJson('{doc}', '{kind}'," in rows
    assert set(rows_tools.DRAW_KINDS) <= set(rows_tools.CREATE_KINDS)
    assert ("sch", "text") in rows_tools.DELETE_KINDS


def test_a_drawing_is_added_by_the_container_its_document_draws_from():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = src[src.index("Function RowsSGCreate("):src.index("Function RowsSGFind")]
    # a sheet registers with the sheet; a symbol goes by the bridge's own route,
    # its part set first
    assert "Sheet.RegisterSchObjectInContainer(Obj)" in body
    assert body.index("Obj.OwnerPartId := RowPart;") < body.index(
        "AddLibSymbolPrim(SchLib, Comp, Obj);")
    assert "RowsCreateSymbol(SchLib, SymName, SymPos, Problem)" in body
    # a point is written whole, once
    assert body.count("Obj.Location := Point(XA, YA);") == 1


def test_a_sheet_removal_needs_a_condition_and_counts_by_a_fresh_walk():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = src[src.index("Function RowsSGDelete"):src.index("{ UnitStamp_RowsCreate")]
    assert "If OnSheet And (NConds = 0) And (Everything <> 'true') Then" in body
    assert body.index("Comp.RemoveSchObject(Obj);") < body.index("SchLib.RemoveSchObject(Obj);")
    assert body.count("RowsSGFind(Container, ObjId, OnSheet, Kind, SymName, WantPart") == 4
    assert "IntToStr(Before - Remain)" in body
    find = src[src.index("Function RowsSGFind"):src.index("Function RowsSGDelete")]
    # first level only on a sheet: a template's and a part's children are not reached
    assert "RowsSGIter(Container, ObjId, OnSheet)" in find
