# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Read-only live pages must stay distinct from a complete board model."""
import asyncio

import pytest

from eda_agent import lengths
from eda_agent.tools import pcb
from eda_agent.tools.metadata import READONLY, interaction_of
from eda_agent.tools.registry import ToolRegistry

FILE = r"\\server\boards\PCB A\Demo.PcbDoc"
TRACK = {"k": "track", "net": "BUS A", "comp": "", "layer": "TopLayer",
         "v": [-20000, 0, 20000, 0, 1000], "bounds": [-20500, -500, 20500, 500]}


class Board:
    def __init__(self):
        self.calls = []
        self.rows = [TRACK]
        self.changes = {}

    async def send_command_async(self, command, args, **kwargs):
        self.calls.append((command, args))
        name = args["section"]
        page = {"section": name, "file": FILE, "units": "coord", "coord_per_mil": 10000,
                "scope_version": 1, "offset": int(args["offset"]), "count": len(self.rows),
                "more": False, name: self.rows}
        for key in ("routes_only", "bounds_only"):
            if key in args:
                page[key] = args[key] == "true"
        return {**page, **self.changes}


@pytest.fixture()
def reader(monkeypatch):
    board = Board()
    monkeypatch.setattr(pcb, "get_bridge", lambda: board)
    registry = ToolRegistry()
    pcb.register_pcb_tools(registry)
    fn = next(t.fn for t in asyncio.run(registry.list_tools()) if t.name == "pcb_read_geometry")

    def get(**opts):
        return asyncio.run(fn(**{"expect_file": FILE, **opts}))

    return board, get


def test_one_batch_for_many_routes_and_filtered_paging(reader):
    board, get = reader
    board.changes = {"more": True}
    out = get(nets=[" BUS A ", "bus a", "BUS B"], routes_only=True, offset=3, limit=1)
    assert interaction_of("pcb_read_geometry") == READONLY
    assert board.calls == [("pcb.get_layout_model", {
        "section": "copper", "expect_file": FILE, "scope_version": "1",
        "routes_only": "true", "nets": "BUS A,BUS B", "offset": "3", "limit": "1"})]
    assert out["partial"] and out["next_offset"] == 4 and out["copper"] == [TRACK]


def test_crossing_neighbours_and_unknown_extents_are_retained(reader):
    board, get = reader
    board.rows = [TRACK, dict(TRACK, net="GND"), dict(TRACK, net="", pour_net="BUS A"),
                  dict(TRACK, net="other", bounds=None)]
    out = get(nets=["BUS A"], bounds=[-0.01, 0, 0.00001, 1], margin=0.00001,
              include_neighbors=True, bounds_only=True)
    params = board.calls[0][1]
    assert "nets" not in params and "layer" not in params
    assert set(params["kinds"].split(",")) == {"polygon", "fill", "track", "arc", "via", "region"}
    assert params["bounds_only"] == "true"
    assert out["window_coord"] == [-101, -1, 1, 10001]
    assert [row["target"] for row in out["copper"]] == [True, False, True, False]
    assert all("v" not in row for row in out["copper"])
    assert out["unknown_bounds"] == 1 and out["next_offset"] is None
    assert "target" not in TRACK


def test_mm_converts_input_and_scale_without_touching_raw_geometry(reader):
    board, get = reader
    pad = {"comp": "U1", "name": "AA5", "net": "BUS A", "x": 10000, "y": 12345,
           "hole": 10000, "bounds": [0, 0, 20000, 22345]}
    board.rows = [pad]
    tool = "pcb_read_geometry"
    args = {"bounds": [0.0254, 0.0254, 2.54, 2.54], "margin": 0.0254}
    inputs = lengths.args_in(tool, args, "mm", args)
    out = get(section="pads", components=["u1"], nets=["BUS A"], **inputs)
    assert out["window_coord"] == [0, 0, 1010000, 1010000]
    assert board.calls[0][1]["components"] == "u1"
    mm = lengths.reply_in(tool, out, "mm")
    assert mm["pads"] == [pad] and "coord_per_mil" not in mm
    assert mm["coord_per_mm"] == pytest.approx(10000 / 0.0254)
    assert lengths.reply_in(tool, out, "mil")["coord_per_mil"] == 10000


def test_component_identity_and_empty_page(reader):
    board, get = reader
    board.rows = [{"ref": "R2", "bounds": [1, 2, 3, 4], "bbox": [1, 2, 3, 4]}]
    assert get(section="components", components=["R2"])["count"] == 1
    board.rows = []
    out = get(section="components", components=["R8"])
    assert out["count"] == 0 and not out["more"] and out["components"] == []


@pytest.mark.parametrize("opts", [
    {}, {"nets": []}, {"nets": ["AB,C"]}, {"nets": ["X", " "]}, {"components": []},
    {"bounds": [1, 2, 3]}, {"bounds": [2, 1, 1, 2]}, {"bounds": [0, 0, 1, float("inf")]},
    {"bounds": [0, 0, 1, 2], "margin": -1}, {"margin": 2, "nets": ["X"]},
    {"bounds": [0, 0, 214749, 2]}, {"expect_file": "Demo.PcbDoc", "nets": ["X"]},
    {"section": "text", "components": ["U1"]}, {"section": "components", "nets": ["X"]},
    {"section": "pads", "layer": "TopLayer"}, {"kinds": "track,typo"}, {"kinds": "grouped"},
    {"kinds": "track", "routes_only": True, "nets": ["X"]}, {"routes_only": True},
    {"include_neighbors": True, "nets": ["X"]}, {"include_neighbors": True,
     "bounds": [0, 0, 1, 2], "nets": ["X"], "layer": "TopLayer"},
    {"nets": ["X"], "limit": 0}, {"nets": ["X"], "offset": -1},
])
def test_bad_input_never_broadens_the_read(reader, opts):
    board, get = reader
    assert not get(**opts)["ok"]
    assert board.calls == []


@pytest.mark.parametrize("changes", [
    {"scope_version": None}, {"scope_version": True}, {"count": 2}, {"more": True},
    {"offset": 1}, {"file": r"D:\other\Demo.PcbDoc"}, {"section": "pads"},
    {"units": "mm"}, {"more": 0}, {"error": "failed"}, {"copper": None},
    {"copper": [{}]}, {"copper": [dict(TRACK, net="not requested")]},
    {"copper": [dict(TRACK, bounds=[100000, 0, 200000, 0])]}, {"routes_only": False},
])
def test_never_return_rows_on_stale_or_inconsistent_reply(reader, changes):
    board, get = reader
    board.changes = changes
    out = get(nets=["BUS A"], routes_only=True, bounds=[0, 0, 1, 1])
    assert not out["ok"] and "copper" not in out
