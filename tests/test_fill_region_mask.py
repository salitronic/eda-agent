# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""A fill's and a region's solder and paste mask, and IsFreePrimitive.

Altium's Properties panel gives a fill and a region a Solder Mask Expansion
and a Paste Mask Expansion, each none, from the rule or manual with a value.
The generic layer read and wrote the mask modes on pads and vias only, so
obj_query and obj_modify could not reach them on the two objects a
designer draws mask openings and paste windows with.

The ORDER is the risk. A value counts only in manual mode, so the mode goes
in first, a value written while the mode is anything else switches it to
manual, and in one set string the modes are applied before the values
whatever order the caller gave. An old script that assigned the expansion
on a fill stopped Altium with an access violation, so the value goes in
through its SetState_ setter only, inside one routine.

The paste mask has an on / off of its own (PasteMaskEnabled, the tick
beside the value in the Properties panel). Measured on AD 26.12: a manual
paste written with the tick off read back manual, but Altium saved it as
no paste mask. So a manual paste write turns the tick on and reads it back.

The decision code (FillMaskWrite and the set-string ordering) is lifted
out of the script and run under Free Pascal against a stand-in object
that records every write in order; the rest is checked in the source.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.pascal_source import load

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_UNIT = SCRIPTS / "PCBGeneric.pas"
#: The shared helpers live in Library.pas, which builds before PCBGeneric.pas
#: so the generic layer and library.set_footprint_mask both reach them.
_LIB = SCRIPTS / "Library.pas"
_UTILS = SCRIPTS / "Utils.pas"
_NAMES = ("SolderMaskExpansionMode", "PasteMaskExpansionMode",
          "SolderMaskExpansion", "PasteMaskExpansion", "PasteMaskEnabled")


def _fn(name: str) -> str:
    return load(_UNIT, minimum=20)[name]


def _helper(name: str) -> str:
    return load(_LIB)[name]


def _raw(path: Path, name: str) -> str:
    """The routine as written, comments and all, header to its End;."""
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


# ------------------------------------------------------------ under fpc

_HARNESS_HEAD = r"""
program fillmask;
{$mode delphi}
uses SysUtils;
type
  TCoord = Integer;
  TStubPrim = class
  public
    ObjectId : Integer;
    SM, PM, SV, PV : Integer;
    ModeStuck, ValueStuck, PE, PEStuck : Boolean;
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
    property SolderMaskExpansion : Integer read GetSV;
    property PasteMaskExpansion : Integer read GetPV;
  end;
  IPCB_Primitive = TStubPrim;
  IPCB_Fill = TStubPrim;
  IPCB_Region = TStubPrim;
const
  ePadObject = 2; eViaObject = 3; eTrackObject = 4; eFillObject = 6;
  eRegionObject = 11;
var
  Log : String;

procedure Note(S : String);
begin
  Log := Log + S + ';';
end;

function TStubPrim.GetState_SolderMaskExpansionMode : Integer;
begin Result := SM; end;
function TStubPrim.GetState_PasteMaskExpansionMode : Integer;
begin Result := PM; end;
procedure TStubPrim.SetState_SolderMaskExpansionMode(M : Integer);
begin Note('SM=' + IntToStr(M)); if not ModeStuck then SM := M; end;
procedure TStubPrim.SetState_PasteMaskExpansionMode(M : Integer);
begin Note('PM=' + IntToStr(M)); if not ModeStuck then PM := M; end;
procedure TStubPrim.SetState_SolderMaskExpansion(C : Integer);
begin Note('SV=' + IntToStr(C)); if not ValueStuck then SV := C; end;
procedure TStubPrim.SetState_PasteMaskExpansion(C : Integer);
begin Note('PV=' + IntToStr(C)); if not ValueStuck then PV := C; end;
function TStubPrim.GetState_PasteMaskEnabled : Boolean;
begin Result := PE; end;
procedure TStubPrim.SetState_PasteMaskEnabled(B : Boolean);
begin
  if B then Note('PE=1') else Note('PE=0');
  if not PEStuck then PE := B;
end;
function TStubPrim.GetSV : Integer;
begin Result := SV; end;
function TStubPrim.GetPV : Integer;
begin Result := PV; end;

function FloatToJsonStr(V : Double) : String;
begin Result := FloatToStr(V); end;

procedure NotePropertyDiag(Kind : String; PropName : String);
begin Note(Kind + ':' + PropName); end;

function SetPCBProperty(Obj : IPCB_Primitive; PropName : String; Value : String) : Integer;
begin Note('set:' + PropName + '=' + Value); Result := 1; end;

function PCBSetMask(Obj : IPCB_Primitive; PropName : String; Value : String) : Boolean;
begin Result := False; end;
"""

_HARNESS_TAIL = r"""
function Make(Oid, SM, PM, SV, PV : Integer) : TStubPrim;
begin
  Result := TStubPrim.Create;
  Result.ObjectId := Oid;
  Result.SM := SM; Result.PM := PM; Result.SV := SV; Result.PV := PV;
  Result.ModeStuck := False; Result.ValueStuck := False;
  Result.PE := False; Result.PEStuck := False;
end;

procedure Show(Name : String; R : Integer);
begin
  WriteLn(Name, '|', R, '|', Log);
  Log := '';
end;

procedure ShowS(Name : String; S : String);
begin
  WriteLn(Name, '|', S, '|', Log);
  Log := '';
end;

procedure Applied(Name : String; P : TStubPrim; SetStr : String);
begin
  ApplySetPropertiesPCB(P, SetStr);
  WriteLn(Name, '|0|', Log);
  Log := '';
end;

var P : TStubPrim;
begin
  DefaultFormatSettings.DecimalSeparator := '.';
  Log := '';
  P := Make(eFillObject, 1, 1, 0, 0);
  Show('value_switches_mode', FillMaskWrite(P, 'SolderMaskExpansion', '3'));
  Show('value_in_manual', FillMaskWrite(P, 'SolderMaskExpansion', '-1.5'));
  ShowS('read_value', FillMaskRead(P, 'SolderMaskExpansion'));
  ShowS('read_mode', FillMaskRead(P, 'SolderMaskExpansionMode'));
  Show('paste_mode', FillMaskWrite(P, 'PasteMaskExpansionMode', '0'));
  ShowS('read_paste_mode', FillMaskRead(P, 'PasteMaskExpansionMode'));
  Show('paste_value', FillMaskWrite(P, 'PasteMaskExpansion', '-2'));
  Show('mode_too_big', FillMaskWrite(P, 'SolderMaskExpansionMode', '3'));
  Show('mode_fraction', FillMaskWrite(P, 'SolderMaskExpansionMode', '1.5'));
  Show('mode_negative', FillMaskWrite(P, 'PasteMaskExpansionMode', '-1'));
  Show('mode_text', FillMaskWrite(P, 'PasteMaskExpansionMode', 'rule'));
  Show('value_text', FillMaskWrite(P, 'SolderMaskExpansion', 'abc'));
  Show('value_far', FillMaskWrite(P, 'SolderMaskExpansion', '200000'));
  P := Make(eFillObject, 1, 1, 0, 0);
  P.ValueStuck := True;
  Show('value_not_kept', FillMaskWrite(P, 'PasteMaskExpansion', '4'));
  P := Make(eFillObject, 1, 1, 0, 0);
  P.ModeStuck := True;
  Show('mode_not_kept', FillMaskWrite(P, 'SolderMaskExpansion', '4'));
  Show('mode_not_kept_mode', FillMaskWrite(P, 'SolderMaskExpansionMode', '0'));
  P := Make(eRegionObject, 0, 1, 0, 0);
  Show('region_value', FillMaskWrite(P, 'PasteMaskExpansion', '2.5'));
  Show('region_mode', FillMaskWrite(P, 'SolderMaskExpansionMode', '2'));
  P := Make(eFillObject, 1, 1, 0, 0);
  Show('paste_manual_mode', FillMaskWrite(P, 'PasteMaskExpansionMode', '2'));
  ShowS('paste_tick_read', FillMaskRead(P, 'PasteMaskEnabled'));
  Show('paste_value_ticked', FillMaskWrite(P, 'PasteMaskExpansion', '1'));
  Show('paste_rule_mode', FillMaskWrite(P, 'PasteMaskExpansionMode', '1'));
  Show('tick_off', FillMaskWrite(P, 'PasteMaskEnabled', 'False'));
  ShowS('tick_off_read', FillMaskRead(P, 'PasteMaskEnabled'));
  Show('tick_on', FillMaskWrite(P, 'PasteMaskEnabled', ' true '));
  Show('tick_text', FillMaskWrite(P, 'PasteMaskEnabled', 'maybe'));
  P := Make(eFillObject, 1, 1, 0, 0);
  P.PEStuck := True;
  Show('tick_not_kept_mode', FillMaskWrite(P, 'PasteMaskExpansionMode', '2'));
  Show('tick_not_kept_value', FillMaskWrite(P, 'PasteMaskExpansion', '3'));
  Show('tick_not_kept_name', FillMaskWrite(P, 'PasteMaskEnabled', 'true'));
  P := Make(eFillObject, 2, 1, 0, 0);
  Show('solder_manual_no_tick', FillMaskWrite(P, 'SolderMaskExpansionMode', '2'));
  P := Make(eTrackObject, 1, 1, 0, 0);
  Show('track', FillMaskWrite(P, 'SolderMaskExpansion', '3'));
  Show('track_tick', FillMaskWrite(P, 'PasteMaskEnabled', 'true'));
  ShowS('track_read', FillMaskRead(P, 'SolderMaskExpansion'));
  P := Make(eFillObject, 1, 1, 0, 0);
  Applied('fill_mode_first', P, 'SolderMaskExpansion=3|SolderMaskExpansionMode=2');
  Applied('fill_contradiction', P,
    'PasteMaskExpansion=-2|Layer=TopLayer|PasteMaskExpansionMode=1');
  Applied('fill_both_manual', P, 'PasteMaskExpansionMode=2|PasteMaskExpansion=1');
  Applied('fill_other_mask', P, 'SolderMaskExpansionMode=0|PasteMaskExpansion=1');
  Applied('fill_no_mode', P, 'Layer=TopLayer|SolderMaskExpansion=3');
  P := Make(eRegionObject, 1, 1, 0, 0);
  Applied('region_mode_first', P, 'PasteMaskExpansion=2|PasteMaskExpansionMode=2');
  P := Make(eTrackObject, 1, 1, 0, 0);
  Applied('track_order_kept', P, 'SolderMaskExpansion=3|SolderMaskExpansionMode=2');
  P := Make(ePadObject, 1, 1, 0, 0);
  Applied('pad_order_kept', P, 'SolderMaskExpansion=3|SolderMaskExpansionMode=0');
end.
"""

_LIFTED = ("FillMaskOwner", "FillMaskIsPaste", "FillMaskModeOf", "FillMaskValueOf",
           "FillMaskWriteMode", "FillMaskWriteValue", "FillMaskPasteOn",
           "FillMaskSetPasteOn", "FillMaskRead",
           "FillMaskModeOk", "FillMaskValueOk", "FillMaskWrite",
           "FillMaskValueContradicted")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    fpc = _fpc()
    tmp = tmp_path_factory.mktemp("fillmask")
    source = "\n".join(
        [_HARNESS_HEAD, _raw(_UTILS, "MilsToCoordF"), _raw(_UTILS, "CoordToMilsF"),
         _raw(_UTILS, "IsFloatStr"), _raw(_UTILS, "BoolToJsonStr")]
        + [_raw(_LIB, n) for n in _LIFTED] + [_raw(_UNIT, "ApplySetPropertiesPCB"),
                                              _HARNESS_TAIL])
    path = tmp / "fillmask.pas"
    path.write_text(source, encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp / ("fillmask.exe" if os.name == "nt" else "fillmask")
    out = subprocess.run([str(exe)], capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        name, result, log = line.split("|", 2)
        rows[name] = (result, [x for x in log.split(";") if x])
    return rows


def test_a_value_switches_the_mode_to_manual_before_it_is_written(run):
    # 3 mil = 30000 coordinates; the mode was 1 (the rule).
    assert run["value_switches_mode"] == ("1", ["SM=2", "SV=30000"])
    # Already manual: the value alone, negative allowed.
    assert run["value_in_manual"] == ("1", ["SV=-15000"])
    assert run["read_value"][0] == "-1.5"
    assert run["read_mode"][0] == "2"


def test_a_mode_is_written_alone_and_read_back(run):
    assert run["paste_mode"] == ("1", ["PM=0"])
    assert run["read_paste_mode"][0] == "0"
    # From no mask, a paste value goes manual first, then the paste tick
    # on, then the value.
    assert run["paste_value"] == ("1", ["PM=2", "PE=1", "PV=-20000"])


def test_a_bad_mode_or_value_writes_nothing(run):
    for case in ("mode_too_big", "mode_fraction", "mode_negative", "mode_text",
                 "value_text", "value_far"):
        assert run[case] == ("-1", []), case


def test_a_write_that_did_not_take_is_refused(run):
    assert run["value_not_kept"] == ("-1", ["PM=2", "PE=1", "PV=40000"])
    # The mode did not go manual: the value is never written.
    assert run["mode_not_kept"] == ("-1", ["SM=2"])
    assert run["mode_not_kept_mode"] == ("-1", ["SM=0"])


def test_a_region_takes_the_same_route(run):
    assert run["region_value"] == ("1", ["PM=2", "PE=1", "PV=25000"])
    assert run["region_mode"] == ("1", ["SM=2"])


def test_any_other_object_is_left_alone(run):
    assert run["track"] == ("-1", [])
    assert run["track_read"] == ("", [])
    assert run["track_tick"] == ("-1", [])


def test_a_manual_paste_turns_the_paste_tick_on(run):
    # Altium saves a manual paste with the tick off as no paste mask.
    assert run["paste_manual_mode"] == ("1", ["PM=2", "PE=1"])
    assert run["paste_tick_read"][0] == "true"
    # Already manual and ticked: the value alone.
    assert run["paste_value_ticked"] == ("1", ["PV=10000"])
    # The rule and the solder mask leave the tick alone.
    assert run["paste_rule_mode"] == ("1", ["PM=1"])
    assert run["solder_manual_no_tick"] == ("1", ["SM=2"])


def test_the_paste_tick_is_read_and_written_by_its_own_name(run):
    assert run["tick_off"] == ("1", ["PE=0"])
    assert run["tick_off_read"][0] == "false"
    assert run["tick_on"] == ("1", ["PE=1"])
    assert run["tick_text"] == ("-1", [])


def test_a_paste_tick_that_does_not_take_is_refused(run):
    assert run["tick_not_kept_mode"] == ("-1", ["PM=2", "PE=1"])
    # The tick did not take: the value is never written.
    assert run["tick_not_kept_value"] == ("-1", ["PE=1"])
    assert run["tick_not_kept_name"] == ("-1", ["PE=1"])


def test_in_a_set_string_the_modes_go_in_first_on_a_fill_or_region(run):
    assert run["fill_mode_first"][1] == ["set:SolderMaskExpansionMode=2",
                                         "set:SolderMaskExpansion=3"]
    assert run["region_mode_first"][1] == ["set:PasteMaskExpansionMode=2",
                                           "set:PasteMaskExpansion=2"]
    assert run["fill_both_manual"][1] == ["set:PasteMaskExpansionMode=2",
                                          "set:PasteMaskExpansion=1"]
    # The rest keeps the caller's order.
    assert run["fill_no_mode"][1] == ["set:Layer=TopLayer",
                                      "set:SolderMaskExpansion=3"]


def test_a_value_beside_another_mode_for_its_mask_is_refused(run):
    assert run["fill_contradiction"][1] == ["set:PasteMaskExpansionMode=1",
                                            "failed:PasteMaskExpansion",
                                            "set:Layer=TopLayer"]
    # A mode for the other mask is no contradiction.
    assert run["fill_other_mask"][1] == ["set:SolderMaskExpansionMode=0",
                                         "set:PasteMaskExpansion=1"]


def test_every_other_object_keeps_the_callers_order(run):
    assert run["track_order_kept"][1] == ["set:SolderMaskExpansion=3",
                                          "set:SolderMaskExpansionMode=2"]
    assert run["pad_order_kept"][1] == ["set:SolderMaskExpansion=3",
                                        "set:SolderMaskExpansionMode=0"]


# ------------------------------------------------------------ in the source

def _branch(body: str, kind: str) -> str:
    """The part of a FillMask routine that a fill or a region takes."""
    start = body.index(f"If Obj.ObjectId = {kind} Then")
    rest = body[start + 10:]
    nxt = rest.find("Else If Obj.ObjectId")
    return rest if nxt < 0 else rest[:nxt]


def test_a_fill_and_a_region_each_go_through_their_own_interface():
    for name in ("FillMaskModeOf", "FillMaskValueOf", "FillMaskWriteMode",
                 "FillMaskWriteValue", "FillMaskPasteOn", "FillMaskSetPasteOn"):
        body = _helper(name)
        assert re.search(r"Fill\s*:\s*IPCB_Fill;", body), name
        assert re.search(r"Rgn\s*:\s*IPCB_Region;", body), name
        assert "IPCB_Primitive2" not in body, name
        fill, region = _branch(body, "eFillObject"), _branch(body, "eRegionObject")
        assert "Fill := Obj;" in fill and "Rgn." not in fill, name
        assert "Rgn := Obj;" in region and "Fill." not in region, name


def test_the_value_goes_in_through_its_setter_only():
    write = _helper("FillMaskWriteValue")
    for who in ("Fill", "Rgn"):
        assert f"{who}.SetState_SolderMaskExpansion(C);" in write
        assert f"{who}.SetState_PasteMaskExpansion(C);" in write
    modes = _helper("FillMaskWriteMode")
    for who in ("Fill", "Rgn"):
        assert f"{who}.SetState_SolderMaskExpansionMode(M);" in modes
        assert f"{who}.SetState_PasteMaskExpansionMode(M);" in modes
    # The assignment that stopped Altium: nowhere in either unit, on any
    # object; only a pad cache record (Cache, PadCache) takes one.
    code = "\n".join(list(load(_UNIT, minimum=20).values())
                     + list(load(_LIB).values()))
    seen = 0
    for line in code.splitlines():
        if re.search(r"\.\s*(?:SolderMask|PasteMask)Expansion\s*:=", line):
            seen += 1
            assert re.match(r"\s*\w*Cache\.", line, re.I), line
    assert seen, "the scan found no cache write at all; it reads nothing"
    # Only the two routines write; FillMaskWrite goes through them.
    body = _helper("FillMaskWrite")
    assert "SetState_" not in body
    assert "FillMaskWriteMode(Obj, Paste, 2);" in body
    assert body.index("FillMaskWriteMode(Obj, Paste, 2);") < body.index(
        "FillMaskWriteValue(Obj, Paste, C);")


def test_the_modes_are_read_by_their_getters():
    body = _helper("FillMaskModeOf")
    for who in ("Fill", "Rgn"):
        assert f"{who}.GetState_SolderMaskExpansionMode;" in body
        assert f"{who}.GetState_PasteMaskExpansionMode;" in body


def test_the_getter_and_setter_ask_by_object_first():
    getter = _fn("GetPCBProperty")
    route = getter.index("FillMaskOwner(Oid) And FillMaskProperty(PropName)")
    assert route < getter.index("Result := PCBGetMask(Obj, PropName)")
    assert route < getter.index("ExtraPCBPropertyOwner(PropName) > 0")
    assert "Result := FillMaskRead(Obj, PropName)" in getter[route:route + 200]
    setter = _fn("SetPCBProperty")
    route = setter.index("FillMaskOwner(Oid) And FillMaskProperty(PropName)")
    assert route < setter.index("PCBSetMask(Obj, PropName, Value)")
    assert route < setter.index("ExtraPCBPropertyOwner(PropName) > 0")
    assert "If FillMaskWrite(Obj, PropName, Value) < 0 Then Refused := True;" in \
        setter[route:route + 300]
    owner = _helper("FillMaskOwner")
    assert "(Oid = eFillObject) Or (Oid = eRegionObject)" in owner
    names = _helper("FillMaskProperty")
    for name in _NAMES:
        assert f"(PropName = '{name}')" in names, name


def test_pads_and_vias_keep_their_own_mask_routes():
    fits = _fn("ExtraPCBPropertyFits")
    assert "((Owner = 1) And ((Oid = ePadObject) Or (Oid = eViaObject)))" in fits
    mask = _fn("PCBSetMask")
    assert "Else If Obj.ObjectId = ePadObject Then" in mask


def test_the_new_names_are_known_listed_and_lengths():
    known = _fn("IsKnownPCBProperty")
    listed = _fn("KnownPCBPropertyList")
    lengths = _fn("IsLengthProperty")
    for name in ("PasteMaskExpansion", "IsFreePrimitive"):
        assert f"(PropName = '{name}')" in known, name
        assert f"{name}," in listed, name
    assert "(PropName = 'PasteMaskExpansion')" in lengths
    for name in ("SolderMaskExpansionMode", "PasteMaskExpansionMode"):
        assert name in listed, name


def test_is_free_primitive_is_read_on_any_object_and_never_written():
    getter = _fn("GetPCBProperty")
    branch = getter[getter.index("PropName = 'IsFreePrimitive' Then"):]
    branch = branch[:branch.index("Else If")]
    assert "FreeFlag := Obj.IsFreePrimitive;" in branch
    assert "Oid" not in branch, "no object kind is needed to ask it"
    setter = _fn("SetPCBProperty")
    branch = setter[setter.index("PropName = 'IsFreePrimitive' Then"):]
    branch = branch[:branch.index("Else If")]
    assert "NotePropertyDiag('failed', PropName);" in branch
    assert "Result := -1;" in branch
    assert "Obj.IsFreePrimitive" not in setter


def test_the_guide_points_a_fill_or_region_mask_question_at_obj_modify():
    from eda_agent.tools.guidance import guidance_for
    for question in ("set the solder mask expansion of a fill",
                     "paste mask expansion on a region"):
        out = guidance_for(question, "", "altium")
        tasks = [r.get("task", "") for r in out.get("recipes", [])]
        assert tasks and "fill or region" in tasks[0], (question, tasks)
        assert "obj_modify" in out["recipes"][0]["use"]
