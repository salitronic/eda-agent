# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""AnnotationMatrix: every placed part of a project read as one table and
written back by sheet + place (AnnotationMatrix.pas, the rows kind
project/part, and the proj_annotation_matrix_* tools).

The bridge does not annotate: it reads the state and writes what the caller
worked out. The walks need Altium; their shape is checked in the source: the
reader takes the compiled model and opens no sheet, the writer finds every
row's part before the edit opens, refuses a place with no part or two,
honours the locks, and saves nothing. The client side (ids from places, the
row checks, what is sent) runs here with a stand-in bridge.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from eda_agent.tools import annotation_matrix as amx
from eda_agent.tools import rows as rows_tools
from eda_agent.tools.rows_rules import check_rows

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
UNIT = "AnnotationMatrix.pas"


def _code(unit: str) -> str:
    return (ALTIUM / unit).read_text(encoding="utf-8", errors="replace")


def _strip(body: str) -> str:
    return re.sub(r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ", body, flags=re.S)


def _routine(name: str) -> str:
    code = _code(UNIT)
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return _strip(code[start.start():start.start() + end.end()])


# --- the unit's place -----------------------------------------------------------

def test_the_unit_is_built_stamped_and_routed():
    for f in ("build.py", "lint.py", "Altium_API.PrjScr"):
        assert UNIT in _code(f), f
    build = _code("build.py")
    # after the rows kinds it uses, before Rows.pas which routes to it
    assert build.index("'RowsCore.pas'") < build.index(f"'{UNIT}'") < build.index("'Rows.pas'")
    prjscr = _code("Altium_API.PrjScr")
    assert prjscr.index("DocumentPath=RowsCore.pas") < prjscr.index(f"DocumentPath={UNIT}") \
        < prjscr.index("DocumentPath=Rows.pas")
    status = _code("StatusForm.pas")
    assert "UnitStamp_AnnotationMatrix(0)" in status
    assert "'annotation_matrix': Result := HandleAnnotationMatrixCommand(" in status
    pyproject = (ALTIUM.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert f'"scripts/altium/{UNIT}" = "eda_agent/scripts/{UNIT}"' in pyproject


def test_rows_lists_and_routes_project_part():
    rows = _code("Rows.pas")
    assert "RowsKindJson('project', 'part', ''" in rows
    assert "'project/part': Result := RowsPrjPartRead(Params, RequestId);" in rows
    assert "'project/part': Result := RowsPrjPartWrite(Params, RequestId);" in rows
    assert "project/part" in rows[rows.index("Function RowsBadKind"):]
    assert "project" in rows_tools.DOCS
    assert rows_tools.unit_for("project", "") == "mil"


def test_the_field_table():
    spec = re.search(r"Result := '([^;]*);", _routine("AmxSpec"), re.S)[0]
    spec = "".join(re.findall(r"'([^']*)'", spec))
    fields = dict(f.split(":", 1) for f in spec.split("|"))
    assert list(fields)[:4] == ["id", "sheet", "x", "y"]
    writable = sorted(n for n, t in fields.items() if t.endswith(":w"))
    assert writable == sorted(amx.WRITABLE)
    assert fields["x"] == "l:r" and fields["y"] == "l:r"       # the place is the key


# --- the reader -------------------------------------------------------------------

def test_the_reader_opens_nothing_and_reads_an_open_sheet_from_the_sheet():
    body = _routine("AmxRead")
    for member in ("DM_LogicalDocuments", "DM_Components", "DM_SubParts", "DM_Compile"):
        assert member in body, member
    for opener in ("SchDocByPathLoading", "OpenDocument", "AmxSheetDoc"):
        assert opener not in body, opener
    # an open sheet (found, never loaded) is walked itself, before the model
    found = body.index("SheetDoc := ProjectSheet(Sheet);")
    assert found < body.index("SchIterator_Create") < body.index("DM_ComponentCount")
    # a closed sheet is read from the model, so it is not reported as skipped
    assert "If SheetDoc = Nil Then SheetReadAnotherWay(0);" in body
    assert "SetState_IterationDepth(eIterateFirstLevel)" in body
    assert "AmxKeep(True, Comp" in body and "AmxKeep(False, Nil" in body
    # compile is skipped only when asked
    assert "<> 'false'" in body


def test_an_id_is_the_sheet_and_the_place():
    body = _routine("AmxRead")
    assert "Id := Sheet + '@' + Xs + ',' + Ys;" in body
    assert "Id := Sheet + '@' + AmxSchGet(Comp, 'x'" in body
    assert "Id := Sheet + '@' + AmxSchGet(Comp, 'x'" in _routine("AmxWrite")
    # the path may hold an @: the place starts at the LAST one
    assert "DownTo 1" in _routine("AmxAt")


# --- the writer -------------------------------------------------------------------

def test_every_row_is_found_and_checked_before_the_edit_opens():
    body = _routine("AmxWrite")
    refusal = body.index("parts at that place")
    assert body.index("no part at that place") < refusal
    first_edit = body.index("SchBeginEdit(SheetDoc")
    assert "If Pass = 2 Then SchBeginEdit(SheetDoc" in body
    # pass 1 refuses before pass 2 opens an edit (they share the loop text)
    assert body.index("If Pass = 1 Then", first_edit) > 0
    assert "Hits.Strings[K] <> '1'" in body          # two parts at one place refuse
    assert "'ROWS_REFUSED'" in body


def test_the_writer_walks_parts_only_first_level():
    body = _routine("AmxWrite")
    assert "SetState_IterationDepth(eIterateFirstLevel)" in body
    assert "AddFilter_ObjectSet(MkSet(eSchComponent))" in body


def test_locks_refuse_unless_the_row_writes_the_lock_or_the_call_ignores_them():
    body = _routine("AmxWrite")
    assert "IgnoreLocks" in body and "'ignore_locks'" in body
    assert "AmxRowWrites(FKeys, S, E, 'designator')" in body
    assert "Not AmxRowWrites(FKeys, S, E, 'locked')" in body
    assert "Not AmxRowWrites(FKeys, S, E, 'part_locked')" in body


def test_a_row_already_as_asked_is_not_written_and_every_write_is_read_back():
    body = _routine("AmxWrite")
    assert "Inc(Unchanged)" in body
    assert body.index("Inc(Unchanged)") < body.index("SchBeginModify(Comp)")
    assert "reads '" in body and "after writing" in body
    assert "\"was\":{" in body                         # the was-is list
    assert "RowsWriteReplySkip('project', 'part'" in body


def test_nothing_is_saved():
    code = _strip(_code(UNIT))
    for save in ("SaveDocument", "DoFileSave", ".Save(", "FileSave"):
        assert save not in code, save
    assert "MarkDocDirtyByPath(SchDocPath(SheetDoc))" in _routine("AmxWrite")


def test_the_settings_are_read_through_variants():
    body = _routine("AmxSettings")
    assert "Opt := Doc.DM_AnnotationOptions;" in body
    assert "Annot := Project.DM_GetAnnotationOptions;" in body
    assert re.search(r"Opt, Annot : Variant;", _code(UNIT))
    # GetMatchParam leaves its out parameters empty: only the count is given
    assert "GetMatchParam(" not in body


# --- the client side ----------------------------------------------------------------

def test_a_place_in_mils_is_the_id_in_altium_units():
    assert amx.part_id(r"C:\p\a.SchDoc", 1000, -250.5) == r"C:\p\a.SchDoc@10000000,-2505000"
    # a place converted from mm and back still lands on the same integer
    assert amx.part_id("s", 25.4 / 0.0254 * 0.1, 0) == "s@1000000,0"
    assert amx.part_id("s", 0.57 * 100, 0) == "s@570000,0"         # 56.99999999999999 mil
    with pytest.raises(ValueError):
        amx.part_id("s", "x", 0)


def test_rows_are_named_by_id_or_by_sheet_and_place():
    rows = amx.keyed_rows([
        {"sheet": "s", "x": 100, "y": 200, "designator": "U1"},
        {"id": "s@0,0", "designator": "U2", "?lib_ref": "LM358"},
    ])
    assert rows[0] == {"id": "s@1000000,2000000", "designator": "U1"}
    assert rows[1] == {"id": "s@0,0", "designator": "U2", "?lib_ref": "LM358"}
    with pytest.raises(ValueError, match="by id, or by sheet"):
        amx.keyed_rows([{"designator": "U1"}])
    with pytest.raises(ValueError, match="is not the place"):
        amx.keyed_rows([{"id": "s@1,1", "sheet": "s", "x": 0, "y": 0, "designator": "U1"}])


_ENTRY = {"container_guard": "", "fields": [
    {"name": "id", "type": "s"},
    {"name": "x", "type": "l", "writable": False},
    {"name": "designator", "type": "s", "writable": True},
    {"name": "locked", "type": "b", "writable": True},
    {"name": "part", "type": "i", "writable": True},
    {"name": "part_locked", "type": "b", "writable": True},
    {"name": "lib_ref", "type": "s", "writable": False}]}


@pytest.mark.parametrize("row,code", [
    ({"id": "s@0,0", "designator": "U5", "locked": "true"}, ""),
    ({"id": "s@0,0", "designator": "U?"}, ""),                 # a reset
    ({"id": "s@0,0", "designator": ""}, "BAD_VALUE"),
    ({"id": "s@0,0", "part": "0"}, "BAD_VALUE"),
    ({"id": "s@0,0", "part": "2"}, ""),
    ({"id": "s@0,0", "x": "0"}, "READ_ONLY_FIELD"),           # the place is the key
    ({"id": "s@0,0", "?lib_ref": "LM358"}, "BAD_ROWS"),       # writes nothing
    ({"id": "s@0,0", "colour": "1"}, "BAD_FIELD"),
])
def test_part_rows_are_checked_before_sending(row, code):
    got, _ = check_rows("project", "part", [row], _ENTRY)
    assert got == code


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class _Bridge:
    def __init__(self, workspace=None):
        self.sent = []
        if workspace is not None:
            self.config = SimpleNamespace(workspace_dir=workspace)
        self.tables = []

    async def send_command_async(self, command, params, *a, **k):
        if command == "rows.list_kinds":
            return {"kinds": [{"doc": "project", "kind": "part", **_ENTRY}]}
        self.sent.append((command, dict(params)))
        if "table_file" in params:
            self.tables.append((self.config.workspace_dir / params["table_file"])
                               .read_text(encoding="utf-8-sig"))
        if command == "annotation_matrix.get_state":
            return {"fields": ["id", "x", "designator"],
                    "rows": [["s@10000000,-5000000", 10000000, "U1"]], "count": 1,
                    "more": False, "project": "p.PrjPcb"}
        return {"written": 1, "results": []}


def _tools(monkeypatch, bridge):
    monkeypatch.setattr(amx, "get_bridge", lambda: bridge)
    monkeypatch.setattr(rows_tools, "_KINDS", {})
    mcp = _Mcp()
    amx.register_annotation_matrix_tools(mcp)
    return mcp.tools


def test_get_state_gives_one_dict_per_part_in_mils(monkeypatch):
    bridge = _Bridge()
    tools = _tools(monkeypatch, bridge)
    out = asyncio.run(tools["proj_annotation_matrix_get_state"](
        sheet="Power*", where=["designator~U*"], compile_first=False))
    command, params = bridge.sent[0]
    assert command == "annotation_matrix.get_state"
    assert params["compile"] == "false" and params["sheet"] == "Power*"
    assert params["limit"] == "0"                                # every part by default
    assert out["parts"] == [{"id": "s@10000000,-5000000", "x": 1000.0, "designator": "U1"}]
    assert "rows" not in out and out["project"] == "p.PrjPcb"


def test_set_state_sends_one_table_keyed_by_place(monkeypatch, tmp_path):
    bridge = _Bridge(tmp_path)
    tools = _tools(monkeypatch, bridge)
    asyncio.run(tools["proj_annotation_matrix_set_state"](rows=[
        {"sheet": "s", "x": 100, "y": 0, "designator": "U7", "locked": True},
        {"id": "s@0,0", "designator": "U8", "?lib_ref": "LM358"}], ignore_locks=True))
    command, params = bridge.sent[0]
    assert command == "annotation_matrix.set_state"
    assert params["ignore_locks"] == "true"
    table = bridge.tables[0]
    assert "s@1000000,0" in table and "s@0,0" in table and "?lib_ref" in table
    assert not list(tmp_path.iterdir())                          # the table file is removed


def test_set_state_refuses_before_sending(monkeypatch):
    bridge = _Bridge()
    tools = _tools(monkeypatch, bridge)
    out = asyncio.run(tools["proj_annotation_matrix_set_state"](rows=[
        {"sheet": "s", "x": 0, "y": 0, "designator": ""}]))
    assert out["success"] is False and out["error"].startswith("BAD_VALUE")
    out = asyncio.run(tools["proj_annotation_matrix_set_state"](rows=[{"designator": "U1"}]))
    assert out["success"] is False and "BAD_ROWS" in out["error"]
    assert not bridge.sent
