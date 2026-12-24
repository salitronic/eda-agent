# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Pads of two parts on one net that overlap are listed beside a DRC.

Altium lets one net touch itself, so two parts placed onto each other's
pads pass its clearance check when the pads share a net. The placement
audit and the DRC reply list them, without changing the verdict, and say
so when the pads could not be read. All boards are synthetic.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

from eda_agent.export import drc_rules
from eda_agent.layout.audit import placement_audit, same_net_pad_overlaps
from eda_agent.layout.model import Component, Layer, LayoutBoard, Pad, PadCopper
from eda_agent.layout.read_altium import PAGE, WrongBoard, read_pads

TOP, BOTTOM = "TopLayer", "BottomLayer"


def _pad(comp, name, x, y=0.0, net="GND", layers=(TOP,), shape="rect", w=20.0, h=20.0):
    return Pad(comp, name, x, y, net=net,
               copper=[PadCopper(layer, shape, w, h) for layer in layers])


# --- the geometry ----------------------------------------------------------

@pytest.mark.parametrize("shape", ["rect", "round", "roundrect"])
@pytest.mark.parametrize("dx, met", [(0.0, True), (15.0, True), (20.0, True), (20.5, False)])
def test_overlapping_and_touching_pads_are_found_and_a_gap_is_not(shape, dx, met):
    found = same_net_pad_overlaps([_pad("R1", "2", 0, shape=shape),
                                   _pad("C1", "1", dx, shape=shape)])
    assert len(found) == (1 if met else 0)
    if met:
        assert (found[0]["a"], found[0]["b"]) == ("R1.2", "C1.1")
        assert found[0]["net"] == "GND" and found[0]["layer"] == TOP
        assert found[0]["at"] == [dx / 2, 0.0]


def test_round_pads_whose_boxes_overlap_but_not_their_copper_are_left_out():
    a, b = _pad("R1", "2", 0, shape="round"), _pad("C1", "1", 14.5, 14.5, shape="round")
    assert same_net_pad_overlaps([a, b]) == []      # 0.5 mil apart on the diagonal
    b.x = b.y = 14.0                                # 0.2 mil into each other
    assert len(same_net_pad_overlaps([a, b])) == 1


def test_a_small_pad_wholly_inside_a_large_one_is_found():
    assert len(same_net_pad_overlaps([_pad("U1", "9", 0, w=200, h=200),
                                      _pad("C1", "1", 30, w=10, h=10)])) == 1


@pytest.mark.parametrize("other, why", [
    (_pad("R1", "3", 5), "one part's own pads"),
    (_pad("C1", "1", 5, layers=(BOTTOM,)), "the other side"),
    (_pad("C1", "1", 5, net="VCC"), "another net, which Altium does report"),
    (_pad("C1", "1", 5, net=""), "no net, which Altium does report"),
    (_pad("", "1", 5), "a free pad"),
])
def test_pads_that_are_not_two_parts_on_one_net_and_layer_are_left_out(other, why):
    first = _pad("R1", "2", 0)
    assert same_net_pad_overlaps([first, other]) == [], why
    # The same two pads are found once nothing sets them apart.
    assert len(same_net_pad_overlaps([first, _pad("C1", "1", 5)])) == 1


def test_a_pair_that_meets_on_several_layers_is_one_row():
    through = [_pad(c, "1", x, layers=(TOP, "MidLayer1", BOTTOM))
               for c, x in (("J1", 0), ("J2", 10))]
    assert len(same_net_pad_overlaps(through)) == 1


def test_a_pair_is_found_anywhere_among_many_pads():
    # Spread over many cells of the search grid, with one planted pair.
    pads = [_pad(f"R{i}", "1", 57.3 * (i % 40), 61.7 * (i // 40)) for i in range(800)]
    assert same_net_pad_overlaps(pads) == []
    at = pads[417]
    pads.append(_pad("C1", "1", at.x + 19.9, at.y))
    assert [{f["a"], f["b"]} for f in same_net_pad_overlaps(pads)] == [{"R417.1", "C1.1"}]


def test_the_placement_audit_lists_them_without_failing():
    def part(ref, x):
        box = [(x - 9, -9), (x + 9, -9), (x + 9, 9), (x - 9, 9)]
        return Component(ref, x=x, y=0, courtyard=box, courtyard_source="courtyard")

    board = LayoutBoard(name="b", outline=[(-500, -500), (500, -500), (500, 500), (-500, 500)],
                        layers=[Layer(TOP, "signal", 0), Layer(BOTTOM, "signal", 1)],
                        components=[part("R1", 0), part("C1", 19)],
                        pads=[_pad("R1", "2", 0), _pad("C1", "1", 19)])
    rep = placement_audit(board)
    assert rep["counts"]["same_net_pad_overlaps"] == 1
    assert rep["same_net_pad_overlaps"][0]["net"] == "GND"
    assert rep["counts"]["pad_gaps_below_rule"] == 0
    assert rep["pass"] is True


# --- the DRC reply ---------------------------------------------------------

CLEAR = {"name": "Clearance", "enabled": True, "drc_enabled": True,
         "descriptor": "Clearance Constraint (Gap=6mil) (All),(All)"}


def _row(rule, violations=0):
    return {"rule": rule["descriptor"].strip(), "violations": violations}


def _raw(comp, name, x, net="GND"):
    size = 200000
    return {"comp": comp, "name": name, "x": int(x * 10000), "y": 0, "rotation": 0,
            "net": net, "layer": TOP, "copper": [[TOP, "rect", size, size, 0, 0, 0]]}


class _Bridge:
    """Answers as the script does: the board section names the file, a pad
    page does not."""

    def __init__(self, board, rules, pads, files=None, text=None):
        self.board, self.rules, self.pads = str(board), rules, pads
        self.text = text
        self.files = list(files or [])
        self.pages = 0

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "pcb.get_design_rules":
            return {"rules": copy.deepcopy(self.rules), "board_path": self.board}
        if command == "generic.query_objects":
            return {"objects": []}
        assert command == "pcb.get_layout_model"
        if params["section"] == "board":
            return {"file": self.files.pop(0) if self.files else self.board,
                    "layers": [{"id": TOP, "kind": "signal"}]}
        if params["section"] == "text":
            if self.text is None:  # a script older than the text
                raise RuntimeError("BAD_SECTION")
            return {"path": str(self.text), "problem": ""}
        assert params["section"] == "pads"
        if self.pads is None:
            raise RuntimeError("timed out")
        self.pages += 1
        start, size = int(params["offset"]), int(params["limit"])
        page = self.pads[start:start + size]
        return {"pads": page, "offset": start, "count": len(page),
                "more": start + size < len(self.pads)}


def _drc(monkeypatch, bridge, rows, stopped=False, **kw):
    monkeypatch.setattr("eda_agent.export.drc_report.read_drc_report",
                        lambda path: {"counts": {}, "rules": copy.deepcopy(rows),
                                      "rules_add_up": True, "stopped_at_limit": stopped,
                                      "violation_limit": 500})
    result = {"drc_confirmed": True, "violation_count": 0, "violations": [],
              "report_path": "x.html", "board_path": bridge.board, **kw}
    asyncio.run(drc_rules.enrich_drc(bridge, result))
    return result


def test_a_clean_drc_lists_overlapping_same_net_pads_and_keeps_its_verdict(tmp_path, monkeypatch):
    board = tmp_path / "B.PcbDoc"
    drc_rules.write_baseline(str(board), [CLEAR])
    out = _drc(monkeypatch, _Bridge(board, [CLEAR], [_raw("R1", "2", 100), _raw("C1", "1", 110)]),
               [_row(CLEAR)])
    assert out["same_net_pad_overlaps"] == {
        "checked": True, "pads": 2, "count": 1,
        "pairs": [{"a": "R1.2", "b": "C1.1", "net": "GND", "layer": TOP,
                   "x_mils": 105.0, "y_mils": 0.0}]}
    assert out["verdict"] == "pass" and out["violation_count"] == 0
    assert "same_net_pad_overlaps" in out["verdict_reason"]


def test_a_drc_without_such_pads_says_it_looked(tmp_path, monkeypatch):
    board = tmp_path / "B.PcbDoc"
    out = _drc(monkeypatch, _Bridge(board, [CLEAR], [_raw("R1", "2", 100), _raw("C1", "1", 140)]),
               [_row(CLEAR)])
    assert out["same_net_pad_overlaps"] == {"checked": True, "pads": 2, "count": 0, "pairs": []}
    assert "same_net_pad_overlaps" not in out["verdict_reason"]


@pytest.mark.parametrize("pads, files, said", [
    (None, None, "timed out"),
    ([], ["C:/other/Else.PcbDoc"], "Else.PcbDoc"),
])
def test_pads_that_could_not_be_read_are_unknown_not_none(tmp_path, monkeypatch, pads, files, said):
    board = tmp_path / "B.PcbDoc"
    out = _drc(monkeypatch, _Bridge(board, [CLEAR], pads, files), [_row(CLEAR)])
    got = out["same_net_pad_overlaps"]
    assert got["checked"] is False and said in got["reason"] and "count" not in got
    assert out["verdict"] == "pass_unapproved_rules"


def test_a_drc_that_did_not_run_reads_no_pads(tmp_path, monkeypatch):
    bridge = _Bridge(tmp_path / "B.PcbDoc", [CLEAR], [_raw("R1", "1", 0)])
    out = _drc(monkeypatch, bridge, [], drc_confirmed=False)
    assert out["verdict"] == "not_run"
    assert "same_net_pad_overlaps" not in out and bridge.pages == 0


def test_the_pads_are_read_to_the_last_page():
    pads = [_raw(f"R{i}", "1", 40 * i) for i in range(PAGE + 7)]
    bridge = _Bridge("C:/b/B.PcbDoc", [], pads)
    got = asyncio.run(read_pads(bridge, "C:\\b\\B.PcbDoc"))
    assert [p.comp for p in got] == [p["comp"] for p in pads]
    assert bridge.pages == 2


def test_a_board_that_changes_while_its_pads_are_read_is_refused():
    mine = "C:/b/B.PcbDoc"
    bridge = _Bridge(mine, [], [_raw("R1", "1", 0)], [mine, "C:/other/Else.PcbDoc"])
    with pytest.raises(WrongBoard, match="Else.PcbDoc"):
        asyncio.run(read_pads(bridge, mine))
    assert bridge.pages == 1


def _text(tmp_path, board, more=""):
    pad = ("|RECORD=Pad|NET=0|COMPONENT={i}|LAYER=TOP|NAME=1|X={x}mil|Y=0mil|XSIZE=20mil|YSIZE=20mil"
           "|SHAPE=RECTANGLE|HOLESIZE=0mil|ROTATION= 0.00000000000000E+0000|PLATED=FALSE|PADMODE=0"
           "|OVERRIDEWITHV6_6SHAPES=FALSE|HOLETYPE=0|HOLEWIDTH=0mil"
           "|HOLEROTATION= 0.00000000000000E+0000")
    path = tmp_path / "board_text.txt"
    path.write_bytes("\r\n".join([
        f"|RECORD=Board|FILENAME={board}", "|RECORD=Net|ID=0|NAME=GND",
        "|RECORD=Component|ID=0", "|RECORD=Component|ID=1",
        "|RECORD=Text|COMPONENT=0|DESIGNATOR=True|TEXT=R1",
        "|RECORD=Text|COMPONENT=1|DESIGNATOR=True|TEXT=C1",
        pad.format(i=0, x=100), pad.format(i=1, x=110), more]).encode("latin-1"))
    return path


def test_the_pads_come_from_altiums_text_without_a_pad_page(tmp_path):
    board = tmp_path / "B.PcbDoc"
    path = _text(tmp_path, board)
    bridge = _Bridge(board, [], None, text=path)
    got = asyncio.run(drc_rules.pad_overlaps(bridge, str(board)))
    assert got == {"checked": True, "pads": 2, "count": 1,
                   "pairs": [{"a": "R1.1", "b": "C1.1", "net": "GND", "layer": TOP,
                              "x_mils": 105.0, "y_mils": 0.0}]}
    assert bridge.pages == 0 and not path.exists()


@pytest.mark.parametrize("board_in_text, more", [
    ("C:/other/Else.PcbDoc", ""),
    (None, "|RECORD=Pad|LAYER=SOMENEWLAYER|NAME=2"),
])
def test_text_it_cannot_use_reads_the_pads_through_the_script(tmp_path, board_in_text, more):
    board = tmp_path / "B.PcbDoc"
    path = _text(tmp_path, board_in_text or board, more)
    bridge = _Bridge(board, [], [_raw("R9", "1", 0)], text=path)
    got = asyncio.run(read_pads(bridge, str(board)))
    assert [p.comp for p in got] == ["R9"]
    assert bridge.pages == 1 and not path.exists()
