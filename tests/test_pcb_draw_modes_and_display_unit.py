# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""Per-kind draw modes in pcb_view_options, the display unit in
pcb_board_options, and both on a PCB library in front.

Altium's View Configuration panel draws each kind of object full, in
draft (outlines) or hidden. The script reaches it as
``SystemOptions.DrawMode[kind]``; ``Board.DrawMode`` is the same store
(measured on AD 26.12: a write through either read back through both),
so it is an editor-wide preference, not saved in the document. The tool
offers eleven kinds by name, reads every one on each call, and refuses a
kind or mode it does not offer before anything is written, both in the
tool and in the script.

The display unit (``Board.DisplayUnit``, the unit of the status bar,
Ctrl+Q in the editor) reads the other way round from Altium's TUnit
names (eImperial = 0, eMetric = 1): 0 is metric on screen and 1 imperial,
measured on AD 26.12 against the status bar on a board and a library. So
it is written by its raw number (mm 0, mil 1), read back, and reported
with that number.

Before this, ``pcb.editor_options`` and ``pcb.board_options`` resolved
their board through GetPCBBoardAnywhere even with a PCB library in front,
which looks for a board of the project, and could open one. Both now
take the library's own board when a library is in front.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent.tools import pcb
from tests.pascal_source import load

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"

#: Altium's object ids and draw modes (Constants.md), for the stand-ins.
_IDS = {"eArcObject": 1, "ePadObject": 2, "eViaObject": 3, "eTrackObject": 4,
        "eTextObject": 5, "eFillObject": 6, "ePolyObject": 10,
        "eRegionObject": 11, "eComponentBodyObject": 12,
        "eDimensionObject": 13, "eCoordinateObject": 14}
_KIND_IDS = {"arc": 1, "fill": 6, "pad": 2, "polygon": 10, "dimension": 13,
             "text": 5, "track": 4, "via": 3, "coordinate": 14, "region": 11,
             "body": 12}


def _fn(name: str) -> str:
    return load(_PCB)[name]


# ---------------------------------------------------------------- tool layer

class _Bridge:
    def __init__(self, reply=None):
        self.sent = []
        self.reply = reply if reply is not None else {"options": {}}

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append((command, dict(params)))
        return self.reply


def _tools(monkeypatch, reply=None):
    bridge = _Bridge(reply)
    monkeypatch.setattr(pcb, "get_bridge", lambda: bridge)
    monkeypatch.setattr("eda_agent.tools.editor_options.get_bridge", lambda: bridge)
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())
    return captured, bridge


def test_the_kinds_offered_are_the_scripts_and_carry_altiums_ids():
    body = _fn("DrawModeObjectId")
    found = dict(re.findall(r"K = '(\w+)' Then Result := (\w+)", body))
    assert set(found) == set(pcb._PCB_DRAW_MODE_KINDS)
    assert {k: _IDS[v] for k, v in found.items()} == _KIND_IDS
    assert pcb._PCB_DRAW_MODES == ("full", "draft", "hidden")


def test_draw_modes_are_sent_by_their_script_names_and_come_back_per_kind(monkeypatch):
    reply = {"options": {"DrawMode.track": "draft", "DrawMode.via": "hidden",
                         "DrawMode.pad": "full", "ShowPadNets": True},
             "not_applied": ["DrawMode.via"], "refused": [], "unknown": []}
    tools, bridge = _tools(monkeypatch, reply)
    result = asyncio.run(tools["pcb_view_options"](
        draw_modes={"Track": "DRAFT", "via": " hidden "}))
    command, params = bridge.sent[0]
    assert command == "pcb.editor_options"
    assert params["set"] == "DrawMode.track=draft|DrawMode.via=hidden"
    names = params["names"].split(",")
    for kind in pcb._PCB_DRAW_MODE_KINDS:
        assert f"DrawMode.{kind}" in names
    assert result["draw_modes"]["track"] == "draft"
    assert result["draw_modes"]["via"] == "hidden"
    assert result["draw_modes"]["pad"] == "full"
    # Every kind is in the reply, read or not.
    assert list(result["draw_modes"]) == list(pcb._PCB_DRAW_MODE_KINDS)
    assert result["draw_modes"]["body"] is None
    assert result["options"] == {"show_pad_nets": True}
    assert result["not_applied"] == ["draw_modes.via"]


def test_reading_asks_for_every_draw_mode_and_sets_nothing(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    result = asyncio.run(tools["pcb_view_options"]())
    _command, params = bridge.sent[0]
    assert "set" not in params
    assert [n for n in params["names"].split(",") if n.startswith("DrawMode.")] == [
        "DrawMode." + kind for kind in pcb._PCB_DRAW_MODE_KINDS]
    assert set(result["draw_modes"]) == set(pcb._PCB_DRAW_MODE_KINDS)


@pytest.mark.parametrize("draw_modes", [
    {"wire": "hidden"}, {"track": "invisible"}, {"track": 2},
    {"track": "draft", "via": "off"}, ["track"], "track=draft",
])
def test_a_kind_or_mode_not_offered_sends_nothing(monkeypatch, draw_modes):
    tools, bridge = _tools(monkeypatch)
    result = asyncio.run(tools["pcb_view_options"](draw_modes=draw_modes,
                                                   show_pad_nets=True))
    assert bridge.sent == []
    assert result["ok"] is False


@pytest.mark.parametrize("given,sent", [("mil", "mil"), ("MM", "mm"),
                                        (" toggle ", "toggle")])
def test_display_unit_is_sent_as_a_word(monkeypatch, given, sent):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["pcb_board_options"](display_unit=given))
    assert bridge.sent == [("pcb.board_options", {"display_unit": sent})]


@pytest.mark.parametrize("given", ["inch", "", "metric", "mils"])
def test_a_display_unit_not_offered_sends_nothing(monkeypatch, given):
    tools, bridge = _tools(monkeypatch)
    result = asyncio.run(tools["pcb_board_options"](display_unit=given,
                                                    polygon_name_template=1))
    assert bridge.sent == [] and result["ok"] is False


def test_board_options_read_sends_nothing_to_write(monkeypatch):
    tools, bridge = _tools(monkeypatch)
    asyncio.run(tools["pcb_board_options"]())
    assert bridge.sent == [("pcb.board_options", {})]


# ---------------------------------------------------------- the script source

def test_the_option_kind_get_and_set_go_through_the_draw_mode_store():
    kind = _fn("PcbOptionKind")
    assert "If DrawModeObjectId(Name) >= 0 Then Result := 'd'" in kind
    get = _fn("PcbOptionGet")
    assert "Try N := Opts.DrawMode[Id]; Except N := -1; End;" in get
    assert "Result := DrawModeJson(N);" in get
    put = _fn("PcbOptionSet")
    branch = put[put.index("Else If Kind = 'd' Then"):put.index("Else If Kind <> 't' Then Exit;")]
    assert "N := DrawModeNumber(Value);" in branch and "If N < 0 Then Exit;" in branch
    assert "If Id >= 0 Then Opts.DrawMode[Id] := N" in put
    # The write comes after the value was checked.
    assert put.index("N := DrawModeNumber(Value);") < put.index("Opts.DrawMode[Id] := N")


def test_the_handler_refuses_a_bad_draw_mode_before_anything_is_written():
    body = _fn("PCB_EditorOptions")
    refusal = body.index("Problem := DrawModeSetProblem(SetStr);")
    assert refusal < body.index("Board := OptionsBoard(0);")
    assert refusal < body.index("PcbOptionSet(Opts, Name, Value)")
    assert "BuildErrorResponse(RequestId, 'INVALID_PARAM', Problem)" in body
    assert "Took := Got = '\"' + LowerCase(Value) + '\"'" in body
    assert "If Changed Then OptionsRedraw(Board);" in body
    assert "GetPCBBoardAnywhere" not in body


def test_a_library_in_front_uses_its_own_board_and_never_another():
    body = _fn("OptionsBoard")
    lib = body.index("If LvPcbLibInFront(0) Then")
    # PCBServer is named only once a PCB library is known to be in front.
    assert lib < body.index("PCBServer.GetCurrentPCBLibrary")
    assert "Result := PcbLib.Board" in body
    assert body.index("Else") < body.index("Result := GetPCBBoardAnywhere(0);")
    redraw = _fn("OptionsRedraw")
    assert "Board.ViewManager_FullUpdate" in redraw
    assert redraw.index("If LvPcbLibInFront(0) Then") < redraw.index("PcbLib.RefreshView")
    assert redraw.index("PcbLib.RefreshView") < redraw.index("Board.GraphicallyInvalidate")
    assert _PCB.read_text(encoding="latin-1").index("Function LvPcbLibInFront(") < \
        _PCB.read_text(encoding="latin-1").index("Function OptionsBoard(")


def test_board_options_check_the_unit_first_and_read_it_back():
    body = _fn("PCB_BoardOptions")
    check = body.index("If (UnitStr <> '') And (DisplayUnitWanted(UnitStr, 1) < 0) Then")
    assert check < body.index("Board := OptionsBoard(0);")
    assert check < body.index("Board.PolygonNameTemplate := StrToInt(TemplStr);")
    assert "Try Board.DisplayUnit := UnitWanted; Except" in body
    assert "If UnitNow <> UnitWanted Then" in body
    assert "JsonInt('display_unit_raw', UnitNow)" in body
    assert "JsonStr('display_unit', DisplayUnitName(UnitNow))" in body
    # A library has no pours: a template is refused and the pour fields
    # read null, before the template is written.
    lib = body.index("If IsLib And (TemplStr <> '') Then")
    assert lib < body.index("Board.PolygonNameTemplate := StrToInt(TemplStr);")
    assert "JsonRaw('polygon_name_template', 'null')" in body
    assert "GetPCBBoardAnywhere" not in body


def test_the_display_unit_is_mapped_by_its_raw_number_not_the_names():
    # Board.DisplayUnit 0 is metric on screen, 1 imperial: the reverse of
    # the TUnit names, so the names must not come back here.
    name = _fn("DisplayUnitName")
    assert "If U = 1 Then Result := 'mil'" in name
    assert "Else If U = 0 Then Result := 'mm'" in name
    wanted = _fn("DisplayUnitWanted")
    assert "If W = 'mil' Then Result := 1" in wanted
    assert "Else If W = 'mm' Then Result := 0" in wanted
    for body in (name, wanted):
        assert "eImperial" not in body and "eMetric" not in body


# ------------------------------------------- the pure helpers, run with fpc

def _fpc():
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    return fpc


def _run(tmp_path, body_lines):
    consts = " ".join(f"{k} = {v};" for k, v in _IDS.items())
    lines = [
        "program drawmodes;", "{$mode delphi}", "uses SysUtils;",
        f"const {consts} eDrawFull = 0; eDrawDraft = 1; eDrawHidden = 2;",
        _fn("DrawModeObjectId"), _fn("DrawModeNumber"), _fn("DrawModeJson"),
        _fn("DrawModeSetProblem"), _fn("DisplayUnitName"), _fn("DisplayUnitWanted"),
        "begin",
    ] + body_lines + ["end."]
    path = tmp_path / "drawmodes.pas"
    path.write_text("\n".join(lines), encoding="utf-8")
    built = subprocess.run([_fpc(), str(path)], cwd=tmp_path, capture_output=True,
                           text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("drawmodes.exe" if os.name == "nt" else "drawmodes")
    ran = subprocess.run([str(exe)], capture_output=True, text=True)
    assert ran.returncode == 0
    return ran.stdout.splitlines()


def test_each_kind_name_gives_its_id_and_any_other_name_none(tmp_path):
    names = [f"DrawMode.{k}" for k in _KIND_IDS] + [
        "DrawMode.Track", "DrawMode.wire", "DrawMode.", "drawmode.track",
        "Track", "PlaneDrawMode", "DrawMode.tracks"]
    out = _run(tmp_path, [f"  WriteLn(DrawModeObjectId('{n}'));" for n in names])
    assert [int(x) for x in out] == list(_KIND_IDS.values()) + [4, -1, -1, -1, -1, -1, -1]


def test_mode_words_and_numbers_both_ways(tmp_path):
    words = ["full", "draft", "hidden", " Draft ", "HIDDEN", "off", "", "1"]
    out = _run(tmp_path, [f"  WriteLn(DrawModeNumber('{w}'));" for w in words]
               + [f"  WriteLn(DrawModeJson({n}));" for n in (0, 1, 2, 3, -1)])
    assert out == ["0", "1", "2", "1", "2", "-1", "-1", "-1",
                   '"full"', '"draft"', '"hidden"', "3", "null"]


def test_a_set_list_is_judged_on_its_draw_modes_alone(tmp_path):
    cases = [
        "DrawMode.track=draft|DrawMode.via=hidden",
        "ShowPadNets=true|DrawMode.pad=full",
        "ShowPadNets=maybe",
        "",
        "DrawMode.track=draft|DrawMode.wire=hidden",
        "DrawMode.via=off|DrawMode.track=draft",
        "DrawMode.track = Hidden ",
    ]
    out = _run(tmp_path, [f"  WriteLn('[' + DrawModeSetProblem('{c}') + ']');" for c in cases])
    assert out[:4] == ["[]", "[]", "[]", "[]"]
    assert out[4].startswith("[DrawMode.wire is not offered")
    assert out[5] == "[DrawMode.via is full, draft or hidden, not off]"
    assert out[6] == "[]"


def test_display_unit_words_and_the_toggle(tmp_path):
    out = _run(tmp_path, [
        "  WriteLn(DisplayUnitWanted('mil', 1));",
        "  WriteLn(DisplayUnitWanted(' MM ', 0));",
        "  WriteLn(DisplayUnitWanted('toggle', 0));",
        "  WriteLn(DisplayUnitWanted('toggle', 1));",
        "  WriteLn(DisplayUnitWanted('toggle', -1));",
        "  WriteLn(DisplayUnitWanted('inch', 0));",
        "  WriteLn(DisplayUnitWanted('', 0));",
        "  WriteLn('[' + DisplayUnitName(0) + ']');",
        "  WriteLn('[' + DisplayUnitName(1) + ']');",
        "  WriteLn('[' + DisplayUnitName(7) + ']');",
    ])
    assert out == ["1", "0", "1", "0", "1", "-1", "-1", "[mm]", "[mil]", "[]"]
