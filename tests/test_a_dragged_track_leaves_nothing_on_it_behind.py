# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A dragged track is refused when a via, a pad or an arc of its net is
joined to it between its ends, or a footprint's via at one of them. Only a
track ending there was seen, and the rest came loose without a word."""

from __future__ import annotations

import pytest

from eda_agent.layout import copper_edit as ce
from eda_agent.layout.model import Arc, Layer, LayoutBoard, Pad, PadCopper, Track, Via


def _board() -> LayoutBoard:
    b = LayoutBoard(name="t", outline=[(0, 0), (1000, 0), (1000, 600), (0, 600)],
                    layers=[Layer("TopLayer", "signal", 0), Layer("MidLayer1", "signal", 1),
                            Layer("BottomLayer", "signal", 2)])
    b.tracks.append(Track("TopLayer", 100, 100, 200, 100, 10, "A"))
    return b


def _via(x, y, net="A", comp="", low="TopLayer", high="BottomLayer") -> Via:
    return Via(x, y, 20, 10, low, high, net, comp=comp)


def _pad(x, y, net="A", layer="TopLayer") -> Pad:
    return Pad("U1", "1", x, y, net=net, copper=[PadCopper(layer, "rect", 20, 20)])


@pytest.mark.parametrize("kind, item, says", [
    ("vias", _via(150, 100), "a via lies on the moved track at (150.0, 100.0)"),
    ("vias", _via(150, 103), "a via lies on the moved track"),
    ("vias", _via(150, 100, comp="U1"), "a via of U1 lies on the moved track"),
    ("vias", _via(200, 100, comp="U1"), "a via of U1 lies on the moved track"),
    ("pads", _pad(150, 100), "the moved track crosses U1-1"),
    ("arcs", Arc("TopLayer", 150, 150, 50, 270, 360, 10, "A"), "an arc ends partway"),
])
def test_copper_joined_along_the_track_refuses_the_drag(kind, item, says):
    b = _board()
    getattr(b, kind).append(item)
    plan = ce.drag(b, track=0, dy=60)
    assert len(plan.refused) == 1 and says in plan.refused[0]
    assert plan.tracks == [] and plan.vias == []


@pytest.mark.parametrize("kind, item", [
    ("vias", _via(150, 300)),                                     # not on it
    ("vias", _via(150, 100, low="MidLayer1")),                    # does not reach its layer
    ("vias", _via(150, 100, net="B")),                            # was never joined to it
    ("pads", _pad(150, 100, layer="BottomLayer")),
    ("arcs", Arc("BottomLayer", 150, 150, 50, 270, 360, 10, "A")),
])
def test_copper_not_joined_to_the_track_does_not(kind, item):
    b = _board()
    getattr(b, kind).append(item)
    assert ce.drag(b, track=0, dy=-60).refused == []


def test_a_free_via_at_an_end_still_moves_with_the_track():
    b = _board()
    b.vias.append(_via(200, 100))
    plan = ce.drag(b, track=0, dy=60)
    assert plan.refused == [] and plan.vias[0]["to"] == [200.0, 160.0]


def test_a_pad_under_an_end_is_named_once():
    b = _board()
    b.pads.append(_pad(200, 100))
    assert len(ce.drag(b, track=0, dy=60).refused) == 1
