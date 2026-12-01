# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""rows.create_rows: many pads, vias or tracks in one footprint, each a copy of
one object (``like``) with a row's fields written over it, or a new default
object. A row carries no id: the tool labels the rows 1..N and the reply pairs
each label with the new object's id."""
import asyncio
import re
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
        {"doc": "pcblib", "kind": "pad", "container_guard": "footprint", "fields": [
            {"name": "id", "type": "s"}, {"name": "footprint", "type": "s"},
            {"name": "name", "type": "s", "writable": True},
            {"name": "layer", "type": "s"},
            {"name": "x", "type": "l", "writable": True},
            {"name": "y", "type": "l", "writable": True}]},
        {"doc": "pcblib", "kind": "via", "container_guard": "footprint", "fields": [
            {"name": "id", "type": "s"}, {"name": "footprint", "type": "s"},
            {"name": "x", "type": "l"}, {"name": "y", "type": "l"},
            {"name": "size", "type": "l", "writable": True}]}]}

    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, *a, **k):
        if command == "rows.list_kinds":
            return {"success": True, "data": self.KINDS}
        self.sent.append((command, dict(params)))
        return {"success": True, "data": {"created": 2}}


def _tools(monkeypatch):
    mcp, bridge = _Mcp(), _Bridge()
    monkeypatch.setattr(rows_tools, "get_bridge", lambda: bridge)
    # the kinds are remembered per bridge OBJECT (by id): a stand-in from another
    # test may have had this one's address
    monkeypatch.setattr(rows_tools, "_KINDS", {})
    rows_tools.register_rows_tools(mcp)
    return mcp.tools, bridge


def _rows(text):
    """The rows text as dicts (rows joined by ~~, fields by a backtick)."""
    return [dict(f.split("=", 1) for f in r.split("`")) for r in text.split("~~")]


def test_create_labels_the_rows_and_names_the_footprint(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["rows_create"](kind="pad", footprint="QFN", like="4711", rows=[
        {"name": "A1", "x": 10, "y": 20}, {"name": "A2", "x": 30, "y": 20}]))
    command, params = bridge.sent[-1]
    assert command == "rows.create_rows"
    assert params["doc"] == "pcblib" and params["kind"] == "pad" and params["like"] == "4711"
    sent = _rows(params["rows"])
    assert [r["id"] for r in sent] == ["1", "2"]
    assert all(r["?footprint"] == "QFN" for r in sent)
    assert [r["name"] for r in sent] == ["A1", "A2"]


def test_create_may_set_what_a_write_may_not(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    out = asyncio.run(tools["rows_create"](kind="via", footprint="F", rows=[{"x": 1, "y": 2}]))
    assert out.get("success") is not False and bridge.sent[-1][0] == "rows.create_rows"
    out = asyncio.run(tools["rows_create"](kind="pad", footprint="F",
                                           rows=[{"name": "1", "layer": "TopLayer"}]))
    assert out.get("success") is not False
    sent = len(bridge.sent)
    out = asyncio.run(tools["rows_write"](doc="pcblib", kind="via", rows=[
        {"id": "5", "?footprint": "F", "x": 1}]))
    assert out["success"] is False and "READ_ONLY_FIELD" in out["error"]
    assert len(bridge.sent) == sent


def test_create_refuses_before_sending(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    for kw in ({"kind": "pad", "footprint": "F", "rows": [{"id": "9", "name": "1"}]},
               {"kind": "pad", "footprint": " ", "rows": [{"name": "1"}]},
               {"kind": "pad", "footprint": "F", "rows": []},
               {"kind": "arc", "footprint": "F", "rows": [{"name": "1"}]},
               {"kind": "pad", "footprint": "F", "rows": [{"nope": "1"}]}):
        out = asyncio.run(tools["rows_create"](**kw))
        assert out["success"] is False, kw
    assert bridge.sent == []


def test_the_bridge_routes_create_and_marks_the_same_fields():
    assert "Action = 'create_rows'" in (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    spec = src[src.index("Function RowsCreateSpec"):src.index("Function RowsCreateCopyOf")]
    assert "'|layer:s:r', '|layer:s:w'" in spec          # pad
    assert "'|x:l:r|y:l:r', '|x:l:w|y:l:w'" in spec      # via
    assert {k: rows_tools.create_fields("pcblib", k) for k in ("pad", "via", "track")} == {
        "pad": ("layer",), "via": ("x", "y"), "track": ()}


def test_create_copies_through_an_unplaced_master_and_settles_once():
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = src[src.index("Function RowsPcbLibCreate"):src.index("Function RowsSchLibPinCreateSpec")]
    # the template's reference never leaves its iterator: only its copy does
    finder = src[src.index("Function RowsCreateCopyOf"):src.index("Function RowsPcbLibCreate")]
    assert "Result := Prim.Replicate" in finder
    assert "Master.Replicate" in body
    # nothing is created before every row is checked
    assert body.rindex("nothing was created');") < body.index("PcbBeginEdit(0)")
    assert len(re.findall(r"SettleCurrentFootprint\(0\)", body)) == 1
    assert "PCBM_BeginModify" not in body


def test_only_the_create_unit_adds_objects():
    assert "AttachToCurrentFootprint" in (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    assert "AttachToCurrentFootprint" not in (SCRIPTS / "Rows.pas").read_text(encoding="utf-8")


def test_the_fast_path_converts_only_text_it_has_checked():
    """Altium's converters raise a modal on a number past 32 bits; the fast
    path checks every number character by character first (StrToIntDef,
    tried as a shortcut, measured SLOWER than the check plus StrToInt)."""
    src = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    fast = src[src.index("Function RowsFastInt"):src.index("Function RowsPcbLibCreate")]
    assert "Result := RowsIntStr(V);" in fast
    assert fast.index("RowsIntStr(V)") < fast.index("StrToInt(V)")
    assert "StrToIntDef(" not in fast[fast.index("Begin"):]


def test_the_fast_path_is_for_copies_of_one_row_shape():
    body = (SCRIPTS / "RowsCreate.pas").read_text(encoding="utf-8")
    body = body[body.index("Function RowsPcbLibCreate"):body.index("Function RowsSchLibPinCreateSpec")]
    assert "Fast := Uniform And Eligible And (LikeId <> '');" in body
    # the same fields in the same order: the key list is the first row repeated
    assert "(Keys.Count = NRows * W0)" in body
    assert "StringReplace(Keys.Text, Row0, '', -1) = ''" in body
    # a guard other than the footprint, or a field that is not a place, is not fast
    assert "Else If Copy(Key, 1, 1) = '?' Then Eligible := False" in body


def test_the_short_reply_is_expanded_to_one_result_a_row():
    reply = {"success": True, "data": {"created": 2, "results": [], "ids": ["11", "-", "13"]}}
    out = rows_tools.created_results(reply)["data"]["results"]
    assert out == [{"row": "1", "id": "11", "ok": True}, {"row": "2", "id": "", "ok": False},
                   {"row": "3", "id": "13", "ok": True}]
    full = {"data": {"results": [{"row": "a", "id": "5", "ok": True}], "ids": []}}
    assert rows_tools.created_results(full)["data"]["results"][0]["row"] == "a"


def test_the_guard_is_read_by_column_when_every_row_has_one_shape():
    """A write's container guard was found by NAME in every row (0.17-0.33 s
    a thousand); RowsGuardNames reads it by column when the key list is the
    first row's keys repeated, and says False otherwise so the caller falls
    back to the row-by-row read."""
    core = (SCRIPTS / "RowsCore.pas").read_text(encoding="utf-8")
    fn = core[core.index("Function RowsGuardNames"):core.index("{ RowsVerifyOff")]
    assert "(Keys.Count <> NRows * Width)" in fn
    assert "StringReplace(Keys.Text, Row0, '', -1) <> ''" in fn
    assert "Else If Copy(Key, 1, 1) = '?' Then OtherGuards := True;" in fn
    for unit in ("RowsPadVia.pas", "RowsPcbLib.pas", "RowsPcbLibMore.pas"):
        code = (SCRIPTS / unit).read_text(encoding="utf-8")
        assert "Uni := RowsGuardNames(" in code, unit
        assert "If Not Uni Then" in code, unit


def test_the_light_first_pass_needs_nothing_to_compare():
    """verify=false alone is not enough to skip the look before the write: a
    guard besides the footprint, rows of different shapes, two footprints, or
    a via row that sets its drill or size (the annular-ring check) keep it."""
    code = (SCRIPTS / "RowsPadVia.pas").read_text(encoding="utf-8")
    body = code[code.index("Function RowsPVLibWrite"):]
    assert ("Light := Uni And (Not Verify) And (Not MoreGuards) And (FpNames.Count = 1);"
            in body)
    assert "Chr(10) + 'hole' + Chr(13)" in body and "Chr(10) + 'size' + Chr(13)" in body
    # pass 1 still proves every id is there
    light = body[body.index("If (K >= 0) And Light And (Pass = 1) Then"):]
    assert light.index("Hits.Strings[K] := '1';") < light.index("Else If K >= 0 Then")
