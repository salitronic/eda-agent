# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A part whose symbol has no pins is previewed and drawn from a template.

A fiducial, a logo or a mounting mark has no pins by design. With six
fiducials on a symbol of two circles, sch_preview_template answered
ok false with "no pins known for FID1" for each, so they had to be taken
out of the template and placed after the draw.

The library read tells the two cases apart: a symbol that was read and has
no pins is listed with an empty pin list, a part that could not be read is
a problem before the template is built. A designator the template does not
place is still an error.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.design import sch_template as st

PASSIVE = [
    {"designator": "1", "name": "1", "x": -100, "y": 0, "orientation": 2, "length": 100},
    {"designator": "2", "name": "2", "x": 100, "y": 0, "orientation": 0, "length": 100},
]
PINS = {"RES": PASSIVE, "FIDUCIAL": []}


class _Bridge:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.rows: list[dict] = []

    async def send_command_async(self, command, params=None, **kw):
        params = dict(params or {})
        self.calls.append((command, params))
        if command == "library.get_pin_list":
            if "component_names" in params:
                return {"components": [{"pins": PINS[n]}
                                       for n in params["component_names"].split("|")]}
            return {"pins": PINS[params["component_name"]]}
        if command == "generic.get_sch_doc_pins":
            return {"pins": self.rows}
        if command == "generic.place_sch_components_from_library":
            placed = 0
            for op in params["placements"].split("~~"):
                f = dict(kv.split("=", 1) for kv in op.split(";"))
                placed += 1
                for p in st.place_symbol_pins(f["designator"], PINS[f["lib_reference"]],
                                              int(f["x"]), int(f["y"]), int(f["rotation"])):
                    self.rows.append({
                        "refdes": p.designator, "pin_number": p.number, "pin_name": p.name,
                        "x_mils": p.root_x, "y_mils": p.root_y,
                        "orientation": p.orientation, "pin_length_mils": 100})
            return {"placed": placed}
        return {"success": True}


@pytest.fixture
def tools(monkeypatch):
    from eda_agent.tools import sch_template as mod
    captured = {}

    class _Capture:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    mod.register_sch_template_tools(_Capture())
    bridge = _Bridge()
    monkeypatch.setattr(mod, "get_bridge", lambda: bridge)
    return captured, bridge


TEMPLATE = {
    "parts": [{"designator": "R1", "lib_reference": "RES", "library_path": "L.SchLib",
               "x": 1000, "y": 1000},
              {"designator": "R2", "lib_reference": "RES", "library_path": "L.SchLib",
               "x": 1000, "y": 600},
              {"designator": "FID1", "lib_reference": "FIDUCIAL", "library_path": "L.SchLib",
               "x": 3000, "y": 1000},
              {"designator": "FID2", "lib_reference": "FIDUCIAL", "library_path": "L.SchLib",
               "x": 3000, "y": 600}],
    "wires": [{"net": "MID", "path": ["R1.1", [800, 600], "R2.1"]}],
    "ports": [{"net": "VCC", "at": "R1.2"}, {"net": "GND", "at": "R2.2"}],
    "nets": {"MID": ["R1.1", "R2.1"]},
}


def _part_errors(report: dict) -> list:
    return [e for e in report.get("errors", [])
            if isinstance(e, dict) and e.get("check") == "part"]


def test_a_symbol_read_with_no_pins_is_no_error():
    pins = {"R1": st.place_symbol_pins("R1", PASSIVE, 1000, 1000, 0),
            "R2": st.place_symbol_pins("R2", PASSIVE, 1000, 600, 0),
            "FID1": [], "FID2": []}
    d = st.build(TEMPLATE, pins)
    assert d.ok, d.report()["errors"]
    assert "FID1" not in d.bodies


def test_a_part_that_is_not_known_at_all_is_still_an_error():
    pins = {"R1": st.place_symbol_pins("R1", PASSIVE, 1000, 1000, 0),
            "R2": st.place_symbol_pins("R2", PASSIVE, 1000, 600, 0), "FID1": []}
    errors = _part_errors(st.build(TEMPLATE, pins).report())
    assert [e["where"] for e in errors] == ["FID2"]
    assert "no pins known for FID2" in errors[0]["detail"]


def test_a_part_of_a_symbol_that_shows_none_of_its_pins_is_still_an_error():
    template = {"parts": [{"designator": "U1", "lib_reference": "X", "x": 0, "y": 0, "part": 2}]}
    pins = {"U1": st.place_symbol_pins("U1", PASSIVE, 0, 0, 0)}
    assert _part_errors(st.build(template, pins).report())


def test_the_preview_passes_with_pinless_parts(tools, tmp_path):
    fns, _ = tools
    out = asyncio.run(fns["sch_preview_template"](TEMPLATE, png_path=str(tmp_path / "p.png")))
    assert out["ok"], out.get("errors")


def test_the_draw_places_them_and_wires_the_rest(tools, tmp_path):
    fns, bridge = tools
    out = asyncio.run(fns["sch_draw_template"](TEMPLATE, "S.SchDoc",
                                               png_path=str(tmp_path / "p.png")))
    assert out["stage"] == "done" and out["ok"], out
    placements = dict(bridge.calls)["generic.place_sch_components_from_library"]["placements"]
    assert "designator=FID1" in placements and "designator=FID2" in placements
    assert "generic.place_wires" in [c for c, _ in bridge.calls]
