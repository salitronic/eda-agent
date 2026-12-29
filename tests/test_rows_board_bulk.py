# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""A board's texts and parts as rows kinds, and tracks, arcs and texts made
and removed in bulk on a board and in a footprint."""
import asyncio
from pathlib import Path

from eda_agent.tools import rows as rows_tools

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _w(name, t):
    return {"name": name, "type": t, "writable": True}


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class _Bridge:
    _TRACK = [_w(n, "l") for n in ("x1", "y1", "x2", "y2", "width")] + [_w("layer", "s")]
    KINDS = {"kinds": [
        {"doc": "pcb", "kind": "track", "container_guard": "",
         "fields": [{"name": "id", "type": "s"}, {"name": "net", "type": "s"}] + _TRACK},
        {"doc": "pcblib", "kind": "track", "container_guard": "footprint",
         "fields": [{"name": "id", "type": "s"}, {"name": "footprint", "type": "s"}] + _TRACK},
        {"doc": "pcblib", "kind": "arc", "container_guard": "footprint",
         "fields": [{"name": "id", "type": "s"}, _w("layer", "s"), _w("x", "l"), _w("y", "l"),
                    _w("radius", "l")]},
        {"doc": "pcblib", "kind": "fill", "container_guard": "footprint",
         "fields": [{"name": "id", "type": "s"}, {"name": "layer", "type": "s"}]
         + [{"name": n, "type": "l"} for n in ("left", "bottom", "right", "top")]}]}

    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, *a, **k):
        if command == "rows.list_kinds":
            return {"success": True, "data": self.KINDS}
        self.sent.append((command, dict(params)))
        return {"success": True, "data": {"created": 1, "ids": ["77"]}}


def _tools(monkeypatch):
    mcp, bridge = _Mcp(), _Bridge()
    monkeypatch.setattr(rows_tools, "get_bridge", lambda: bridge)
    monkeypatch.setattr(rows_tools, "_KINDS", {})
    rows_tools.register_rows_tools(mcp)
    return mcp.tools, bridge


def _rows(text):
    return [dict(f.split("=", 1) for f in r.split("`")) for r in text.split("~~")]


def test_the_document_of_a_create_follows_what_the_call_names():
    assert rows_tools.create_doc("track", "", "FP", "") == "pcblib"
    assert rows_tools.create_doc("track", "pcb", "", "") == "pcb"
    assert rows_tools.create_doc("track", "", "", "") == "pcblib"
    assert rows_tools.create_doc("arc", "", "", "SYM") == "schlib"
    assert rows_tools.create_doc("arc", "", "", "") == "sch"
    assert rows_tools.create_doc("pin", "", "", "") == "schlib"
    assert rows_tools.create_fields("pcb", "track") == ("net",)


def test_a_board_track_is_created_with_its_net_and_no_guard(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    row = {"layer": "TopLayer", "x1": 0, "y1": 0, "x2": 10, "y2": 0, "width": 8, "net": "GND"}
    out = asyncio.run(tools["rows_create"](kind="track", doc="pcb", rows=[row], units="mil"))
    command, params = bridge.sent[-1]
    assert (command, params["doc"], params["kind"]) == ("rows.create_rows", "pcb", "track")
    sent = _rows(params["rows"])
    assert sent[0]["net"] == "GND" and not any(k.startswith("?") for k in sent[0])
    assert out["data"]["results"] == [{"row": "1", "id": "77", "ok": True}]
    # a copy template is for footprints and pins only
    out = asyncio.run(tools["rows_create"](kind="track", doc="pcb", like="5", rows=[row]))
    assert out["success"] is False
    # a footprint track may not name a net
    out = asyncio.run(tools["rows_create"](kind="track", footprint="FP", rows=[row]))
    assert out["success"] is False


def test_board_and_footprint_removals_are_scoped(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    assert asyncio.run(tools["rows_delete"](doc="pcb", kind="track"))["success"] is False
    assert asyncio.run(tools["rows_delete"](doc="pcblib", kind="track"))["success"] is False
    assert bridge.sent == []
    asyncio.run(tools["rows_delete"](doc="pcb", kind="track", scope={"layer": "Mechanical1"}))
    params = bridge.sent[-1][1]
    assert params["layer"] == "Mechanical1" and "all" not in params
    asyncio.run(tools["rows_delete"](doc="pcb", kind="track", everything=True))
    assert bridge.sent[-1][1]["all"] == "true"
    asyncio.run(tools["rows_delete"](doc="pcblib", kind="arc", footprint="FP", layer="TopOverlay"))
    params = bridge.sent[-1][1]
    assert (params["footprint"], params["layer"]) == ("FP", "TopOverlay")


def test_the_bridge_has_the_board_text_and_part_kinds():
    rows = (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    for kind in ("text", "part"):
        assert f"'pcb/{kind}':     Result := RowsPcbRead('{kind}', Params, RequestId);" in rows
        assert f"'pcb/{kind}':     Result := RowsPcbWrite('{kind}', Params, RequestId);" in rows
    src = (SCRIPTS / "RowsPcb.pas").read_text(encoding="utf-8")
    text_set = src[src.index("Function RowsPcbTextSet"):src.index("Function RowsPcbPartSet")]
    # a designator is never renamed; a turn is followed by the zero move (#305)
    assert "If Txt.IsDesignator Then Result := False" in text_set
    turn = text_set.index("Txt.Rotation := RowsAngleDeg(Value);")
    assert turn < text_set.index("Txt.MoveByXY(0, 0);", turn)
    part_set = src[src.index("Function RowsPcbPartSet"):src.index("{ One field of a board track or arc")]
    # a part is MOVED (assigning x leaves its pads behind); a union goes to all it owns
    assert "Comp.MoveByXY(Delta, 0);" in part_set and "Comp.x :=" not in part_set
    assert "PCBSetComponentUnion(Comp, N);" in part_set
    walk = src[src.index("Function RowsPcbWalk"):src.index("Function RowsPcbScope(")]
    assert "Try Txt := Comp.Name; Except Txt := Nil; End;" in walk


def test_removals_never_take_what_a_part_or_a_pour_owns():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    board = src[src.index("Function RowsPcbDelete"):src.index("{ UnitStamp_RowsCreate")]
    assert "OwnerWant := 'free';" in board and "PouredWant := 'exclude';" in board
    assert "And (Everything <> 'true') Then" in board
    assert board.count("'collect'") == 2          # the find, and the count after
    lib = src[src.index("Function RowsPcbLibDelete("):src.index("Function RowsPcbCreateSpec")]
    # the footprint is off screen while it loses objects, and comes back
    assert lib.index("FootprintToHoldFocus(PcbLib, Target, TempMade)") < lib.index(
        "Target.RemovePCBObject(Prim);")
    assert "PcbLib.SetState_CurrentComponent(Target);" in lib
    assert "PCBServer.DestroyPCBLibComp(Holder);" in lib
    # removed while its iterator is open
    assert lib.index("Target.RemovePCBObject(Prim);") < lib.index(
        "Target.GroupIterator_Destroy(GrpIter);", lib.index("Target.RemovePCBObject(Prim);"))


def test_an_outline_carries_its_arcs_as_sweeps():
    wire = rows_tools.to_wire("outline", "o", [[0, 0], [10, 0, 90], [10, 10], [0, 10, -45.5]], "mil")
    assert wire == "0,0;100000,0,900000;100000,100000;0,100000,-455000"
    assert rows_tools.from_wire("o", wire, "mil") == [
        [0.0, 0.0, 0.0], [10.0, 0.0, 90.0], [10.0, 10.0, 0.0], [0.0, 10.0, -45.5]]
    assert rows_tools.to_wire("outline", "o", "0,0;1,0;1,1", "coord") == "0,0;1,0;1,1"
    for bad in ([[0, 0], [1, 1]], [[0, 0], [1, 0, 360], [1, 1]], [[0, 0, 1, 2], [1, 0], [1, 1]]):
        try:
            rows_tools.to_wire("outline", "o", bad, "mil")
        except ValueError:
            continue
        raise AssertionError(bad)


def test_regions_are_made_and_removed_on_a_board_and_in_a_footprint():
    for doc in ("pcb", "pcblib"):
        assert (doc, "region") in rows_tools.CREATE_PAIRS
        assert (doc, "region") in rows_tools.DELETE_KINDS
    rows = (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    assert "'pcb/region':   Result := RowsPcbRead('region', Params, RequestId);" in rows
    assert "'pcblib/region': Result := RowsPcbLibMoreWrite(Params, RequestId, 'region');" in rows
    core = (SCRIPTS / "RowsCore.pas").read_text(encoding="utf-8")
    apply = core[core.index("Function RowsOutlineApply"):core.index("Function RowsRegionOwnGet")]
    # all straight on a fresh region: the plain contour; else shape segments,
    # checked before the shape is touched, the contour made from the shape last
    assert "If (Not AnyArc) And (Have = 0) Then" in apply
    assert apply.index("Result := False;", apply.index("every arc can be built")) < apply.index(
        "Region.ShapeSegmentCount := 0;")
    assert apply.index("Region.ShapeSegments[I - 1] := Seg;") < apply.index(
        "Region.UpdateContourFromShape(True);")
    create = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    assert create.count("a new region needs outline=;") == 2


def test_footprint_fills_and_a_box_narrow_a_removal(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    assert ("pcblib", "fill") in rows_tools.DELETE_KINDS
    assert ("pcb", "fill") not in rows_tools.DELETE_KINDS
    # a footprint scope is the box alone: layer and footprint are arguments
    out = asyncio.run(tools["rows_delete"](doc="pcblib", kind="fill", footprint="FP",
                                           scope={"layer": "TopPaste"}))
    assert out["success"] is False and bridge.sent == []
    asyncio.run(tools["rows_delete"](doc="pcblib", kind="fill", footprint="FP",
                                     layer="TopPaste", scope={"bounds": [-1, -2.5, 1, 2.5]}))
    command, params = bridge.sent[-1]
    assert (command, params["kind"], params["layer"]) == ("rows.delete_rows", "fill", "TopPaste")
    # millimetres (the footprint default) to coordinates: 1 mm = 39.37 mil
    assert params["bounds"] == "-393701,-984252,393701,984252"


def test_the_bridge_reads_and_removes_footprint_fills_inside_a_box():
    rows = (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    assert "RowsKindJson('pcblib', 'fill', 'footprint', LibScope, RowsPcbLibFillSpec(0))" in rows
    assert "'pcblib/fill':  Result := RowsPcbLibMoreRead(Params, RequestId, 'fill');" in rows
    delete = rows[rows.index("Action = 'delete_rows'"):]
    assert delete.index("(Key = 'pcblib/fill')") < delete.index("RowsPcbLibDelete(Kind")
    assert "'pcblib/fill': Result := RowsPcbLibMoreWrite" not in rows
    more = (SCRIPTS / "RowsPcbLibMore.pas").read_text(encoding="utf-8")
    spec = more[more.index("Function RowsPcbLibFillSpec"):more.index("Function RowsPcbLibMoreSpec")]
    assert ":w" not in spec                       # read only
    assert "Else If Kind = 'fill' Then Result := eFillObject" in more
    setter = more[more.index("Function RowsPcbLibMoreSet"):more.index("Procedure RowsPcbLibMoreRefresh")]
    assert setter.index("If Kind = 'fill' Then") < setter.index("Txt := Prim;")
    get = more[more.index("Function RowsPcbLibFillGet"):more.index("Function RowsPcbLibMoreGet")]
    assert "RowsLen(L - XOrg, Units)" in get and "RowsLen(T - YOrg, Units)" in get
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    lib = src[src.index("Function RowsPcbLibDeleteKeeps"):src.index("Function RowsPcbCreateSpec")]
    assert "Else If Kind = 'fill' Then ObjKind := eFillObject" in lib
    # the box is from the footprint origin, as every footprint reader gives it
    assert "L := Rect.Left - XOrg;" in lib and "T := Rect.Top - YOrg;" in lib
    assert "If Not RowsBoxesTouch(L, B, R, T, BL, BB, BR, BT) Then Exit;" in lib
    assert "RowsParseBounds(BoundsStr, 'coord', BL, BB, BR, BT)" in lib
    # the origin is read once the footprint is off screen: read while it was
    # current it is the library board's, 50000 mil off the objects' frame
    assert lib.index("PcbLib.SetState_CurrentComponent(Holder);") < lib.index(
        "Try XOrg := Target.X; Except End;")
    # the counter, the count before, the removal walk and the count after
    assert lib.count("HasBounds, BL, BB, BR, BT)") == 4
