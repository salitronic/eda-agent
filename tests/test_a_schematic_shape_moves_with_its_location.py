# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Location moves a wire, bus, polyline, polygon or bezier whole.

Those objects are their vertices: Altium drops a Location written to some
and keeps it on others while the shape stays where it was. Location reads
as the first vertex, and a write that did not land is reported.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

GENERIC = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Generic.pas"


def _routine(code: str, name: str) -> str:
    start = re.search(rf"(?mi)^(?:Function|Procedure) {name}\b", code)
    assert start, name
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def test_every_reader_and_writer_uses_the_anchor():
    code = GENERIC.read_text(encoding="utf-8")
    for name in ("SchQuickRead", "GetSchPropertyGated"):
        body = _routine(code, name)
        assert "SchAnchorX(Obj)" in body and "SchAnchorY(Obj)" in body, name
    assert _routine(code, "SetSchProperty").count("SetSchLocation(Obj,") == 2
    assert "SetSchLocation(Obj, AtX, AtY)" in _routine(code, "ApplySetProperties")


def test_moves_run_as_shipped(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    code = GENERIC.read_text(encoding="utf-8")
    routines = "\n".join(_routine(code, n) for n in (
        "SchHasVertexArray", "SchVertexCount", "SchAnchorX", "SchAnchorY",
        "SetSchLocation"))
    (tmp_path / "t.pas").write_text("""program t;
{$mode delphi}
uses SysUtils;
const eWire=1; eBus=2; ePolyline=3; ePolygon=4; eBezier=5; eBlanket=6;
  eSignalHarness=7; eSchComponent=8; eHarnessConnector=9; eNetLabel=10; eStuck=11;
type
  TLocation = record X, Y: Integer; end;
  TObj = class
    ObjectId, Count, Moves: Integer;
    V: array[1..4] of TLocation;
    FLoc: TLocation;
    procedure SetLoc(L: TLocation);
    function GetState_VerticesCount: Integer;
    function GetState_Vertex(I: Integer): TLocation;
    procedure SetState_Vertex(I: Integer; P: TLocation);
    procedure MoveToXY(X, Y: Integer);
    property Location: TLocation read FLoc write SetLoc;
  end;
  ISch_GraphicalObject = TObj;
  ISch_Component = TObj;
procedure TObj.SetLoc(L: TLocation); begin if ObjectId <> eStuck then FLoc := L; end;
function TObj.GetState_VerticesCount: Integer; begin Result := Count; end;
function TObj.GetState_Vertex(I: Integer): TLocation; begin Result := V[I]; end;
procedure TObj.SetState_Vertex(I: Integer; P: TLocation); begin V[I] := P; end;
procedure TObj.MoveToXY(X, Y: Integer); begin Inc(Moves); FLoc.X := X; FLoc.Y := Y; end;
procedure MoveHarnessConnector(O: TObj; X, Y: Integer); begin O.MoveToXY(X, Y); end;
""" + routines + """
procedure Check(Ok: Boolean; Name: String);
begin if not Ok then begin WriteLn('FAIL ', Name); Halt(1); end; end;
var O: TObj; K: Integer;
begin
  for K := eWire to eSignalHarness do
  begin
    O := TObj.Create; O.ObjectId := K; O.Count := 2;
    O.V[1].X := 100; O.V[1].Y := 200; O.V[2].X := 300; O.V[2].Y := 250;
    Check(SetSchLocation(O, 1000, 200), 'landed');
    Check((O.V[1].X = 1000) and (O.V[1].Y = 200), 'first vertex');
    Check((O.V[2].X = 1200) and (O.V[2].Y = 250), 'the rest follow');
    Check(SchAnchorX(O) = 1000, 'reads back');
  end;
  O := TObj.Create; O.ObjectId := eNetLabel;
  Check(SetSchLocation(O, 5, 6) and (O.Location.X = 5) and (O.Location.Y = 6), 'label');
  O := TObj.Create; O.ObjectId := eSchComponent;
  Check(SetSchLocation(O, 5, 6) and (O.Moves = 1), 'component');
  O := TObj.Create; O.ObjectId := eStuck;
  Check(not SetSchLocation(O, 5, 6), 'an ignored write is not reported done');
  O := TObj.Create; O.ObjectId := eWire;
  Check(SetSchLocation(O, 5, 6), 'a wire with no vertices yet');
end.
""", encoding="utf-8")
    built = subprocess.run([fpc, "t.pas"], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout[-2000:]
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    ran = subprocess.run([str(exe)], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout
