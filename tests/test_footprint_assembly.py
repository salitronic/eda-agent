# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Library zero belongs to the new footprint, never to the placement file."""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.design import footprint_assembly as policy
from eda_agent.design.footprint_gen import generate_footprint
from eda_agent.design.landpattern.emit import model_from_package
from eda_agent.design.landpattern.model import Arc, Circle
from tests.design import _landpattern_cases as cases
from tests.test_footprint_from_package_tools import FakeAltium, altium  # noqa: F401
from tests.test_footprint_tool_fixes import _Recorder, _library_tools


DIODE = {"role": "diode", "pins": {"1": "K", "2": "A"}}


@pytest.mark.parametrize("spec", [cases.soic8, cases.tssop8, cases.sot23_5,
                                  cases.qfn16, cases.qfn14_rect])
def test_ic_zero_is_idempotent_and_preserves_the_drawing(spec):
    model = model_from_package(spec().to_dict())
    model.graphics.append(Arc("silk", 2, 3, 0.1, 320, -80, 0.1))
    original = model.to_dict()
    turned, report = policy.package(model, {"role": "ic"})
    assert report["rotation_ccw"] == 90
    assert turned.pad("1").x < 0 and turned.pad("1").y < 0
    assert turned.pin1 == (-model.pin1[1], model.pin1[0])
    assert turned.courtyard.points == [(-y, x) for x, y in model.courtyard.points]
    for p, q in zip(model.pads, turned.pads):
        assert (q.number, q.x, q.y) == (p.number, -p.y, p.x)
        assert q.rotation == (p.rotation + 90) % 360
        for a, b in zip(p.paste_apertures, q.paste_apertures):
            assert (b.x, b.y, b.width, b.height) == (-a.y, a.x, a.height, a.width)
    assert turned.graphics[-1] == Arc("silk", -3, 2, 0.1, 50, -80, 0.1)
    assert turned.body.x0 == -model.body.y1
    assert model.to_dict() == original
    assert policy.package(turned, {"role": "ic"})[1]["rotation_ccw"] == 0


def test_standard_turns_pad_dimensions_art_and_courtyard():
    src = generate_footprint("dual", 8, row_span=200, pad_w=60, pad_h=24)
    dst, report = policy.standard(src, "dual", {}, 0)
    assert report["rotation_ccw"] == 90
    assert (dst.width_mils, dst.height_mils) == (src.height_mils, src.width_mils)
    p = dst.pads[0]
    assert (p["x"], p["y"], p["x_size"], p["y_size"]) == (-75, -100, 24, 60)
    assert src.silk_tracks and src.courtyard_tracks
    for a, b in zip(src.all_tracks(), dst.all_tracks()):
        assert (b["x1"], b["y1"], b["x2"], b["y2"]) == (
            -a["y1"], a["x1"], -a["y2"], a["x2"])


def test_default_and_per_call_override(monkeypatch, altium):
    run, _ = altium
    monkeypatch.delenv("EDA_AGENT_FOOTPRINT_POLICY", raising=False)
    args = dict(package=cases.soic8().to_dict(), model_3d="none")
    legacy = run(**args)
    assert legacy["ok"] and "assembly" not in legacy
    monkeypatch.setenv("EDA_AGENT_FOOTPRINT_POLICY", "lower_left")
    out = run(FakeAltium(), **args)
    assert out["ok"] and out["assembly"]["rotation_ccw"] == 90
    assert out["readback"]["ok"]
    assert out["pin1"] == [-legacy["pin1"][1], legacy["pin1"][0]]
    assert run(FakeAltium(), **args, assembly={"policy": "off"})["pads"] == legacy["pads"]


def test_sod_needs_positive_polarity_evidence(altium):
    run, box = altium
    args = dict(package=cases.sod123().to_dict(), model_3d="none")
    for config in ({}, {"pins": {"1": "A", "2": "K"}}, {"pins": {"1": "K"}},
                   {"policy": "typo"}, {"role": "unknown"}, {"pin": {}}):
        out = run(**args, assembly=config)
        assert not out["ok"] and not out["created"]
        assert not box["bridge"].calls
    out = run(**args, assembly=DIODE)
    assert out["ok"] and out["assembly"]["rotation_ccw"] == 0
    assert out["pads"][0]["x"] < out["pads"][1]["x"]
    model = model_from_package(args["package"])
    assert any(isinstance(g, Circle) and g.x < 0 for g in model.layer("silk"))


def test_standard_creation_checks_before_any_write(monkeypatch):
    bridge = _Recorder()
    tool = _library_tools(monkeypatch, bridge)["lib_create_standard_footprint"]
    bad = asyncio.run(tool(name="Q", family="quad", pin_count=16,
                           row_span=200, exposed_pad=60, assembly={}))
    assert not bad["ok"] and not bridge.calls
    out = asyncio.run(tool(name="D", family="chip", pin_count=2,
                           pitch=90, assembly=DIODE, courtyard_layer="Mechanical1"))
    assert out["assembly"]["role"] == "diode"
    assert out["tracks"] > len(generate_footprint("chip", 2, pitch=90).all_tracks())


def test_ambiguous_parts_and_bad_maps():
    pads = [("1", 0, 0), ("2", 0, 1), ("3", 1, 0)]
    report = policy.decide({}, "sot23", pads)
    assert report["rotation_ccw"] == 0 and report["review"]
    with pytest.raises(ValueError, match="centre line"):
        policy.decide({"role": "ic"}, "custom", pads[:2])
    with pytest.raises(ValueError, match="unambiguous"):
        policy.decide({"role": "ic"}, "custom", pads + [pads[0]])
    with pytest.raises(ValueError, match="exposed"):
        policy.decide({"pins": {"1": "VCC", "2": "OUT"}}, "son", pads)
    with pytest.raises(ValueError, match="diode"):
        policy.decide(DIODE, "import", pads[:2], {"1": "A", "2": "K"})


def test_paste_windows_and_manual_openings():
    model = model_from_package(cases.qfn16().to_dict())
    ep = next(p for p in model.pads if p.role == "thermal")
    a, b = ep.paste_apertures[:2]
    a.x, a.y = b.x, b.y
    with pytest.raises(ValueError, match="overlapping"):
        policy.package(model, {})
    a.x = 100
    with pytest.raises(ValueError, match="bounds"):
        policy.package(model, {})
    ep.paste_apertures.clear()
    with pytest.raises(ValueError, match="no paste"):
        policy.package(model, {})
    for label in ("mask", "paste"):
        model = model_from_package(cases.soic8().to_dict())
        setattr(model.pads[0], label + "_expansion", -5)
        with pytest.raises(ValueError, match=label):
            policy.package(model, {})


@pytest.mark.parametrize("confirmed", [True, False])
def test_native_step_link_must_confirm_rotation(altium, monkeypatch, confirmed):
    from eda_agent.design import models3d

    run, box = altium
    bridge = box["bridge"]
    send = bridge.send_command_async

    async def reply(command, params=None, **kw):
        if command == "library.link_3d_model":
            assert params["rotation_z"] == 90
            return {"success": True, "applied": {"rotation": confirmed}}
        return await send(command, params, **kw)

    monkeypatch.setattr(bridge, "send_command_async", reply)
    monkeypatch.setattr(models3d, "write_step", lambda plan, path, name:
                        {"ok": True, "path": str(path), "writer": "fake"})
    out = run(package=cases.soic8().to_dict(), assembly={})
    assert out["ok"] is confirmed
    if not confirmed:
        assert out["created"] and "rotation" in out["reason"]
    else:
        assert out["model_3d"]["kind"] == "step"


@pytest.mark.parametrize("source", ["kicad", "easyeda"])
def test_import_plans_turn_after_the_model_without_saving(source, monkeypatch, tmp_path):
    from eda_agent.libimport import easyeda
    from eda_agent.libimport.kicad.reader import read_kicad_footprint

    mod = ('(footprint "D" (version 20251024) (layer "F.Cu")'
           ' (pad "1" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))'
           ' (pad "2" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask")))')
    path = tmp_path / "D.kicad_mod"
    path.write_text(mod, encoding="utf-8")
    model = tmp_path / "D.step"
    model.touch()
    args = dict(footprint_path=str(path), model_3d_path=str(model))
    if source == "easyeda":
        component = read_kicad_footprint(mod)
        component.footprint.model_3d_path = str(model)
        monkeypatch.setattr(easyeda, "parse_component", lambda payload: component)
        path = tmp_path / "part.json"
        path.write_text("{}", encoding="utf-8")
        args = dict(payload_path=str(path))
    tool = _library_tools(monkeypatch, _Recorder())[f"lib_{source}_import"]
    out = asyncio.run(tool(**args, schlib_path="s.SchLib", pcblib_path="p.PcbLib",
                           assembly=DIODE))
    assert out["ok"], out
    steps = out["steps"]
    assert steps[-2]["tool"] == "lib_link_3d_model"
    assert steps[-1] == {"tool": "lib_rotate_footprint", "args": {
        "footprint": "D", "library_path": "p.PcbLib", "angle": 180, "save": False}}
    assert out["summary"]["step_count"] == len(steps)


def test_imported_symbol_controls_polarity_and_turn_precedes_link():
    plan = {"summary": {"footprint": "Diode"}, "warnings": [], "steps": [
        {"tool": "lib_add_pins", "args": {"pins": [
            {"designator": "1", "name": "K"}, {"designator": "2", "name": "A"}]}},
        {"tool": "lib_create_footprint", "args": {}},
        {"tool": "lib_add_footprint_pads", "args": {"pads": [
            {"designator": "1", "x": 0, "y": -3},
            {"designator": "2", "x": 0, "y": 3}]}},
        {"tool": "app_set_active_document", "args": {"file_path": "s.SchLib"}},
        {"tool": "lib_link_footprint", "args": {}},
    ]}
    pins = plan["steps"][0]["args"]["pins"]
    pins[0]["name"], pins[1]["name"] = "A", "K"
    with pytest.raises(ValueError, match="diode"):
        policy.import_plan(plan, "p.PcbLib", {})
    assert len(plan["steps"]) == 5
    pins[0]["name"], pins[1]["name"] = "K", "A"
    policy.import_plan(plan, "p.PcbLib", {})
    assert plan["steps"][-3]["tool"] == "lib_rotate_footprint"
    assert plan["steps"][-3]["args"]["angle"] == 270


def test_qfn_windows_are_emitted_and_read_back_after_turn(altium):
    run, box = altium
    out = run(package=cases.qfn16().to_dict(), assembly={}, model_3d="none")
    assert out["ok"] and out["readback"]["ok"]
    assert out["assembly"]["rotation_ccw"] == 90
    assert out["created"]["regions"] == 4
    assert any(p["paste_expansion"] for p in box["bridge"].pads)
