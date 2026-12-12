# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""What makes a board render read as a photograph: solder shaped as
molten solder wets a joint, the finishes' small unevenness, the routed
edge, and part models meshed and shaded finely enough to look round.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from eda_agent.render3d import engine as E
from eda_agent.render3d import look as L
from eda_agent.render3d import solder as S
from eda_agent.render3d.parts import _smooth, material_for


def _slope_deg(m: S.Meniscus, x: float, dx: float = 1e-4) -> float:
    return math.degrees(math.atan(abs(float(m.z(x + dx) - m.z(x - dx))) / (2 * dx)))


def test_a_full_fillet_meets_the_land_and_the_lead_at_their_contact_angles():
    m = S.Meniscus.new(0.6, 1.0)
    assert m.z(0.0) == pytest.approx(m.h) and m.z(m.l) == pytest.approx(0.0)
    assert _slope_deg(m, m.l - 1e-3) == pytest.approx(S.THETA_LAND, abs=1.0)
    # Up the lead the surface stands THETA_LEAD off the wall.
    assert _slope_deg(m, 1e-3) == pytest.approx(90 - S.THETA_LEAD, abs=1.5)


def test_a_lean_joint_stays_pinned_at_the_land_edge_and_flatter():
    lean = S.Meniscus.new(0.6, 0.05)
    assert lean.h == pytest.approx(0.05, rel=1e-3)
    assert _slope_deg(lean, lean.l - 1e-3) < S.THETA_LAND


def test_the_paste_sets_how_high_solder_climbs():
    small = S.Meniscus.by_volume(0.6, 0.8, 1.0, 0.01)
    big = S.Meniscus.by_volume(0.6, 0.8, 1.0, 0.05)
    assert small.h < big.h <= 0.8
    assert small.area() * 1.0 == pytest.approx(0.01, rel=0.05)
    # More than the wall can hold stops at the wall.
    assert S.Meniscus.by_volume(0.6, 0.3, 1.0, 10.0).h <= 0.3 + 1e-9


def test_a_gull_wing_foot_gets_a_toe_and_a_heel_fillet_from_its_model():
    # A lead's foot lying on the land from 1.0 to 1.6 mm out, its bend
    # rising at 1.0, seen as the model's points (x out from the part).
    foot = [(x, y, 0.0) for x in np.linspace(1.0, 1.6, 13) for y in (-0.2, 0.2)]
    bend = [(1.0, y, z) for z in np.linspace(0.0, 0.5, 6) for y in (-0.2, 0.2)]
    toe = [(1.6, y, z) for z in np.linspace(0.0, 0.15, 4) for y in (-0.2, 0.2)]
    pts = np.array(foot + bend + toe)
    grid = S.surface_grid((1.3, 0.0), (1.2, 0.6), 0.0, (0.0, 0.0), pts, False)
    x, z = grid[..., 0], grid[..., 2]
    beyond = z[x > 1.62].max()                   # the toe fillet, past the foot's tip
    inside = z[x < 0.98].max()                   # the heel fillet, inside the bend
    under = z[(x > 1.1) & (x < 1.5)].min()       # under the foot: the film only
    assert beyond > 0.05 and inside > 0.05
    assert under < 0.02


def test_a_pin_through_its_hole_gets_a_fillet_on_both_faces_rising_to_it():
    # A 0.64 mm square pin standing through a 1.0 mm hole, out of both faces.
    lo, hi = -0.32, 0.32
    box = np.array([[x, y, z] for x in (lo, hi) for y in (lo, hi) for z in (-4.0, 6.0)])
    faces = [(0, 1, 3), (0, 3, 2), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 3, 7), (1, 7, 5)]
    tris = box[np.array(faces)]
    grids = S.through_hole_grids((0.0, 0.0), (1.7, 1.7), 0.0, 1.0, 0.0, True, 1.6, tris)
    assert {top for _, top in grids} == {True, False}
    for grid, top in grids:
        z = grid[..., 2]
        r = np.hypot(grid[..., 0], grid[..., 1])
        assert z[r < 0.5].max() > z[r > 0.8].max()       # highest at the pin
        assert z.max() <= (S.THT_OWN if top else S.THT_FAR) + S.FILM + 1e-6


def test_mask_stays_even_while_tin_and_ink_vary():
    h = w = 96
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[..., :3] = (6, 80, 44)
    params = np.zeros((h, w, 4), np.uint8)
    params[..., 0] = round(L.MASK_ROUGHNESS * 255)
    params[..., 2] = round(L.MASK_COAT * 255)
    mask = np.zeros((h, w), np.float32)
    mask[:, : w // 2] = 1
    tin = 1 - mask
    rgba[:, w // 2:, :3] = (210, 212, 214)
    fine = L.finish_detail(rgba, params, {"mask_bare": mask, "tin": tin}, 40.0)
    green = rgba[:, : w // 2, 1].astype(float)
    grey = rgba[:, w // 2:, 1].astype(float)
    assert green.std() / green.mean() < 0.02            # mask: a couple of per cent
    assert grey.std() > green.std()                     # tin: lumpier
    assert fine.dtype == np.uint8 and fine.shape == (h, w)
    assert fine[:, w // 2:].std() > fine[:, : w // 2].std()
    # The same board gives the same picture.
    again = np.zeros_like(rgba)
    again[..., :3] = (6, 80, 44)
    again[:, w // 2:, :3] = (210, 212, 214)
    p2 = np.zeros_like(params)
    p2[..., 0], p2[..., 2] = params[..., 0].min(), round(L.MASK_COAT * 255)
    assert np.array_equal(L.finish_detail(again, p2, {"mask_bare": mask, "tin": tin}, 40.0),
                          fine)


def test_the_weave_shows_only_where_a_texel_can_resolve_it():
    assert L.weave(32, 32, 4.0)[1] == 0.0                # 2 texels a yarn: none
    assert L.weave(32, 32, 32.0)[1] == 1.0               # 16 a yarn: full


def test_the_edge_tile_shows_plies_and_the_mask_rim():
    w, h, rgba, params, wrap = L.edge_texture(1.6, (6, 80, 44))
    assert wrap and w == int(L.EDGE_TILE_MM * 160)
    pic = np.frombuffer(rgba, np.uint8).reshape(h, w, 4).astype(float)
    mid = pic[h // 4: 3 * h // 4, :, :3]
    assert mid[..., 0].mean() > 150 and mid[..., 2].mean() < mid[..., 0].mean()   # laminate
    rows = mid.mean(axis=(1, 2))
    assert rows.max() - rows.min() > 8                   # pale glass, darker resin
    for r in (0, h - 1):
        g = pic[r, :, :3].mean(axis=0)
        assert g[1] > g[0] + 20                          # the mask's rim


def test_seams_under_thirty_degrees_shade_smooth_and_edges_stay_sharp():
    def face(n):
        p = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0.0]])
        return p, np.tile(n, (3, 1)).astype(float), np.array([[0, 1, 2]]), 0
    up = np.array([0, 0, 1.0])
    tilt = np.array([0, math.sin(math.radians(20)), math.cos(math.radians(20))])
    a, b = _smooth([face(up), face(tilt)])
    assert np.allclose(a[1], b[1])
    a, b = _smooth([face(up), face(np.array([1, 0, 0.0]))])
    assert np.allclose(a[1][0], up) and np.allclose(b[1][0], (1, 0, 0))


def test_a_see_through_solid_is_tinted_glass():
    m = material_for("", (0.9, 0.1, 0.1, 0.3))
    assert m["transmission"] == pytest.approx(0.7) and m["roughness"] < 0.1
    assert "transmission" not in material_for("", (0.9, 0.1, 0.1, 1.0))


def test_an_older_tracer_gets_only_what_it_reads():
    class Old:
        __version__ = "0.1.0"

    class New:
        __version__ = "0.2.0"

    textures = [(2, 2, b"", b"", False, b""), (2, 2, b"", b"", True)]
    materials = [{"texture": 0, "bump": 0.08, "fine_bump": 0.008},
                 {"texture": 1, "bump": 0.012}, {"base": (1, 1, 1)}]
    m, t = E._for_tracer(Old, materials, textures)
    assert t == [(2, 2, b"", b"")]
    assert m[0] == {"texture": 0, "bump": 0.08}
    assert m[1]["texture"] == -1 and m[1]["bump"] == 0.0
    assert E._for_tracer(New, materials, textures) == (materials, textures)
