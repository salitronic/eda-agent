# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tracks and arcs from Altium's text of the board, as the script's copper
read sends them; and the read falls back to the script whenever the text
cannot give them exactly."""

from __future__ import annotations

import pytest

from eda_agent.layout import read_altium as ra
from eda_agent.layout import read_altium_text as rt

from .test_read_altium import FILE, _replies

TEXT = "\r\n".join([
    "|RECORD=Board|FILENAME=x",
    "|RECORD=Net|ID=0|NAME=GND",
    "|RECORD=Net|ID=1|NAME=CLK",
    "|RECORD=Component|ID=0|X=100mil|Y=200mil",
    "|RECORD=Text|COMPONENT=0|DESIGNATOR=True|TEXT=U1",
    "|RECORD=Text|COMPONENT=0|COMMENT=True|TEXT=MCU",
    "|RECORD=Polygon|ID=0|NET=0|NAME=71,78,68|LAYER=BOTTOM",
    "|RECORD=Track|NET=1|LAYER=TOP|X1=61059.1696mil|Y1=-0.5mil|X2=10mil|Y2=0mil|WIDTH=3.937mil",
    "|RECORD=Track|POLYGON=0|LAYER=BOTTOM|X1=1mil|Y1=2mil|X2=3mil|Y2=4mil|WIDTH=5mil",
    "|RECORD=Track|COMPONENT=0|LAYER=TOPOVERLAY|X1=0mil|Y1=0mil|X2=1mil|Y2=0mil|WIDTH=7.874mil",
    "|RECORD=Track|KEEPOUT=TRUE|LAYER=KEEPOUT|X1=0mil|Y1=0mil|X2=1mil|Y2=0mil|WIDTH=10mil",
    "|RECORD=Arc|LAYER=MECHANICAL17|LOCATION.X=1mil|LOCATION.Y=2mil|RADIUS=3mil"
    "|STARTANGLE= 0.00000000000000E+0000|ENDANGLE= 1.15482258462412E+0002|WIDTH=1mil",
    "",
])


def test_tracks_and_arcs_are_the_script_entries():
    got = rt.tracks_and_arcs(TEXT)
    assert got[0] == {"k": "track", "v": [610591696, -5000, 100000, 0, 39370], "layer": "TopLayer",
                      "net": "CLK", "comp": "", "keepout": False, "in_polygon": False,
                      "pour": "", "pour_net": ""}
    poured = got[1]
    assert (poured["in_polygon"], poured["pour"], poured["pour_net"], poured["net"]) == (
        True, "GND", "GND", "")
    assert got[2]["comp"] == "U1" and got[2]["layer"] == "TopOverlay"
    assert got[3]["keepout"] and got[3]["layer"] == "KeepOutLayer"
    arc = got[4]
    assert arc["layer"] == "Mechanical17" and arc["v"][:3] == [10000, 20000, 30000]
    assert arc["v"][3] == 0 and isinstance(arc["v"][3], int)
    assert arc["v"][4] == pytest.approx(115.482258462412, abs=1e-12)


@pytest.mark.parametrize("value", ["1.23456mil", "1mm", "1e3mil", ""])
def test_a_length_that_is_not_whole_internal_units_is_refused(value):
    with pytest.raises(rt.TextUnusable):
        rt.length(value)


@pytest.mark.parametrize("broken", [
    "|RECORD=Track|NET=9|LAYER=TOP|X1=0mil|Y1=0mil|X2=1mil|Y2=0mil|WIDTH=1mil",
    "|RECORD=Track|LAYER=SOMENEWLAYER|X1=0mil|Y1=0mil|X2=1mil|Y2=0mil|WIDTH=1mil",
    "|RECORD=Track|POLYGON=-2|LAYER=TOP|X1=0mil|Y1=0mil|X2=1mil|Y2=0mil|WIDTH=1mil",
    "|RECORD=Net|ID=5|NAME=VCC\xb1",
])
def test_what_the_text_cannot_give_exactly_is_refused(broken):
    with pytest.raises(rt.TextUnusable):
        rt.tracks_and_arcs(TEXT + broken + "\r\n")


def _bridge_with_text(tmp_path, text, monkeypatch):
    send, calls = _replies()
    path = tmp_path / "board_text.txt"
    path.write_bytes(text.encode("latin-1"))

    def wrapped(cmd, params):
        if params.get("section") == "text":
            return {"path": str(path), "problem": ""}
        if params.get("section") == "copper" and params.get("kinds"):
            calls.append(params)
            return {"copper": [], "count": 0, "more": False}
        return send(cmd, params)
    return wrapped, calls, path


def test_a_board_reads_its_tracks_from_the_text_and_deletes_the_file(tmp_path, monkeypatch):
    send, calls, path = _bridge_with_text(tmp_path, TEXT, monkeypatch)
    board = ra.read_board(send, expect_file=FILE)
    assert board.meta["copper_read"] == "text"
    assert any(t.net == "CLK" for t in board.tracks)
    assert not path.exists()
    asked = [c["kinds"] for c in calls if c.get("kinds")]
    assert asked == [ra._SCRIPT_KINDS] and "grouped" in asked[0] and "track" not in asked[0]


def test_text_it_cannot_use_reads_all_copper_through_the_script(tmp_path, monkeypatch):
    send, calls, path = _bridge_with_text(tmp_path, TEXT + "|RECORD=Track|LAYER=WHAT|\r\n", monkeypatch)
    board = ra.read_board(send, expect_file=FILE)
    assert board.meta["copper_read"] == "script"
    assert not path.exists()


def test_an_older_script_without_the_text_reads_as_before():
    send, calls = _replies()
    board = ra.read_board(send, expect_file=FILE)
    assert board.meta["copper_read"] == "script"


# --- pads ------------------------------------------------------------------

SIGNAL = ["TopLayer", "MidLayer1", "MidLayer2", "BottomLayer"]


def _pad_record(**changed):
    """One pad as Altium 26.12.2 writes it; a key given as None is left out."""
    rec = {"RECORD": "Pad", "NET": "0", "COMPONENT": "0", "LAYER": "TOP", "NAME": "1",
           "X": "4358.2674mil", "Y": "-10mil", "XSIZE": "23.622mil", "YSIZE": "13.7795mil",
           "SHAPE": "RECTANGLE", "HOLESIZE": "0mil", "ROTATION": " 9.00000000000000E+0001",
           "PLATED": "FALSE", "PADMODE": "0", "OVERRIDEWITHV6_6SHAPES": "FALSE",
           "HOLETYPE": "0", "HOLEWIDTH": "0mil", "HOLEROTATION": " 0.00000000000000E+0000",
           "PADXOFFSET0": "0mil", "PADYOFFSET0": "0mil"}
    rec.update(changed)
    return "|" + "|".join(f"{k}={v}" for k, v in rec.items() if v is not None) + "\r\n"


def _one(**changed):
    file, got = rt.pads(TEXT + _pad_record(**changed), SIGNAL)
    assert file == "x" and len(got) == 1
    return got[0]


def test_a_surface_pad_is_the_script_entry():
    assert _one() == {
        "comp": "U1", "name": "1", "x": 43582674, "y": -100000, "rotation": 90,
        "layer": "TopLayer", "net": "GND", "simple": True,
        "top": ["rect", 236220, 137795], "mid": ["rect", 236220, 137795],
        "bot": ["rect", 236220, 137795],
        "copper": [["TopLayer", "rect", 236220, 137795, 50, 0, 0]],
        "hole": 0, "hole_type": "round", "hole_width": 0, "hole_rotation": 0, "plated": False}


def test_a_free_pad_on_no_net_has_neither():
    got = _one(NET=None, COMPONENT=None)
    assert (got["comp"], got["net"]) == ("", "")


def test_an_axis_the_layers_share_is_written_once():
    """MEASURED: a top-middle-bottom pad differing in X alone keeps one YSIZE."""
    got = _one(LAYER="MULTILAYER", PADMODE="1", XSIZE=None, TOPXSIZE="140mil", MIDXSIZE="120mil",
               BOTXSIZE="60mil", YSIZE="80mil", SHAPE="OCTAGONAL", HOLESIZE="30mil")
    assert [c[:4] for c in got["copper"]] == [
        ["TopLayer", "octagon", 1400000, 800000], ["MidLayer1", "octagon", 1200000, 800000],
        ["MidLayer2", "octagon", 1200000, 800000], ["BottomLayer", "octagon", 600000, 800000]]


def test_a_full_stack_gives_each_layer_its_own_size():
    got = _one(LAYER="MULTILAYER", PADMODE="2", XSIZE=None, YSIZE=None, SHAPE="ROUND",
               TOPXSIZE="0mil", MIDXSIZE="39mil", MID2XSIZE="41mil", BOTXSIZE="43mil",
               TOPYSIZE="0mil", MIDYSIZE="39mil", MID2YSIZE="41mil", BOTYSIZE="43mil")
    assert [c[2] for c in got["copper"]] == [0, 390000, 410000, 430000]
    assert not got["simple"]


def test_a_rounded_pad_takes_its_corner_per_layer():
    layers = ("TOPLAYER", "MIDLAYER1", "MIDLAYER2", "BOTTOMLAYER")
    got = _one(LAYER="MULTILAYER", SHAPE="ROUNDEDRECTANGLE", OVERRIDEWITHV6_6SHAPES="TRUE",
               **{f"{k}SHAPE": "ROUNDEDRECTANGLE" for k in layers},
               **{f"{k}CRPCT": str(10 + i) for i, k in enumerate(layers)})
    assert [c[1:5:3] for c in got["copper"]] == [["roundrect", 10 + i] for i in range(4)]


def test_a_removed_pad_is_flagged_on_its_layers_only():
    """17, 18, 19 and 21 are the top, mid 1, mid 2 and mid 4, which this
    board does not have; 16842751 is the bottom."""
    got = _one(LAYER="MULTILAYER", REMOVEDPADS="SerializeLayerHash.Version=2,"
               "ClassName=CustomLayerHash,16777217=1,16777219=1,16777221=1,16842751=1,")
    assert [c[7] for c in got["copper"]] == [True, False, True, True]


def test_a_slot_keeps_its_length_and_turn():
    got = _one(LAYER="MULTILAYER", HOLESIZE="30mil", HOLETYPE="2", HOLEWIDTH="60mil",
               HOLEROTATION=" 9.00000000000000E+0001", PLATED="TRUE")
    assert (got["hole"], got["hole_type"], got["hole_width"], got["hole_rotation"],
            got["plated"]) == (300000, "slot", 600000, 90, True)


def _outline(points, **changed):
    keys = {"S0.LAYER": "TOP", "S0.VERTEXCOUNT": str(len(points))}
    for i, (x, y) in enumerate(points):
        keys.update({f"S0.KIND{i}": "0", f"S0.VX{i}": f"{x}mil", f"S0.VY{i}": f"{y}mil"})
    return {"SHAPE": "ROUND", "XSIZE": "1mil", "YSIZE": "1mil", **keys, **changed}


SQUARE = [(-36, -68), (-36, 68), (36, 68), (36, -68)]


def test_a_custom_pad_has_the_size_of_its_outline():
    """Its XSIZE and YSIZE are 1 mil placeholders."""
    assert _one(**_outline(SQUARE))["copper"] == [["TopLayer", "custom", 720000, 1360000, 50, 0, 0]]


@pytest.mark.parametrize("changed", [
    {"NET": "9"}, {"COMPONENT": "9"}, {"SHAPE": "TRIANGLE"}, {"PADMODE": "3"},
    {"HOLETYPE": "5"}, {"HOLESIZE": None}, {"LAYER": "MECHANICAL3"}, {"NAME": "\xb5"},
    {"PADXOFFSET0": "5mil"}, {"TOPSHAPE": "ROUND"}, {"MID2SHAPE": "ROUND"},
    {"XSIZE": None}, {"X": "1.23456mil"}, {"REMOVEDPADS": "SerializeLayerHash.Version=3,"},
    {"REMOVEDPADS": "SerializeLayerHash.Version=2,ClassName=CustomLayerHash,16908289=1,"},
    _outline(SQUARE, **{"S0.KIND1": "1"}), _outline([(x + 5, y) for x, y in SQUARE]),
    _outline(SQUARE, **{"S1.LAYER": "BOTTOM"}), _outline(SQUARE, LAYER="MULTILAYER"),
], ids=lambda c: next(iter(c)) if len(c) == 1 else "custom")
def test_a_pad_the_text_was_not_proven_on_is_refused(changed):
    with pytest.raises(rt.TextUnusable):
        rt.pads(TEXT + _pad_record(**changed), SIGNAL)


def test_no_signal_layers_is_refused_not_read_as_pads_without_copper():
    with pytest.raises(rt.TextUnusable, match="no signal layers"):
        rt.pads(TEXT + _pad_record(LAYER="MULTILAYER"), [])
