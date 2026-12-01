# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""pcb.layer_info answers plain layer questions in one read-only call.

How many signal layers the stack has (IPCB_LayerStack_V7.SignalLayerCount),
the electrical layers in the order Board.ElectricalLayerIterator hands them
out, layer names converted the way Altium's own scripts convert them
(String2Layer and Layer2String), and which layers hold anything
(IPCB_Board.LayerIsUsed), Mechanical17 and up included. A board in front
or a PcbLib in front (its own board, as pcb.layer_view). The pure helpers
run under Free Pascal with stand-ins for the Altium calls; the handler is
checked for where it takes each fact from.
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

from eda_agent import safety
from eda_agent.tools import metadata
from eda_agent.tools import pcb as pcb_tools
from tests.pascal_source import load

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_PCB = SCRIPTS / "PCB.pas"
_UTILS = SCRIPTS / "Utils.pas"


def _fn(name):
    return load(_PCB, minimum=100)[name]


def _source(path: Path, name: str) -> str:
    code = path.read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def _fpc() -> str:
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    return fpc


# --- the handler, read from the source -----------------------------------------

def test_the_command_is_routed_beside_layer_view():
    text = _PCB.read_text(encoding="latin-1")
    view = text.index("'layer_view':              Result := PCB_LayerView(Params, RequestId);")
    info = text.index("'layer_info':              Result := PCB_LayerInfo(Params, RequestId);")
    assert view < info


def test_a_pcblib_in_front_gives_its_own_board_and_never_another():
    body = _fn("PCB_LayerInfo")
    lib = body.index("If LvPcbLibInFront(0) Then")
    get = body.index("PcbLib := PCBServer.GetCurrentPCBLibrary;", lib)
    own = body.index("Board := PcbLib.Board;", get)
    other = body.index("Else", own)
    anywhere = body.index("Board := GetPCBBoardAnywhere(0);")
    assert lib < get < own < other < anywhere
    assert body[other + len("Else"):anywhere].strip() == ""
    assert body.count("GetPCBBoardAnywhere") == 1
    # PCBServer is not named before a PCB library is known to be in front.
    assert body.index("If LvPcbLibInFront(0) Then") < body.index("PCBServer.")
    # no board, no answer from somewhere else
    refuse = body.index("If Board = Nil Then", anywhere)
    assert body.index("'NO_PCB'", refuse) < body.index("Board.LayerStack_V7")


def test_the_signal_count_comes_from_a_typed_layer_stack():
    body = _fn("PCB_LayerInfo")
    assert "LayerStack : IPCB_LayerStack_V7;" in body
    read = body.index("Try LayerStack := Board.LayerStack_V7; Except LayerStack := Nil; End;")
    count = body.index("Try SignalCount := LayerStack.SignalLayerCount;")
    assert read < count
    assert body.index("If LayerStack <> Nil Then", read) < count
    # a count Altium could not give is null, not a made-up zero
    assert "If SignalCount < 0 Then SignalJson := 'null'" in body


def test_the_electrical_layers_come_from_the_board_iterator_in_its_order():
    body = _fn("PCB_LayerInfo")
    assert "Iter : IPCB_LayerObjectIterator;" in body
    made = body.index("Try Iter := Board.ElectricalLayerIterator; Except Iter := Nil; End;")
    first = body.index("Iter.SetBeforeFirst;", made)
    nxt = body.index("More := Iter.Next;", first)
    loop = body.index("While More And (Count < 1024) Do", nxt)
    layer = body.index("Lyr := Iter.Layer;", loop)
    again = body.index("More := Iter.Next;", layer)
    assert made < first < nxt < loop < layer < again
    # each one appended in turn: stack order is the iterator's order
    assert "Electrical := Electrical + '{' + LiLayerFields(Board, LayerStack, Lyr) + '}';" in body


def test_the_layer_iterator_is_released_and_never_destroyed():
    """IPCB_LayerObjectIterator has no Destroy (unlike a board iterator):
    naming one would stop the script. The reference is dropped instead."""
    body = _fn("PCB_LayerInfo")
    assert "Destroy" not in body
    loop_end = body.index("More := Iter.Next;", body.index("Lyr := Iter.Layer;"))
    assert body.index("Iter := Nil;", loop_end) > loop_end
    # an exception in the walk keeps what was read
    walk = body.index("Iter.SetBeforeFirst;")
    assert body.rindex("Try", 0, walk) > body.index("If Iter <> Nil Then")
    assert body.index("Except", walk) < body.index("Iter := Nil;", walk)


def test_used_is_asked_of_the_board():
    used = _fn("LiUsed")
    assert used.startswith("Function LiUsed(Board : IPCB_Board; Lyr : TLayer) : Boolean;")
    assert "Try Result := Board.LayerIsUsed[Lyr]; Except Result := False; End;" in used
    fields = _fn("LiLayerFields")
    assert "BoolToJsonStr(LiUsed(Board, Lyr))" in fields


def test_names_go_through_string2layer_and_an_unknown_one_is_not_refused():
    body = _fn("PCB_LayerInfo")
    names = body.index("Rest := ExtractJsonValue(Params, 'names');")
    loop = body.index("Item := LvNextItem(Rest);", names)
    assert body.index("Named := Named + LiNameJson(Board, LayerStack, Item);", loop) > loop
    assert body.count("BuildErrorResponse") == 1      # NO_PCB only
    one = _fn("LiNameJson")
    assert "Try Lyr := String2Layer(Name); Except Lyr := eNoLayer; End;" in one
    unknown = one.index("If Lyr = eNoLayer Then")
    assert one.index('"unknown":true}\'', unknown) < one.index("Exit;", unknown)
    assert "Token := Layer2String(Lyr);" in one


def test_used_layers_walks_the_legacy_range_and_every_mechanical_layer():
    body = _fn("PCB_LayerInfo")
    asked = body.index("If LowerCase(Trim(ExtractJsonValue(Params, 'used_layers'))) = 'true' Then")
    legacy = body.index("For Lyr := eTopLayer To eMultiLayer Do", asked)
    mech = body.index("For N := 17 To 1024 Do", legacy)
    # each loop keeps only the layers something sits on
    assert "If Not LiUsed(Board, Lyr) Then Continue;" in body[legacy:mech]
    assert body.index("Lyr := MechLayerFromNumber(N);", mech) > mech
    assert body.index("If Lyr = eNoLayer Then Break;", mech) > mech
    assert body.index("If Not LiUsed(Board, Lyr) Then Continue;", mech) > mech
    # only on request: the key is absent otherwise
    assert "UsedTail := '';" in body[:asked]
    assert "UsedTail := ',\"used_layers\":[' + UsedList + ']';" in body


def test_the_layer_names_come_from_proven_routes():
    names = _fn("LiUserName")
    assert "Obj : IPCB_LayerObject_V7;" in names
    assert "Try Obj := LayerStack.LayerObject_V7[Lyr]; Except Obj := Nil; End;" in names
    assert "Try Result := Obj.Name; Except Result := ''; End;" in names
    fields = _fn("LiLayerFields")
    assert "Try Token := Layer2String(Lyr); Except Token := ''; End;" in fields
    assert "EscapeJsonString(LayerDisplayName(Lyr))" in fields


def test_nothing_is_written():
    for name in ("PCB_LayerInfo", "LiNameJson", "LiLayerFields", "LiUsed",
                 "LiUserName", "LiIsPlane"):
        body = _fn(name)
        for write in ("PreProcess", "PostProcess", "BeginModify", "MarkDocDirty",
                      "LayerIsUsed[Lyr] :=", "SendMessage", "ViewManager_"):
            assert write not in body, (name, write)


def test_the_command_is_read_only_to_the_session_rules():
    assert safety.command_is_read_only("pcb.layer_info")
    assert safety.command_only_looks("pcb.layer_info")
    form = (SCRIPTS / "StatusForm.pas").read_text(encoding="latin-1")
    assert "(Verb = 'layer_info')" in form


def test_the_tool_is_published_read_only():
    assert metadata.INTERACTION_OVERRIDES["pcb_layer_info"] == metadata.READONLY
    record = metadata.tool_metadata("pcb_layer_info")
    assert record["interaction"] == metadata.READONLY
    assert record["maturity"] == metadata.LIVE_ONLY


# --- the pure helpers under Free Pascal ------------------------------------------

_STANDINS = r"""
type
  TLayer = Integer;
  IPCB_Board = Integer;
  IPCB_LayerStack_V7 = Integer;
const
  eNoLayer = 0;
  eTopLayer = 1;
  eMidLayer1 = 2;
  eBottomLayer = 32;
  eInternalPlane1 = 39;
  eInternalPlane16 = 54;
  eMechanical1 = 57;

function EscapeJsonString(S : String) : String;
begin
  Result := StringReplace(S, '"', '\"', [rfReplaceAll]);
end;

function String2Layer(S : String) : Integer;
begin
  if S = 'Top Layer' then Result := eTopLayer
  else if S = 'TopLayer' then Result := eTopLayer
  else if S = 'L1 (TOP)' then Result := eTopLayer
  else if S = 'TOP' then Result := eTopLayer
  else if S = 'Internal Plane 1' then Result := eInternalPlane1
  else if S = 'Boom' then raise Exception.Create('no such layer')
  else Result := eNoLayer;
end;

function Layer2String(L : Integer) : String;
begin
  if L = eTopLayer then Result := 'Top Layer'
  else if L = eInternalPlane1 then Result := 'Internal Plane 1'
  else if L = eBottomLayer then Result := 'Bottom Layer'
  else Result := 'No Layer';
end;

function LayerDisplayName(L : TLayer) : String;
begin
  if L = eTopLayer then Result := 'TopLayer'
  else if L = eInternalPlane1 then Result := 'InternalPlane1'
  else if L = eBottomLayer then Result := 'BottomLayer'
  else Result := 'Unknown';
end;

function LiUserName(LayerStack : IPCB_LayerStack_V7; Lyr : TLayer) : String;
begin
  if Lyr = eTopLayer then Result := 'L1 (TOP)'
  else if Lyr = eInternalPlane1 then Result := 'GND plane'
  else Result := '';
end;

function LiUsed(Board : IPCB_Board; Lyr : TLayer) : Boolean;
begin
  Result := Lyr = eTopLayer;
end;
"""


def _run(tmp_path, body_lines):
    fpc = _fpc()
    lines = (["program layerinfo;", "{$mode delphi}", "uses SysUtils;", _STANDINS,
              _source(_UTILS, "StripChar"), _source(_UTILS, "NormalizeLayerName"),
              _source(_UTILS, "BoolToJsonStr"),
              _source(_PCB, "LiIsPlane"), _source(_PCB, "LiLayerFields"),
              _source(_PCB, "LiNameJson"), "begin"] + body_lines + ["end."])
    path = tmp_path / "layerinfo.pas"
    path.write_text("\n".join(lines), encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("layerinfo.exe" if os.name == "nt" else "layerinfo")
    return subprocess.run([str(exe)], capture_output=True, text=True).stdout.splitlines()


def test_a_plane_is_an_internal_plane_layer_and_nothing_else(tmp_path):
    cases = [(1, False), (2, False), (32, False), (38, False), (39, True),
             (45, True), (54, True), (55, False), (57, False), (0, False)]
    got = _run(tmp_path, [f"  WriteLn(BoolToJsonStr(LiIsPlane({n})));" for n, _ in cases])
    assert got == ["true" if p else "false" for _, p in cases]


def test_each_layer_carries_its_number_names_plane_and_used(tmp_path):
    got = _run(tmp_path, ["  WriteLn('{' + LiLayerFields(0, 0, 1) + '}');",
                          "  WriteLn('{' + LiLayerFields(0, 0, 39) + '}');"])
    top, plane = (json.loads(line) for line in got)
    assert top == {"id": 1, "token": "Top Layer", "layer": "TopLayer",
                   "name": "L1 (TOP)", "plane": False, "used": True}
    assert plane == {"id": 39, "token": "Internal Plane 1", "layer": "InternalPlane1",
                     "name": "GND plane", "plane": True, "used": False}


NAMES = [
    # asked, unknown, matches
    ("Top Layer", False, True),       # the token
    ("TopLayer", False, True),        # the bridge name, spaces aside
    ("L1 (TOP)", False, True),        # the user name
    ("TOP", False, False),            # Altium took it for a layer named otherwise
    ("Internal Plane 1", False, True),
    ("Nonsense", True, None),         # eNoLayer
    ("Boom", True, None),             # String2Layer raised
]


def test_a_name_is_converted_or_reported_unknown(tmp_path):
    got = _run(tmp_path, [f"  WriteLn(LiNameJson(0, 0, '{asked}'));"
                          for asked, _, _ in NAMES])
    assert len(got) == len(NAMES)
    for line, (asked, unknown, matches) in zip(got, NAMES):
        entry = json.loads(line)
        assert entry["asked"] == asked
        assert entry["unknown"] is unknown, line
        if unknown:
            assert entry == {"asked": asked, "id": 0, "unknown": True}
        else:
            assert entry["matches"] is matches, line
            assert entry["id"] in (1, 39)
            assert set(entry) == {"asked", "unknown", "matches", "id", "token",
                                  "layer", "name", "plane", "used"}


# --- the tool --------------------------------------------------------------------

def _register(monkeypatch, sent):
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def reg(fn):
                tools[fn.__name__] = fn
                return fn
            return reg

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, params))
            return {"success": True}

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge(), raising=False)
    pcb_tools.register_pcb_tools(_Mcp())
    return tools


def test_no_arguments_only_reads_the_layers(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_layer_info"]())
    assert sent == [("pcb.layer_info", {})]


def test_names_go_as_one_comma_list(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_layer_info"](names=["Top Layer", " TopLayer ", "", "Mechanical 1"]))
    asyncio.run(tools["pcb_layer_info"](names="Bottom Layer, Nonsense"))
    asyncio.run(tools["pcb_layer_info"](names='["Top Layer", "Bottom Layer"]'))
    assert sent == [
        ("pcb.layer_info", {"names": "Top Layer,TopLayer,Mechanical 1"}),
        ("pcb.layer_info", {"names": "Bottom Layer,Nonsense"}),
        ("pcb.layer_info", {"names": "Top Layer,Bottom Layer"}),
    ]


def test_used_layers_is_asked_for_only_when_wanted(monkeypatch):
    sent = []
    tools = _register(monkeypatch, sent)
    asyncio.run(tools["pcb_layer_info"](used_layers=True))
    asyncio.run(tools["pcb_layer_info"](used_layers=False))
    assert sent == [("pcb.layer_info", {"used_layers": "true"}),
                    ("pcb.layer_info", {})]
