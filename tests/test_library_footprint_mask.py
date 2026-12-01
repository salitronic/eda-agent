# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""lib_set_footprint_mask: a footprint's fill and region mask in a PcbLib.

The generic layer resolves a board, never a library in front, so the fill
and region mask it reaches on a board was out of reach in a footprint,
where a library clean-up wants it most. library.set_footprint_mask walks
one footprint's fills and regions (a filtered group walk, each object once)
and writes through the same FillMaskWrite as the board: modes before
values, a value switching its mask to manual, every write read back. Every
value is checked before the library is even looked at, and a value beside
another mode for its own mask refuses the call.

The handler itself is lifted out of the script and run under Free Pascal
against a stand-in library: two footprints, a fill listed twice (as a
footprint lists a new primitive until the next switch), objects on two
layers, one selected. The reader's opt-in mask fields and the tool layer
are checked as well.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent import lengths
from tests.pascal_source import load

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_LIB = SCRIPTS / "Library.pas"
_UTILS = SCRIPTS / "Utils.pas"


def _raw(path: Path, name: str) -> str:
    code = path.read_text(encoding="utf-8", errors="replace")
    start = re.search(r"(?m)^(?:Function|Procedure) %s\b" % name, code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def _fpc() -> str:
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    return fpc


_HEAD = r"""
program libmask;
{$mode delphi}
uses SysUtils, Classes;
type
  TCoord = Integer;
  TLayer = Integer;
  TCoordRect = record X1, Y1, X2, Y2 : Integer; end;
  TStubPrim = class
  public
    ObjectId, Layer, I_ObjectAddress : Integer;
    Selected : Boolean;
    SM, PM, SV, PV : Integer;
    ValueStuck, PE : Boolean;
    Box : TCoordRect;
    function GetState_SolderMaskExpansionMode : Integer;
    function GetState_PasteMaskExpansionMode : Integer;
    procedure SetState_SolderMaskExpansionMode(M : Integer);
    procedure SetState_PasteMaskExpansionMode(M : Integer);
    procedure SetState_SolderMaskExpansion(C : Integer);
    procedure SetState_PasteMaskExpansion(C : Integer);
    function GetState_PasteMaskEnabled : Boolean;
    procedure SetState_PasteMaskEnabled(B : Boolean);
    function GetSV : Integer;
    function GetPV : Integer;
    function BoundingRectangle : TCoordRect;
    property SolderMaskExpansion : Integer read GetSV;
    property PasteMaskExpansion : Integer read GetPV;
  end;
  TStubIter = class
  public
    Items : TList;
    Pos, FilterSet : Integer;
    procedure AddFilter_ObjectSet(S : Integer);
    function FirstPCBObject : TStubPrim;
    function NextPCBObject : TStubPrim;
  end;
  TStubFootprint = class
  public
    Name : String;
    X, Y : Integer;
    Prims : TList;
    function GroupIterator_Create : TStubIter;
    procedure GroupIterator_Destroy(I : TStubIter);
  end;
  TStubBoard = class
  public
    FileName : String;
    procedure ViewManager_FullUpdate;
  end;
  TStubLib = class
  private
    FCurrent : TStubFootprint;
    procedure SetCurrent(F : TStubFootprint);
  public
    Board : TStubBoard;
    Footprints : TList;
    function GetComponentByName(N : String) : TStubFootprint;
    property CurrentComponent : TStubFootprint read FCurrent write SetCurrent;
  end;
  TStubServer = class
  public
    Lib : TStubLib;
    function GetCurrentPCBLibrary : TStubLib;
    procedure SendMessageToRobots(A, B, C, D : Integer);
  end;
  TStubClient = class
  public
    Open : String;
    function GetDocumentByPath(P : String) : TObject;
  end;
  IPCB_Primitive = TStubPrim;
  IPCB_Fill = TStubPrim;
  IPCB_Region = TStubPrim;
  IPCB_GroupIterator = TStubIter;
  IPCB_LibComponent = TStubFootprint;
  IPCB_Library = TStubLib;
  IPCB_Board = TStubBoard;
  IServerDocument = TObject;
const
  eTrackObject = 4; eFillObject = 6; eRegionObject = 11;
  eNoLayer = 0; eTopLayer = 1; eBottomLayer = 32;
  c_Broadcast = 0; PCBM_BeginModify = 1; PCBM_EndModify = 2; c_NoEventData = 0;
var
  Log : String;
  PCBServer : TStubServer;
  Client : TStubClient;

procedure Note(S : String);
begin Log := Log + S + ';'; end;

function TStubPrim.GetState_SolderMaskExpansionMode : Integer; begin Result := SM; end;
function TStubPrim.GetState_PasteMaskExpansionMode : Integer; begin Result := PM; end;
procedure TStubPrim.SetState_SolderMaskExpansionMode(M : Integer);
begin Note('SM' + IntToStr(I_ObjectAddress) + '=' + IntToStr(M)); SM := M; end;
procedure TStubPrim.SetState_PasteMaskExpansionMode(M : Integer);
begin Note('PM' + IntToStr(I_ObjectAddress) + '=' + IntToStr(M)); PM := M; end;
procedure TStubPrim.SetState_SolderMaskExpansion(C : Integer);
begin Note('SV' + IntToStr(I_ObjectAddress) + '=' + IntToStr(C)); if not ValueStuck then SV := C; end;
procedure TStubPrim.SetState_PasteMaskExpansion(C : Integer);
begin Note('PV' + IntToStr(I_ObjectAddress) + '=' + IntToStr(C)); if not ValueStuck then PV := C; end;
function TStubPrim.GetState_PasteMaskEnabled : Boolean; begin Result := PE; end;
procedure TStubPrim.SetState_PasteMaskEnabled(B : Boolean);
begin
  if B then Note('PE' + IntToStr(I_ObjectAddress) + '=1')
  else Note('PE' + IntToStr(I_ObjectAddress) + '=0');
  PE := B;
end;
function TStubPrim.GetSV : Integer; begin Result := SV; end;
function TStubPrim.GetPV : Integer; begin Result := PV; end;
function TStubPrim.BoundingRectangle : TCoordRect; begin Result := Box; end;

procedure TStubIter.AddFilter_ObjectSet(S : Integer); begin FilterSet := S; end;
function TStubIter.FirstPCBObject : TStubPrim; begin Pos := -1; Result := NextPCBObject; end;
function TStubIter.NextPCBObject : TStubPrim;
begin
  Result := nil;
  while Pos + 1 < Items.Count do
  begin
    Inc(Pos);
    if (FilterSet and (1 shl TStubPrim(Items[Pos]).ObjectId)) <> 0 then
    begin
      Result := TStubPrim(Items[Pos]);
      Exit;
    end;
  end;
end;

function TStubFootprint.GroupIterator_Create : TStubIter;
begin Result := TStubIter.Create; Result.Items := Prims; Result.FilterSet := -1; end;
procedure TStubFootprint.GroupIterator_Destroy(I : TStubIter); begin I.Free; end;
procedure TStubBoard.ViewManager_FullUpdate; begin end;
procedure TStubLib.SetCurrent(F : TStubFootprint); begin FCurrent := F; Note('CURRENT=' + F.Name); end;
function TStubLib.GetComponentByName(N : String) : TStubFootprint;
var I : Integer;
begin
  Result := nil;
  for I := 0 to Footprints.Count - 1 do
    if TStubFootprint(Footprints[I]).Name = N then Result := TStubFootprint(Footprints[I]);
end;
function TStubServer.GetCurrentPCBLibrary : TStubLib; begin Note('GETLIB'); Result := Lib; end;
procedure TStubServer.SendMessageToRobots(A, B, C, D : Integer);
begin if C = PCBM_BeginModify then Note('BEGIN' + IntToStr(A)) else Note('END' + IntToStr(A)); end;
function TStubClient.GetDocumentByPath(P : String) : TObject;
begin if UpperCase(P) = UpperCase(Open) then Result := Client else Result := nil; end;

function MkSet(A, B : Integer) : Integer; begin Result := (1 shl A) or (1 shl B); end;
function ExtractJsonValue(Params : String; Key : String) : String;
var P, Q : Integer;
begin
  Result := '';
  P := System.Pos('"' + Key + '":"', Params);
  if P = 0 then Exit;
  P := P + Length(Key) + 4;
  Q := P;
  while (Q <= Length(Params)) and (Params[Q] <> '"') do Inc(Q);
  Result := Copy(Params, P, Q - P);
end;
function BuildErrorResponse(Id, Code, Msg : String) : String; begin Result := 'ERR:' + Code; end;
function BuildSuccessResponse(Id, Data : String) : String; begin Result := 'OK:' + Data; end;
function EscapeJsonString(S : String) : String; begin Result := S; end;
function BoolToJsonStr(B : Boolean) : String; begin if B then Result := 'true' else Result := 'false'; end;
function FloatToJsonStr(V : Double) : String; begin Result := FloatToStr(V); end;
procedure PcbBeginEdit(Dummy : Integer); begin Note('EDIT'); end;
procedure PcbEndEdit(Dummy : Integer); begin Note('ENDEDIT'); end;
procedure MarkDocDirtyByPath(P : String); begin Note('DIRTY'); end;
function PcbLibPathProblem(PcbLib : TStubLib; LibPath : String) : String;
begin
  Result := '';
  if (LibPath <> '') and (UpperCase(LibPath) <> UpperCase(PcbLib.Board.FileName)) then
    Result := 'another library';
end;
function ResolveLayerId(Board : TStubBoard; Name : String) : Integer;
begin
  if Name = 'TopLayer' then Result := eTopLayer
  else if Name = 'BottomLayer' then Result := eBottomLayer
  else Result := eNoLayer;
end;
function ResolveLayerName(Board : TStubBoard; L : Integer) : String;
begin if L = eTopLayer then Result := 'Top Layer' else Result := 'Bottom Layer'; end;
"""

_TAIL = r"""
function Prim(Oid, Addr, Layer : Integer; Sel : Boolean; X1, Y1, X2, Y2 : Integer) : TStubPrim;
begin
  Result := TStubPrim.Create;
  Result.ObjectId := Oid; Result.I_ObjectAddress := Addr; Result.Layer := Layer;
  Result.Selected := Sel; Result.SM := 1; Result.PM := 1; Result.SV := 0; Result.PV := 0;
  Result.ValueStuck := False;
  Result.Box.X1 := X1; Result.Box.Y1 := Y1; Result.Box.X2 := X2; Result.Box.Y2 := Y2;
end;

var
  Lib : TStubLib;
  FA, FB : TStubFootprint;
  Fill1, Rgn1, Fill2, Track, FillB : TStubPrim;

procedure Fresh;
begin
  Lib := TStubLib.Create;
  Lib.Board := TStubBoard.Create;
  Lib.Board.FileName := 'C:\lib\a.PcbLib';
  Lib.Footprints := TList.Create;
  FA := TStubFootprint.Create; FA.Name := 'FA'; FA.X := 1000000; FA.Y := 2000000;
  FB := TStubFootprint.Create; FB.Name := 'FB'; FB.X := 0; FB.Y := 0;
  Lib.Footprints.Add(FA); Lib.Footprints.Add(FB);
  FA.Prims := TList.Create; FB.Prims := TList.Create;
  Fill1 := Prim(eFillObject, 1, eTopLayer, True, 1100000, 2200000, 1500000, 2500000);
  Rgn1 := Prim(eRegionObject, 2, eTopLayer, False, 0, 0, 10000, 10000);
  Fill2 := Prim(eFillObject, 3, eBottomLayer, False, 0, 0, 10000, 10000);
  Track := Prim(eTrackObject, 4, eTopLayer, True, 0, 0, 10000, 10000);
  FillB := Prim(eFillObject, 5, eTopLayer, False, 0, 0, 10000, 10000);
  FA.Prims.Add(Fill1); FA.Prims.Add(Rgn1); FA.Prims.Add(Fill2);
  FA.Prims.Add(Track); FA.Prims.Add(Fill1);
  FB.Prims.Add(FillB);
  Lib.FCurrent := FA;
  PCBServer.Lib := Lib;
  Client.Open := 'C:\lib\a.PcbLib';
  Log := '';
end;

procedure Run(Name, Params : String);
var R : String;
begin
  R := Lib_SetFootprintMask('{' + Params + '}', '1');
  WriteLn(Name, #9, R, #9, Log);
  Log := '';
end;

begin
  DefaultFormatSettings.DecimalSeparator := '.';
  PCBServer := TStubServer.Create;
  Client := TStubClient.Create;
  Fresh; Run('nothing', '"kind":"both"');
  Fresh; Run('bad_kind', '"kind":"pad","solder_mode":"2"');
  Fresh; Run('bad_mode', '"solder_mode":"3"');
  Fresh; Run('bad_value', '"solder_expansion_mils":"abc"');
  Fresh; Run('far_value', '"paste_expansion_mils":"200000"');
  Fresh; Run('contradiction', '"solder_mode":"1","solder_expansion_mils":"3"');
  Fresh; Run('paste_contradiction', '"paste_mode":"0","paste_expansion_mils":"3"');
  Fresh; Run('bad_layer', '"layer":"Nonsense","solder_mode":"2"');
  Fresh; Run('no_footprint', '"footprint_name":"Missing","solder_mode":"2"');
  Fresh; Run('not_open', '"library_path":"C:\lib\b.PcbLib","solder_mode":"2"');
  Fresh; Client.Open := 'C:\lib\b.PcbLib';
  Run('wrong_library', '"library_path":"C:\lib\b.PcbLib","solder_mode":"2"');
  Fresh; Run('fill_top_value', '"kind":"fill","layer":"TopLayer","solder_expansion_mils":"3"');
  Fresh; Fill1.SM := 2;
  Run('selected_modes_first', '"selected":"true","solder_expansion_mils":"-1.5","paste_mode":"0"');
  Fresh; Run('region_all', '"kind":"region","solder_expansion_mils":"1","paste_expansion_mils":"2","solder_mode":"2","paste_mode":"2"');
  Fresh; Rgn1.ValueStuck := True;
  Run('region_not_kept', '"kind":"region","paste_expansion_mils":"2"');
  Fresh; Run('other_footprint', '"footprint_name":"FB","paste_mode":"1"');
  Fresh; Run('both_mode', '"solder_mode":"0"');
end.
"""

_LIFTED_UTILS = ("MilsToCoordF", "CoordToMilsF", "CoordToMM", "IsFloatStr")
_LIFTED_LIB = ("FootprintOriginX", "FootprintOriginY", "PcbLibTarget",
               "FillMaskOwner", "FillMaskIsPaste", "FillMaskModeOf", "FillMaskValueOf",
               "FillMaskWriteMode", "FillMaskWriteValue", "FillMaskPasteOn",
               "FillMaskSetPasteOn", "FillMaskModeOk",
               "FillMaskValueOk", "FillMaskWrite", "FillMaskValueContradicted",
               "FillMaskModeName", "FillMaskLenJson", "FillMaskFieldsJson",
               "FillMaskRowJson", "Lib_SetFootprintMask")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    fpc = _fpc()
    tmp = tmp_path_factory.mktemp("libmask")
    source = "\n".join([_HEAD] + [_raw(_UTILS, n) for n in _LIFTED_UTILS]
                       + [_raw(_LIB, n) for n in _LIFTED_LIB] + [_TAIL])
    path = tmp / "libmask.pas"
    path.write_text(source, encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp / ("libmask.exe" if os.name == "nt" else "libmask")
    out = subprocess.run([str(exe)], capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        name, reply, log = line.split("\t", 2)
        data = json.loads(reply[3:]) if reply.startswith("OK:") else reply
        rows[name] = (data, [x for x in log.split(";") if x])
    assert len(rows) == 17, rows.keys()
    return rows


def _writes(log):
    return [x for x in log if re.match(r"[SP][MV]\d+=", x)]


def test_every_value_is_checked_before_the_library_is_touched(run):
    for case, code in (("nothing", "MISSING_PARAMS"), ("bad_kind", "BAD_PARAM"),
                       ("bad_mode", "BAD_PARAM"), ("bad_value", "BAD_PARAM"),
                       ("far_value", "BAD_PARAM"), ("contradiction", "BAD_PARAM"),
                       ("paste_contradiction", "BAD_PARAM")):
        reply, log = run[case]
        assert reply == "ERR:" + code, case
        assert log == [], (case, log)


def test_a_library_footprint_or_layer_that_is_not_there_writes_nothing(run):
    for case, code in (("bad_layer", "UNKNOWN_LAYER"), ("no_footprint", "NO_FOOTPRINT"),
                       ("not_open", "NOT_OPEN"), ("wrong_library", "WRONG_LIBRARY")):
        reply, log = run[case]
        assert reply == "ERR:" + code, case
        assert _writes(log) == [] and "EDIT" not in log, (case, log)


def test_only_the_asked_fills_and_regions_are_walked_each_once(run):
    reply, log = run["fill_top_value"]
    # Fill1 is listed twice and the track is never a target; the bottom
    # fill and the region are left out by layer and kind.
    assert _writes(log) == ["SM1=2", "SV1=30000"]
    assert reply["matched"] == 1 and reply["changed"] == 1
    assert reply["all_writes_ran"] is True and reply["failed"] == []
    row = reply["objects"][0]
    # The box in mils from the footprint origin (100, 200 mils).
    assert (row["kind"], row["layer"]) == ("fill", "Top Layer")
    assert (row["x1"], row["y1"], row["x2"], row["y2"]) == (10, 20, 50, 50)
    assert (row["solder_mode"], row["solder_expansion"]) == ("manual", 3)
    assert (row["paste_mode"], row["paste_expansion"]) == ("rule", 0)
    # The paste tick is read with the rest; a solder write leaves it alone.
    assert row["paste_enabled"] is False
    assert not [x for x in log if x.startswith("PE")]


def test_modes_go_in_before_values_inside_one_modify(run):
    reply, log = run["selected_modes_first"]
    # Only the selected fill; the paste mode before the solder value, and
    # the value written without a mode switch (already manual).
    assert _writes(log) == ["PM1=0", "SV1=-15000"]
    assert log.index("BEGIN1") < log.index("PM1=0") < log.index("END1")
    assert log.index("EDIT") < log.index("BEGIN1") and log[-2:] == ["ENDEDIT", "DIRTY"]
    assert reply["objects"][0]["paste_mode"] == "none"
    reply, log = run["region_all"]
    assert _writes(log) == ["SM2=2", "PM2=2", "SV2=10000", "PV2=20000"]
    assert reply["matched"] == 1 and reply["changed"] == 1
    # A manual paste turns the paste tick on, after the mode and before the
    # value (Altium saves a manual paste with the tick off as no paste).
    assert log.index("PM2=2") < log.index("PE2=1") < log.index("PV2=20000")
    assert reply["objects"][0]["paste_enabled"] is True


def test_a_value_that_did_not_take_is_named(run):
    reply, log = run["region_not_kept"]
    assert _writes(log) == ["PM2=2", "PV2=20000"]
    assert reply["changed"] == 0 and reply["all_writes_ran"] is False
    assert reply["failed"][0]["not_written"] == ["paste_expansion"]
    assert reply["failed"][0]["kind"] == "region"


def test_a_named_footprint_is_made_current_and_only_it_is_walked(run):
    reply, log = run["other_footprint"]
    assert "CURRENT=FB" in log
    assert _writes(log) == ["PM5=1"]
    assert reply["footprint"] == "FB" and reply["matched"] == 1


def test_both_kinds_by_default(run):
    reply, log = run["both_mode"]
    assert _writes(log) == ["SM1=0", "SM2=0", "SM3=0"]
    assert reply["matched"] == 3
    assert {o["kind"] for o in reply["objects"]} == {"fill", "region"}


# ------------------------------------------------------------ in the source

def _fn(name):
    return load(_LIB)[name]


def test_the_walk_is_filtered_and_brackets_every_object():
    body = _fn("Lib_SetFootprintMask")
    assert "GrpIter.AddFilter_ObjectSet(MkSet(eFillObject, eRegionObject));" in body
    assert "AllObjects" not in body
    assert body.index("PcbBeginEdit(0);") < body.index("Footprint.GroupIterator_Create")
    assert body.index("Footprint.GroupIterator_Destroy(GrpIter);") < body.index(
        "PcbEndEdit(0);")
    assert body.count("PCBM_BeginModify") == body.count("PCBM_EndModify") == 1
    assert "PcbLibTarget(PcbLib, ExtractJsonValue(Params, 'footprint_name'), TargetProblem)" in body
    assert "ResolveLayerId(PcbLib.Board, LayerStr)" in body
    # Writes only through the shared helper.
    assert "SetState_" not in body
    assert body.count("FillMaskWrite(Prim,") == 4


def test_the_values_are_checked_before_the_library_is_read():
    body = _fn("Lib_SetFootprintMask")
    lib = body.index("PCBServer.GetCurrentPCBLibrary")
    for check in ("FillMaskModeOk(", "FillMaskValueOk(", "FillMaskValueContradicted("):
        assert body.index(check) < lib, check


def test_the_reader_adds_the_mask_only_when_asked():
    body = _fn("Lib_GetFootprintPrimitives")
    assert "WithMask := LowerCase(Trim(ExtractJsonValue(Params, 'mask'))) = 'true';" in body
    assert "If WithMask Then Rec := Rec + FillMaskFieldsJson(Region, True);" in body
    assert "If WithMask Then Rec := Rec + FillMaskFieldsJson(FillObj, True);" in body
    assert body.count("FillMaskFieldsJson(") == 2


def test_the_dispatcher_reaches_the_action():
    code = _LIB.read_text(encoding="utf-8", errors="replace")
    assert re.search(r"'set_footprint_mask':\s+Result := Lib_SetFootprintMask\(Params, RequestId\);",
                     code)


# ------------------------------------------------------------ the tool

def _tools(monkeypatch, reply=None):
    sent = []

    class Bridge:
        async def send_command_async(self, command, params, **kw):
            sent.append((command, dict(params)))
            return reply if reply is not None else {"matched": 0}

    import eda_agent.tools.library as library
    monkeypatch.setattr(library, "get_bridge", lambda: Bridge())
    tools = {}

    class Mcp:
        def tool(self):
            def register(fn):
                tools[fn.__name__] = fn
                return fn
            return register

    library.register_library_tools(Mcp())
    return tools, sent


def test_the_tool_sends_modes_as_numbers_and_values_in_mils(monkeypatch):
    tools, sent = _tools(monkeypatch)
    tool = tools["lib_set_footprint_mask"]
    asyncio.run(tool(footprint_name="FP", kind="Fill", layer="TopLayer",
                     selected=True, solder_mode="Manual", solder_expansion=3,
                     paste_mode="none", paste_expansion=-1.5))
    command, params = sent[-1]
    assert command == "library.set_footprint_mask"
    assert params == {"footprint_name": "FP", "kind": "fill", "layer": "TopLayer",
                      "selected": "true", "solder_mode": "2", "paste_mode": "0",
                      "solder_expansion_mils": "3", "paste_expansion_mils": "-1.5"}
    asyncio.run(tool(paste_mode="rule"))
    assert sent[-1][1] == {"kind": "both", "paste_mode": "1"}


def test_the_tool_refuses_before_sending(monkeypatch):
    tools, sent = _tools(monkeypatch)
    tool = tools["lib_set_footprint_mask"]
    for kw in ({}, {"solder_mode": "auto"}, {"paste_mode": "1"},
               {"kind": "pad", "solder_mode": "rule"}):
        out = asyncio.run(tool(**kw))
        assert out["success"] is False, kw
    assert sent == []


def test_the_reader_tool_asks_for_the_mask_only_when_told(monkeypatch):
    tools, sent = _tools(monkeypatch, reply={"body_models": []})
    reader = tools["lib_get_footprint_primitives"]
    asyncio.run(reader("FP"))
    assert "mask" not in sent[-1][1]
    asyncio.run(reader("FP", mask=True))
    assert sent[-1][1]["mask"] == "true"


def test_the_expansions_and_the_box_follow_the_session_unit():
    assert {"solder_expansion", "paste_expansion", "x1", "y2"} <= \
        lengths.plain_lengths("lib_set_footprint_mask")
    assert lengths.native_unit("lib_set_footprint_mask") == "mil"
    args = lengths.args_in("lib_set_footprint_mask",
                           {"solder_expansion": 0.0254, "paste_expansion": -0.0254},
                           "mm", ("solder_expansion", "paste_expansion"))
    assert args == {"solder_expansion": 1, "paste_expansion": -1}
    reply = lengths.reply_in("lib_set_footprint_mask",
                             {"objects": [{"x1": 100, "solder_expansion": 1,
                                           "paste_expansion": -2, "solder_mode": "manual"}]},
                             "mm")
    row = reply["objects"][0]
    assert (row["x1"], row["solder_expansion"], row["paste_expansion"]) == (2.54, 0.0254, -0.0508)
    assert row["solder_mode"] == "manual"


def test_the_guide_points_a_footprint_mask_question_at_the_library_tool():
    from eda_agent.tools.guidance import guidance_for
    for question in ("set the paste mask expansion of the fills in a footprint",
                     "solder mask of a region in a pcblib footprint"):
        out = guidance_for(question, "", "altium")
        first = out["recipes"][0]
        assert "lib_set_footprint_mask" in first["use"], (question, first["task"])
        assert "obj_modify" in [a["tool"] for a in first.get("avoid", [])]
