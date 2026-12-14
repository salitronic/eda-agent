# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A footprint a template names is looked for on the symbol before the
template is placed.

sch_preview_template answered ok true with 0 errors for a template of 72
parts. sch_draw_template on the same template placed all 72 and then
refused: "Z505: its symbol has no footprint model '0402[1005]' (it has:
0805[2012])". Nothing was wired or saved, but the 72 parts stayed on the
open sheet. The placement can only choose among the symbol's own models,
so the question has an answer in the library before anything is placed.

The symbol's models are read with the library read the link tool already
uses, while that library is in front for the pin read.
"""
from __future__ import annotations

import asyncio

import pytest

PASSIVE = [
    {"designator": "1", "name": "1", "x": -100, "y": 0, "orientation": 2, "length": 100},
    {"designator": "2", "name": "2", "x": 100, "y": 0, "orientation": 0, "length": 100},
]


def _model(name: str, kind: str = "PCBLIB") -> dict:
    return {"model_name": name, "model_type": kind, "is_current": False}


class _Bridge:
    """A library whose symbols carry the models given; ``details`` None
    answers as scripts that give no models list."""

    def __init__(self, models=None, raises=False):
        self.models = models
        self.raises = raises
        self.calls: list[tuple[str, dict]] = []
        self.rows: list[dict] = []

    async def send_command_async(self, command, params=None, **kw):
        from eda_agent.bridge.exceptions import AltiumError
        from eda_agent.design.sch_template import place_symbol_pins
        params = dict(params or {})
        self.calls.append((command, params))
        if command == "library.get_pin_list":
            return {"pins": PASSIVE}
        if command == "library.get_component_details":
            if self.raises:
                raise AltiumError("Component not found in library")
            if self.models is None:
                return {"success": True}
            return {"name": params["component_name"],
                    "models": self.models.get(params["component_name"], [])}
        if command == "generic.get_sch_doc_pins":
            return {"pins": self.rows}
        if command == "generic.place_sch_components_from_library":
            n = 0
            for op in params["placements"].split("~~"):
                f = dict(kv.split("=", 1) for kv in op.split(";"))
                n += 1
                for p in place_symbol_pins(f["designator"], PASSIVE, int(f["x"]),
                                           int(f["y"]), int(f["rotation"])):
                    self.rows.append({
                        "refdes": p.designator, "pin_number": p.number, "pin_name": p.name,
                        "x_mils": p.root_x, "y_mils": p.root_y,
                        "orientation": p.orientation, "pin_length_mils": 100})
            return {"placed": n, "footprints_chosen": n}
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

    def use(bridge):
        monkeypatch.setattr(mod, "get_bridge", lambda: bridge)
        return captured

    return use


def _template(fp1="0402[1005]", fp2="0402[1005]"):
    return {
        "parts": [{"designator": "Z502", "lib_reference": "Inductor", "library_path": "L.SchLib",
                   "x": 1000, "y": 1000, "footprint": fp1},
                  {"designator": "Z505", "lib_reference": "Inductor", "library_path": "L.SchLib",
                   "x": 1000, "y": 600, "footprint": fp2},
                  {"designator": "R1", "lib_reference": "RES", "library_path": "L.SchLib",
                   "x": 3000, "y": 1000}],
        "wires": [{"net": "MID", "path": ["Z502.1", [800, 600], "Z505.1"]}],
        "nets": {"MID": ["Z502.1", "Z505.1"]},
    }


def _commands(bridge):
    return [c for c, _ in bridge.calls]


def test_the_preview_refuses_a_footprint_the_symbol_lacks(tools):
    bridge = _Bridge({"Inductor": [_model("0805[2012]"), _model("L.step", "PCB3DLIB")]})
    out = asyncio.run(tools(bridge)["sch_preview_template"](_template()))
    assert not out["ok"]
    assert len(out["errors"]) == 1
    said = out["errors"][0]
    assert said.startswith("Z502, Z505: symbol Inductor has no footprint model '0402[1005]'")
    assert "(it has: 0805[2012])" in said and "lib_link_footprint" in said


def test_the_draw_refuses_it_before_anything_is_placed(tools):
    bridge = _Bridge({"Inductor": [_model("0805[2012]")]})
    out = asyncio.run(tools(bridge)["sch_draw_template"](_template(), "S.SchDoc"))
    assert out["stage"] == "symbols" and not out["ok"]
    assert "generic.place_sch_components_from_library" not in _commands(bridge)


def test_a_model_the_symbol_has_passes_whatever_its_case(tools, tmp_path):
    bridge = _Bridge({"Inductor": [_model("0805[2012]"), _model("0402[1005]")]})
    out = asyncio.run(tools(bridge)["sch_preview_template"](
        _template("0402[1005]", "0805[2012]".lower()), png_path=str(tmp_path / "p.png")))
    assert out["ok"], out.get("errors")


def test_only_symbols_whose_parts_name_a_footprint_are_read(tools, tmp_path):
    bridge = _Bridge({"Inductor": [_model("0402[1005]")]})
    asyncio.run(tools(bridge)["sch_preview_template"](
        _template(), png_path=str(tmp_path / "p.png")))
    read = [p["component_name"] for c, p in bridge.calls
            if c == "library.get_component_details"]
    assert read == ["Inductor"]


def test_a_symbol_with_no_footprint_model_at_all_says_none(tools):
    bridge = _Bridge({"Inductor": []})
    out = asyncio.run(tools(bridge)["sch_preview_template"](_template()))
    assert "(it has: none)" in out["errors"][0]


@pytest.mark.parametrize("bridge", [_Bridge(None), _Bridge(raises=True)])
def test_models_that_cannot_be_read_leave_it_to_the_placement(tools, bridge, tmp_path):
    out = asyncio.run(tools(bridge)["sch_preview_template"](
        _template(), png_path=str(tmp_path / "p.png")))
    assert out["ok"], out.get("errors")
