# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""app_sch_display: the schematic canvas shown dark on this screen only.

The overlay itself is a window on the desktop; what is checked here is
every decision it makes: the colour transform, which window it covers,
when it shows, how it is started and stopped, and the tool's replies.
"""
from __future__ import annotations

import asyncio
import colorsys

import pytest

from eda_agent.tools import uiauto
from eda_agent.ui import sch_display as sd


def _tools():
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def reg(fn):
                tools[fn.__name__] = fn
                return fn
            return reg

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    uiauto.register_uiauto_tools(_Mcp())
    return tools


# ---------------------------------------------------------------- colours
def test_white_goes_black_and_black_goes_white():
    assert sd.transform((1, 1, 1)) == pytest.approx((0, 0, 0), abs=1e-5)
    assert sd.transform((0, 0, 0)) == pytest.approx((1, 1, 1), abs=1e-5)


def test_grey_is_a_plain_inversion():
    assert sd.transform((0.25, 0.25, 0.25)) == pytest.approx((0.75, 0.75, 0.75), abs=1e-5)


def test_a_colour_keeps_its_hue_and_flips_its_brightness():
    for rgb in ((0, 0, 0.5), (0.5, 0, 0), (1, 1, 0.69), (0.64, 0.76, 0.96)):
        out = sd.transform(rgb)
        hue_in, light_in, _ = colorsys.rgb_to_hls(*rgb)
        hue_out, light_out, _ = colorsys.rgb_to_hls(*out)
        assert hue_out == pytest.approx(hue_in, abs=0.02), rgb
        assert (light_out > 0.5) == (light_in < 0.5), rgb


def test_navy_text_becomes_light_blue():
    r, g, b = sd.transform((0, 0, 0.5))
    assert b == pytest.approx(1.0) and r > 0.6 and g > 0.6 and b > r


# ---------------------------------------------------------------- the canvas
def test_the_largest_visible_canvas_is_covered():
    seen = [(1, "SchView", False, (0, 0, 2000, 2000)),     # a sheet behind
            (2, "SchView", True, (0, 0, 800, 600)),
            (3, "TPanelFrame", True, (0, 0, 3000, 3000)),  # not a canvas
            (4, "SchView", True, (0, 0, 100, 100))]
    assert sd.pick_canvas(seen) == 2


def test_the_largest_wins_whatever_the_order():
    seen = [(4, "SchView", True, (0, 0, 100, 100)),
            (2, "SchView", True, (0, 0, 800, 600))]
    assert sd.pick_canvas(seen) == 2


def test_no_canvas_when_none_shows():
    assert sd.pick_canvas([(1, "SchView", False, (0, 0, 900, 900))]) is None
    assert sd.pick_canvas([]) is None


@pytest.mark.parametrize("front, rect", [
    (False, (10, 20, 810, 620)),          # another application in front
    (True, None),                         # Altium in front, no schematic
    (True, (0, 0, 40, 600)),              # a collapsed sliver
])
def test_hidden_unless_altium_shows_a_canvas(front, rect):
    assert sd.placement(front, rect) is None


def test_placed_exactly_over_the_canvas():
    assert sd.placement(True, (10, 20, 810, 620)) == (10, 20, 800, 600)


# ---------------------------------------------------------------- start / stop
def test_start_runs_the_module_once_and_waits_for_it():
    launched = []
    state = {"on": False}

    def launch(argv):
        launched.append(argv)
        state["on"] = True

    assert sd.start(wait=1, launch=launch, is_running=lambda: state["on"]) is True
    assert len(launched) == 1 and launched[0][1:] == ["-m", "eda_agent.ui.sch_display"]
    assert sd.start(wait=1, launch=launch, is_running=lambda: state["on"]) is True
    assert len(launched) == 1, "a second start made a second display"


def test_a_start_that_never_shows_answers_false():
    assert sd.start(wait=0.1, launch=lambda argv: None, is_running=lambda: False) is False


def test_stop_closes_it_and_waits():
    state = {"on": True, "closed": 0}

    def close():
        state["closed"] += 1
        state["on"] = False

    assert sd.stop(wait=1, is_running=lambda: state["on"], close=close) is True
    assert state["closed"] == 1
    assert sd.stop(wait=1, is_running=lambda: state["on"], close=close) is True
    assert state["closed"] == 1, "closed again although it was not running"


# ---------------------------------------------------------------- the tool
@pytest.fixture
def fake_display(monkeypatch):
    state = {"on": False, "starts": 0, "stops": 0, "works": True}
    monkeypatch.setattr(sd, "supported", lambda: True)
    monkeypatch.setattr(sd, "running", lambda: state["on"])

    def start():
        state["starts"] += 1
        state["on"] = state["works"]
        return state["on"]

    def stop():
        state["stops"] += 1
        state["on"] = False
        return True

    monkeypatch.setattr(sd, "start", start)
    monkeypatch.setattr(sd, "stop", stop)
    return state


def test_dark_starts_it_light_stops_it(fake_display):
    tool = _tools()["app_sch_display"]
    out = asyncio.run(tool(mode="dark"))
    assert out == {"ok": True, "mode": "dark", "changed": True}
    out = asyncio.run(tool(mode="DARK"))
    assert out == {"ok": True, "mode": "dark", "changed": False}
    assert fake_display["starts"] == 1
    out = asyncio.run(tool(mode="light"))
    assert out == {"ok": True, "mode": "light", "changed": True}
    assert fake_display["stops"] == 1


def test_light_when_already_light_stops_nothing(fake_display):
    out = asyncio.run(_tools()["app_sch_display"](mode="light"))
    assert out == {"ok": True, "mode": "light", "changed": False}
    assert fake_display["stops"] == 0


def test_no_mode_reads_and_changes_nothing(fake_display):
    out = asyncio.run(_tools()["app_sch_display"]())
    assert out == {"ok": True, "mode": "light", "changed": False}
    assert fake_display["starts"] == fake_display["stops"] == 0


def test_an_unknown_mode_is_refused(fake_display):
    out = asyncio.run(_tools()["app_sch_display"](mode="dim"))
    assert out["ok"] is False and "dim" in out["reason"]
    assert fake_display["starts"] == fake_display["stops"] == 0


def test_a_display_that_does_not_start_says_so(fake_display):
    fake_display["works"] = False
    out = asyncio.run(_tools()["app_sch_display"](mode="dark"))
    assert out["ok"] is False and out["mode"] == "light" and "start" in out["reason"]


def test_refused_off_windows(fake_display, monkeypatch):
    monkeypatch.setattr(sd, "supported", lambda: False)
    out = asyncio.run(_tools()["app_sch_display"](mode="dark"))
    assert out["ok"] is False and "Windows" in out["reason"]
    assert fake_display["starts"] == 0
