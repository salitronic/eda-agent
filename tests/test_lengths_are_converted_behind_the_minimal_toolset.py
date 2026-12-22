# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A tool reached through tool_invoke under the minimal toolset has its
lengths converted like any other.

Under ``EDA_AGENT_TOOLSET=minimal`` the tools live in a registry and the
server lists two. The server converts a call's lengths by the signature of
the tool that tool_invoke names, and it could not find that tool, so the
arguments went through as given while the reply was still converted.
SEEN in a mil session: footprint_check_3d_model was given a courtyard of
[593.3, -350.4, 742.1, 547.2] mil and offsets 669.29 / 99.02 as a plain
list and numbers; the reply's courtyard was [23358.27, ...] (39.37 times
off), no pad lay under a terminal, and the reason said the model "may be
of another package". The same call on a full toolset passed.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

TOOL = "footprint_check_3d_model"
PADS = [{"designator": "1", "x": 728.347, "y": -287.402,
         "x_size": 27.559, "y_size": 7.874}]
YARD = [593.3, -350.4, 742.1, 547.2]


@pytest.fixture
def seen(monkeypatch, tmp_path):
    """The 3D check with the STEP reading replaced: what reached it."""
    from eda_agent.config import get_config
    from eda_agent.design import model_fit
    monkeypatch.setattr(get_config(), "workspace_dir", tmp_path, raising=False)
    got: dict[str, Any] = {}

    def fit_report(step_path, pads, **kw):
        got.update(pads=pads, **kw)
        return {"ok": True, "courtyard": kw.get("courtyard"),
                "body_box_mm": [0, 0, 2.54, 2.54]}

    monkeypatch.setattr(model_fit, "fit_report", fit_report)
    return got


@pytest.fixture(scope="module")
def minimal():
    from eda_agent.server import _CompactFastMCP
    from eda_agent.tools import register_backend
    server = _CompactFastMCP("minimal")
    register_backend(server, "altium", "minimal")
    return server


def _invoke(server, arguments: dict, **beside) -> dict:
    out = asyncio.run(server.call_tool(
        "tool_invoke", {"name": TOOL, "arguments": arguments, **beside}))
    body = out[1] if isinstance(out, tuple) else json.loads(out[0].text)
    assert "error" not in body, body
    return body["result"]


def test_the_server_knows_the_signature_of_a_tool_it_does_not_list(minimal):
    from eda_agent.server import _tool_params
    listed = {t.name for t in asyncio.run(minimal.list_tools())}
    assert TOOL not in listed
    assert {"pads", "courtyard", "offset_x"} <= _tool_params(minimal, TOOL)


def test_lengths_reach_the_tool_in_its_unit(minimal, seen):
    out = _invoke(minimal, {"step_path": "a.step", "pads": PADS, "courtyard": YARD,
                            "rotation": 0, "offset_x": 669.29, "offset_y": 99.02})
    assert seen["courtyard"] == pytest.approx([15.0698, -8.9002, 18.8493, 13.8989], abs=1e-3)
    assert seen["offset_x"] == pytest.approx(17.0, abs=1e-3)
    assert seen["pads"][0]["x"] == pytest.approx(18.5, abs=1e-3)
    assert seen["pads"][0]["y_size"] == pytest.approx(0.2, abs=1e-3)
    # It came back as 23358: given in mil, taken as mm, returned in mil.
    assert out["courtyard"] == pytest.approx(YARD) and out["length_units"] == "mil"
    assert out["body_box_mils"] == pytest.approx([0, 0, 100, 100])


def test_in_the_tools_own_unit_nothing_is_scaled(minimal, seen):
    mm = [{"designator": "1", "x": 18.5, "y": -7.3, "x_size": 0.7, "y_size": 0.2}]
    out = _invoke(minimal, {"step_path": "a.step", "pads": mm,
                            "courtyard": [15.07, -8.9, 18.85, 13.9]}, length_units="mm")
    assert seen["pads"] == mm and seen["courtyard"] == [15.07, -8.9, 18.85, 13.9]
    assert out["courtyard"] == [15.07, -8.9, 18.85, 13.9] and out["length_units"] == "mm"


def test_a_list_given_as_text_is_read_and_converted(minimal, seen):
    _invoke(minimal, {"step_path": "a.step", "pads": json.dumps(PADS),
                      "courtyard": json.dumps(YARD)})
    assert seen["courtyard"] == pytest.approx([15.0698, -8.9002, 18.8493, 13.8989], abs=1e-3)
    assert seen["pads"][0]["x"] == pytest.approx(18.5, abs=1e-3)


def test_an_argument_the_tool_does_not_take_is_refused(minimal, seen):
    # As on the full toolset. It used to be dropped without a word.
    with pytest.raises(Exception, match="courtyrad"):
        asyncio.run(minimal.call_tool("tool_invoke", {"name": TOOL, "arguments": {
            "step_path": "a.step", "pads": PADS, "courtyrad": YARD}}))
    assert not seen


def test_a_unit_put_inside_the_arguments_is_told_where_it_goes(minimal, seen):
    # "Beside a call's arguments" reads as inside them; beside name it works
    # (test_in_the_tools_own_unit_nothing_is_scaled).
    with pytest.raises(Exception, match="beside name, not inside arguments"):
        asyncio.run(minimal.call_tool("tool_invoke", {"name": TOOL, "arguments": {
            "step_path": "a.step", "pads": PADS, "length_units": "mm"}}))
    assert not seen


def test_a_drawn_models_text_says_the_unit_its_numbers_are_read_in(minimal):
    """lib_create_3d_model said mm, and a mil session's -1.5 meant as mm
    reached it as -0.0381."""
    from eda_agent import lengths
    params = {"footprint_name", "solids", "drawing", "source"}
    out = lengths.args_in("lib_create_3d_model", {
        "solids": [{"kind": "dot", "cx": 100, "cy": 0, "r": 10, "z1": 40}],
        "drawing": {"height": 40}}, "mil", params)
    assert out["solids"][0]["cx"] == pytest.approx(2.54)
    assert out["drawing"]["height"] == pytest.approx(1.016)
    from eda_agent.tools import library
    from pathlib import Path
    text = Path(library.__file__).read_text(encoding="utf-8")
    text = text[text.index("async def lib_create_3d_model("):][:6000]
    assert "primitives in the SESSION's unit" in text and "primitives in mm" not in text
