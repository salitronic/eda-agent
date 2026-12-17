# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""footprint_compare_drawing's picture shows oval lands and their holes.

SEEN with a DC jack: lands of 4.2 x 1.8 with a 1.0 x 3.5 slot were drawn as
plain rectangles with no hole, and given as round, as circles of 4.2. The
picture is what a person sets beside the datasheet figure, so a wrong slot
could not be seen in it.
"""
from __future__ import annotations

import pytest

from eda_agent.design.landpattern.compare_figure import _hole, _land, draw_lands
from eda_agent.design.landpattern.model import Pad

pytest.importorskip("PIL")

COPPER, WHITE = (232, 176, 96), (255, 255, 255)


def _box(points):
    xs, ys = [x for x, _ in points], [y for _, y in points]
    return max(xs) - min(xs), max(ys) - min(ys)


def _pad(**kw):
    return Pad(**{"number": "1", "x": 0, "y": 0, "width": 4.2, "height": 1.8,
                  "shape": "oval", **kw})


@pytest.mark.parametrize("shape", ["oval", "circle"])
def test_a_round_ended_land_keeps_both_its_sizes(shape):
    assert _box(_land(_pad(shape=shape), False)) == pytest.approx((4.2, 1.8), abs=0.02)
    turned = _land(_pad(shape=shape, rotation=90), False)
    assert _box(turned) == pytest.approx((1.8, 4.2), abs=0.02)


def test_its_corners_are_not_copper_and_a_rectangles_are():
    # Two lands side by side, so the picture's extent is known: the corner
    # of the land's box is read from the picture.
    def corner(shape):
        img = draw_lands([_pad(shape=shape)], 600, width_px=600)
        copper = [(x, y) for x in range(img.width) for y in range(img.height)
                  if img.getpixel((x, y)) == COPPER]
        x0, y0 = min(x for x, _ in copper), min(y for _, y in copper)
        return img.getpixel((x0 + 2, y0 + 2))
    assert corner("rect") == COPPER
    assert corner("oval") == WHITE


def test_a_slot_runs_along_the_land_and_turns_with_it():
    slot = dict(kind="tht", hole=1.0, hole_length=3.5)
    assert _box(_hole(_pad(**slot), False)) == pytest.approx((3.5, 1.0), abs=0.02)
    assert _box(_hole(_pad(rotation=90, **slot), False)) == pytest.approx((1.0, 3.5), abs=0.02)
    assert _box(_hole(_pad(hole_rotation=90, **slot), False)) == pytest.approx(
        (1.0, 3.5), abs=0.02)


def test_a_land_without_a_hole_draws_none():
    assert _hole(_pad(), False) == []


def test_the_hole_is_drawn_in_the_land():
    def copper(**kw):
        img = draw_lands([_pad(**kw)], 600, width_px=600)
        return sum(n for n, c in img.getcolors(1 << 20) if c == COPPER)
    solid = copper()
    drilled = copper(kind="tht", hole=1.0, hole_length=3.5)
    # 3.285 mm2 of slot out of 6.865 mm2 of land, the number drawn over both.
    assert drilled < 0.65 * solid


def test_seen_from_below_it_is_mirrored():
    top = _land(_pad(x=2, rotation=30), False)
    below = _land(_pad(x=2, rotation=30), True)
    assert below == [(-x, y) for x, y in top]
