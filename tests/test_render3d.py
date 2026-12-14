# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The board render: the scene built from what Altium reports, and the
picture made from it.

The outline walk once dropped the first point of every arc, so a straight
edge meeting an arc was joined by a diagonal: wedges where a mounting tab
met the board. The side picture decides, texel by texel, what a fab
would leave there.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from eda_agent import render3d
from eda_agent.render3d import board as B
from eda_agent.render3d import engine as E
from eda_agent.render3d.look import edge_texture

# A 1000 x 1000 mil square board with a semicircular tab on top: the tab's
# arc starts where its straight side ends.
OUTLINE = [
    {"kind": "line", "x": 0, "y": 0},
    {"kind": "line", "x": 1000, "y": 0},
    {"kind": "line", "x": 1000, "y": 1000},
    {"kind": "line", "x": 600, "y": 1000},
    {"kind": "arc", "x": 600, "y": 1000, "cx": 500, "cy": 1000, "radius": 100,
     "angle1": 0, "angle2": 180},
    {"kind": "line", "x": 400, "y": 1000},
    {"kind": "line", "x": 0, "y": 1000},
]


def _geom(**extra):
    g = {"outline": OUTLINE, "tracks": [], "arcs": [], "pads": [], "vias": [],
         "regions": [], "texts": [], "components": []}
    g.update(extra)
    return g


def test_an_arc_is_walked_from_its_own_start_point():
    pts = B.outline_points(OUTLINE)
    assert (600.0, 1000.0) in [(round(x, 6), round(y, 6)) for x, y in pts]
    i = [round(p[0], 6) for p in pts].index(600.0)
    # Straight on from the start: the next point is on the arc, not a
    # chord cut across from the corner before it.
    nxt = pts[i + 1]
    assert abs(math.dist(nxt, (500, 1000)) - 100) < 1e-6
    assert max(y for _, y in pts) == pytest.approx(1100, abs=0.5)


def test_an_arc_given_end_first_is_walked_from_the_vertex():
    outline = [dict(v) for v in OUTLINE]
    outline[4].update(angle1=180, angle2=0)       # same arc, other way round
    outline[4].update(x=600, y=1000)
    pts = B.outline_points(outline)
    assert all(y <= 1000.5 or abs(math.dist(p, (500, 1000)) - 100) < 1e-6
               for p in pts for y in [p[1]])


def test_the_thickness_is_the_stack_and_a_bad_stack_falls_back():
    stack = {"layers": [{"copper_thickness_mils": 1.4, "dielectric_height_mils": 60},
                        {"copper_thickness_mils": 1.4, "dielectric_height_mils": 0}]}
    assert B.board_thickness_mm(stack) == pytest.approx(62.8 * 0.0254)
    assert B.board_thickness_mm({}) == 1.6


def _picture(geom, side="top", look=None):
    pts = B.outline_points(geom["outline"])
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    frame = (min(xs) - 2, min(ys) - 2, max(xs) - min(xs) + 4, max(ys) - min(ys) + 4)
    return B.side_picture(geom, [], side, frame, 0.2, pts, look or B.Look())


def _at(pic, x, y, k=0.2, x0=-2, y0=-2, h_mils=1104):
    """The texel under board point (x, y) mils."""
    col = int((x - x0) * k)
    row = int((y0 + h_mils - y) * k)
    return pic.rgba[row, col], pic.params[row, col]


def test_a_pad_is_exposed_finish_and_silk_over_it_is_clipped():
    pad = {"x": 300, "y": 300, "x_size": 100, "y_size": 100, "shape": "Rectangular",
           "layer": "TopLayer", "hole_size": 0}
    silk = {"x1": 200, "y1": 300, "x2": 600, "y2": 300, "width": 10, "layer": "TopOverlay"}
    pic = _picture(_geom(pads=[pad], tracks=[silk]))
    rgba, params = _at(pic, 300, 300)
    assert tuple(rgba[:3]) == B.FINISHES["enig"][0]
    assert params[1] == 255 and params[2] == 0          # metal, no mask coat
    rgba, params = _at(pic, 500, 300)
    assert tuple(rgba[:3]) == B.SILKS["white"]
    rgba, params = _at(pic, 700, 700)
    assert tuple(rgba[:3]) == B.MASKS["green"] and params[2] == round(B.MASK_COAT * 255)


def test_a_hole_and_the_outside_are_cut_out():
    via = {"x": 500, "y": 500, "size": 40, "hole_size": 20}
    pic = _picture(_geom(vias=[via]), look=B.Look(tent_vias=False))
    assert _at(pic, 500, 500)[0][3] == 0
    assert _at(pic, 100, 1080)[0][3] == 0                # beside the tab


def test_a_tented_via_is_mask_sunk_into_the_drill():
    via = {"x": 500, "y": 500, "size": 40, "hole_size": 20}
    pic = _picture(_geom(vias=[via]))
    centre, ring, away = _at(pic, 500, 500), _at(pic, 517, 500), _at(pic, 700, 700)
    shaded = tuple(round(c * B.TENT_SHADE) for c in B.MASKS["green"])
    assert centre[0][3] == 255 and tuple(centre[0][:3]) == shaded    # a dark dot
    assert ring[1][3] > centre[1][3]                     # copper stands under the ring
    assert away[1][3] > centre[1][3]                     # the mask sinks into the hole


def test_pads_of_a_fitted_part_show_solder_and_get_joints():
    pad = {"x": 300, "y": 300, "x_size": 60, "y_size": 40, "shape": "Rectangular",
           "layer": "TopLayer", "hole_size": 0, "comp": "R1"}
    other = dict(pad, x=700, comp="TP1")
    geom = _geom(pads=[pad, other])
    geom["components"] = [{"des": "R1", "x": 350, "y": 300, "layer": "TopLayer"}]
    pts = B.outline_points(geom["outline"])
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    frame = (min(xs) - 2, min(ys) - 2, max(xs) - min(xs) + 4, max(ys) - min(ys) + 4)
    pic = B.side_picture(geom, [], "top", frame, 0.2, pts, B.Look(), frozenset({"R1"}))
    assert tuple(_at(pic, 300, 300)[0][:3]) == B.SOLDER[0]
    assert tuple(_at(pic, 700, 300)[0][:3]) == B.FINISHES["enig"][0]
    mesh = B.Mesh()
    assert B.solder_joints(mesh, geom, frozenset({"R1"}), lambda x, y: (x * 0.0254, y * 0.0254),
                           1.6, 5) == 1
    z = [p[2] for p in mesh.pos]
    # It climbs towards the part: highest on the inner side, flat at the outer edge.
    assert max(z) > 1.65 and min(z) >= 1.6
    inner = max(p[2] for p in mesh.pos if p[0] > 300 * 0.0254)
    outer = max(p[2] for p in mesh.pos if p[0] < 272 * 0.0254)
    assert inner > outer


def test_copper_under_mask_is_lighter_than_bare_mask():
    track = {"x1": 100, "y1": 800, "x2": 900, "y2": 800, "width": 40, "layer": "TopLayer"}
    pic = _picture(_geom(tracks=[track]))
    over_cu = _at(pic, 500, 800)[0][:3].astype(int)
    bare = _at(pic, 500, 600)[0][:3].astype(int)
    assert over_cu.sum() > bare.sum()


def test_bottom_text_runs_left_from_its_anchor():
    text = {"x": 800, "y": 500, "text": "ABC", "size": 60, "rotation": 0,
            "layer": "BottomOverlay", "hidden": False}
    pic = _picture(_geom(texts=[text]), side="bottom")
    silk = np.all(pic.rgba[..., :3] == B.SILKS["white"], axis=-1)
    rows, cols = np.nonzero(silk)
    xs = cols / 0.2 - 2
    ys = (-2 + 1104) - rows / 0.2
    assert xs.max() <= 801 and xs.min() < 760
    assert ys.min() >= 495 and ys.max() > 520            # above the anchor


def test_views_and_backgrounds():
    assert E.view_for("top", None, None, 1).ortho
    v = E.view_for("iso", 10, 20, 2)
    assert (v.azimuth, v.elevation, v.zoom, v.ortho) == (10, 20, 2, False)
    assert E.background_settings("transparent") == ({"background": 1}, None)
    for name in ("studio", "charcoal", "desk"):
        assert E.background_settings(name)[1].name == name
    assert E.background_settings("#ff0000")[0]["background"] == 2
    with pytest.raises(ValueError):
        E.background_settings("purple-ish")


def _scene():
    return B.build(_geom(vias=[{"x": 500, "y": 500, "size": 40, "hole_size": 20}]),
                   {}, [], B.Look(), px_per_mm=8, supersample=1)


def test_scene_archive_round_trip_without_tracer(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(E, "tracer", lambda: None)
    scene = _scene()
    path = tmp_path / "nested" / "board.npz"
    view = E.view_for("top", None, None, 1)
    args = (scene, view, 160, 120, "draft", "studio")
    original, _ = E.render(*args)
    picture, _ = E.render(*args, scene_out=str(path))
    assert picture.tobytes() == original.tobytes()
    with np.load(path, allow_pickle=False) as saved:
        for key, expected in scene.mesh.arrays().items():
            np.testing.assert_array_equal(saved[key], expected)
        meta = json.loads(saved["metadata"].item())
        assert meta["version"] == 1
        assert meta["size_mm"] == list(scene.size_mm)
        assert meta["thickness_mm"] == scene.thickness_mm
        assert meta["materials"] == json.loads(json.dumps(scene.materials))
        for i, tex in enumerate(scene.textures):
            assert meta["textures"][i]["width"] == tex[0]
            for channel, index in (("rgba", 2), ("params", 3), ("fine", 5)):
                if len(tex) > index:
                    assert saved[f"texture_{i}_{channel}"].tobytes() == tex[index]
    with pytest.raises(ValueError, match="npz"):
        E.render(*args, scene_out=str(tmp_path / "wrong.png"))


def test_render_tool_silk_text_is_optional(monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from eda_agent.tools import render as tools
    from eda_agent.bridge import stackup

    functions = {}
    mcp = Mock()
    mcp.tool.return_value = lambda fn: functions.setdefault(fn.__name__, fn)
    tools.register_render_tools(mcp)
    render = functions["pcb_render_3d"]
    geom = _geom(texts=[{"layer": "TopOverlay"}, {"layer": "BottomOverlay"}],
                 tracks=[{"layer": "TopOverlay"}], arcs=[{"layer": "BottomOverlay"}])
    bridge = Mock()
    bridge.send_command_async = AsyncMock(side_effect=[geom, {}, geom, {}])
    monkeypatch.setattr(tools, "get_bridge", lambda: bridge)
    monkeypatch.setattr(stackup, "layer_stackup", AsyncMock(return_value={}))
    monkeypatch.setattr(E, "tracer", lambda: None)
    build = Mock(return_value=_scene())
    monkeypatch.setattr(render3d, "build", build)
    args = dict(view="top", background="studio", width=160, height=120,
                output_path=str(tmp_path / "board.png"), show_components=False)
    path = str(tmp_path / "board.npz")
    invalid = asyncio.run(render(**args, scene_out=args["output_path"]))
    assert not invalid["ok"]
    bridge.send_command_async.assert_not_called()
    first = asyncio.run(render(**args))
    assert first["ok"] and "scene_out" not in first
    assert len(build.call_args.args[0]["texts"]) == 2
    second = asyncio.run(render(**args, silk_text=False, scene_out=path))
    assert second["ok"] and second["scene_out"] == path
    assert (tmp_path / "board.npz").is_file()
    assert build.call_args.args[0] == {**geom, "texts": []}
    assert len(geom["texts"]) == 2


def test_scene_includes_fitted_part_after_turnover_but_no_floor(tmp_path, monkeypatch):
    from types import SimpleNamespace

    scene = _scene()
    mesh = scene.mesh.arrays()
    scene.parts = render3d.parts.PartsMesh(
        positions=np.array([[1, 2, 1], [2, 2, 1], [1, 3, 1]], dtype=float),
        normals=np.tile([0., 0., 1.], (3, 1)), indices=np.array([[0, 1, 2]]),
        material_keys=["part"], groups=np.array([0]),
        materials={"part": {"base": (1., 0., 0.), "roughness": 0.5}})
    # A stub consumes the finished scene without requiring the native tracer.
    core = SimpleNamespace(render=lambda *a, **kw: (bytes(64 * 64 * 4), 64, 64))
    monkeypatch.setattr(E, "tracer", lambda: core)
    path = tmp_path / "bottom.npz"
    E.render(scene, E.view_for("iso_bottom", None, None, 1), 64, 64,
             "draft", "studio", scene_out=str(path))
    with np.load(path, allow_pickle=False) as archive:
        assert len(archive["indices"]) == len(mesh["indices"]) + 1
        assert archive["material_ids"][-1] == len(scene.materials)
        np.testing.assert_allclose(archive["positions"][-3:, 2], -1, atol=1e-6)
        np.testing.assert_allclose(archive["normals"][-1], [0, 0, -1])


def test_the_scene_has_two_faces_an_edge_and_a_barrel():
    scene = _scene()
    arrays = scene.mesh.arrays()
    assert len(scene.textures) == 3                  # top, bottom, edge
    mats = set(arrays["material_ids"].tolist())
    assert {0, 1, 2, 3} <= mats                          # top, bottom, edge, plated wall
    z = arrays["positions"][:, 2]
    assert z.min() == 0 and z.max() == pytest.approx(scene.thickness_mm)


def test_without_the_tracer_a_top_view_is_flat_and_an_angled_one_says_why(monkeypatch):
    monkeypatch.setattr(E, "tracer", lambda: None)
    scene = _scene()
    img, info = E.render(scene, E.view_for("top", None, None, 1), 320, 240, "draft", "studio")
    assert img.size == (320, 240) and info["renderer"] == "flat"
    with pytest.raises(RuntimeError, match=r"eda-agent\[render3d\]"):
        E.render(scene, E.view_for("iso", None, None, 1), 320, 240, "draft", "studio")


def test_with_the_tracer_the_board_is_in_the_picture():
    if E.tracer() is None:
        pytest.skip("eda-agent-render is not installed")
    scene = _scene()
    img, info = E.render(scene, E.view_for("iso", None, None, 1), 160, 100, "draft",
                         "transparent")
    alpha = np.asarray(img)[..., 3]
    assert info["renderer"].startswith("path tracer")
    assert 0.05 < (alpha > 0).mean() < 0.95             # the board, and space around it


def _in_frame(cam, pts, width, height):
    """Where the points land in the picture: -1..1 across and up."""
    pos, target = np.array(cam["position"]), np.array(cam["target"])
    forward = (target - pos) / np.linalg.norm(target - pos)
    right = np.cross(forward, np.array(cam["up"]))
    right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    rel = pts - pos
    x, y, depth = rel @ right, rel @ up, rel @ forward
    aspect = width / height
    if "ortho_height" in cam:
        half = cam["ortho_height"] / 2
        return x / (half * aspect), y / half
    tan_v = math.tan(math.radians(cam["fov_deg"] / 2))
    assert depth.min() > 0
    return x / (depth * tan_v * aspect), y / (depth * tan_v)


@pytest.mark.parametrize("view", ["top", "bottom", "iso", "iso_back", "front", "left"])
@pytest.mark.parametrize("size", [(1600, 1000), (800, 1200), (1000, 1000)])
@pytest.mark.parametrize("box", [(100, 60, 1.6), (20, 180, 1.6), (40, 40, 25)])
def test_what_is_drawn_sits_in_the_middle_with_the_same_margin_each_side(view, size, box):
    """A long board, a tall part, an upright frame: at zoom 1 nothing is
    cut off and the free band is the same left and right, top and bottom."""
    w, h, top = box
    rng = np.random.default_rng(3)
    pts = rng.uniform((-w / 2, -h / 2, 0), (w / 2, h / 2, 1.6), (400, 3))
    pts = np.vstack([pts, [(x, y, z) for x in (-w / 2, w / 2) for y in (-h / 2, h / 2)
                           for z in (0, 1.6)], [(w / 4, -h / 4, top)]])
    scene = _scene()
    cam = E.camera(scene, E.view_for(view, None, None, 1), *size, points=pts)
    x, y = _in_frame(cam, pts, *size)
    fill = 1 - 2 * E.MARGIN
    assert x.max() == pytest.approx(-x.min(), abs=2e-3)
    assert y.max() == pytest.approx(-y.min(), abs=2e-3)
    assert max(x.max(), y.max()) == pytest.approx(fill, abs=2e-3)
    assert x.max() <= fill + 2e-3 and y.max() <= fill + 2e-3

    closer = E.camera(scene, E.view_for(view, None, None, 2), *size, points=pts)
    assert closer["target"] == pytest.approx(cam["target"])
    if "ortho_height" in cam:
        assert closer["ortho_height"] == pytest.approx(cam["ortho_height"] / 2)
    else:
        away = lambda c: np.linalg.norm(np.array(c["position"]) - np.array(c["target"]))
        assert away(closer) == pytest.approx(away(cam) / 2)


def test_the_bare_board_is_framed_when_no_points_are_given():
    scene = _scene()
    w, h = scene.size_mm
    corners = np.array([(x, y, z) for x in (-w / 2, w / 2) for y in (-h / 2, h / 2)
                        for z in (0, scene.thickness_mm)])
    x, y = _in_frame(E.camera(scene, E.view_for("iso", None, None, 1), 1600, 1000),
                     corners, 1600, 1000)
    assert max(x.max(), y.max()) == pytest.approx(1 - 2 * E.MARGIN, abs=2e-3)


def test_the_traced_picture_keeps_the_board_whole_and_centred():
    if E.tracer() is None:
        pytest.skip("eda-agent-render is not installed")
    for name in ("iso", "front"):
        img, _ = E.render(_scene(), E.view_for(name, None, None, 1, 0), 320, 200, "draft",
                          "transparent")
        alpha = np.asarray(img)[..., 3] > 40
        cols, rows = np.where(alpha.any(axis=0))[0], np.where(alpha.any(axis=1))[0]
        left, right = cols[0], 319 - cols[-1]
        above, below = rows[0], 199 - rows[-1]
        assert min(left, right, above, below) >= 8, name          # nothing at the edge
        assert abs(left - right) <= 6 and abs(above - below) <= 6, name


def test_the_tool_refuses_bad_choices_before_reading_the_board(monkeypatch):
    import asyncio

    from eda_agent.tools import render as tool

    monkeypatch.setattr(tool, "get_bridge", lambda: (_ for _ in ()).throw(AssertionError))
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    tool.register_render_tools(_Mcp())
    fn = captured["pcb_render_3d"]
    for kw, words in (({"mask_color": "pink"}, "mask"), ({"quality": "ultra"}, "quality"),
                      ({"view": "above"}, "view"), ({"width": 5}, "pixels"),
                      ({"background": "nope"}, "background")):
        out = asyncio.run(fn(**kw))
        assert out["ok"] is False and words in out["reason"], kw


def test_a_track_through_a_pour_keeps_its_copper():
    track = {"x1": 100, "y1": 500, "x2": 900, "y2": 500, "width": 10, "layer": "TopLayer"}
    pour = {"layer": "TopLayer", "copper": [{
        "outlines": [[(0, 0), (1000, 0), (1000, 1000), (0, 1000)]],
        "holes": [[(50, 485), (950, 485), (950, 515), (50, 515)]]}]}
    geom = _geom(tracks=[track])
    pts = B.outline_points(geom["outline"])
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    frame = (min(xs) - 2, min(ys) - 2, max(xs) - min(xs) + 4, max(ys) - min(ys) + 4)
    pic = B.side_picture(geom, [pour], "top", frame, 0.2, pts, B.Look())
    lift = tuple(_at(pic, 500, 600)[0][:3])                 # mask over the pour
    assert tuple(_at(pic, 500, 500)[0][:3]) == lift          # the track: copper too
    assert tuple(_at(pic, 500, 512)[0][:3]) == B.MASKS["green"]   # its clearance


def test_the_edge_shows_the_stack_layer_by_layer():
    stack = {"layers": [
        {"copper_thickness_mils": 1.4, "dielectric_type": "PrePreg", "dielectric_height_mils": 8},
        {"copper_thickness_mils": 0.6, "dielectric_type": "Core", "dielectric_height_mils": 42},
        {"copper_thickness_mils": 0.6, "dielectric_type": "PrePreg", "dielectric_height_mils": 8},
        {"copper_thickness_mils": 1.4, "dielectric_type": "none", "dielectric_height_mils": 0}]}
    bands = B._stack_bands(stack, 1.6)
    assert [k for k, _, _ in bands] == ["copper", "prepreg", "copper", "core",
                                        "copper", "prepreg", "copper"]
    assert bands[0][1] == pytest.approx(0) and bands[-1][2] == pytest.approx(1.6)
    copper = tuple((z0, z1) for kind, z0, z1 in bands if kind == "copper")
    w, h, rgba, params, wrap = edge_texture(1.6, B.MASKS["green"], copper)
    assert wrap                                          # a tile repeated along the edge
    pic = np.frombuffer(rgba, np.uint8).reshape(h, w, 4).astype(int)
    rows = pic[..., :3].mean(axis=(1, 2))
    # Rows run bottom up: the mask's lip at both faces is green, not laminate.
    for r in (0, h - 1):
        g = pic[r, :, :3].mean(axis=0)
        assert g[1] > g[0] + 20
    # A plane's seam of resin is darker than the core's glass around it.
    rows = pic[..., :3].mean(axis=(1, 2))
    plane = bands[4]
    seam = int((plane[1] + plane[2]) / 2 / 1.6 * h)
    core = int((bands[3][1] + bands[3][2]) / 2 / 1.6 * h)
    assert rows[seam] < rows[core]


def test_the_tool_asks_for_a_backdrop_before_reading_the_board(monkeypatch):
    import asyncio

    from eda_agent.render3d.backdrops import BACKDROPS
    from eda_agent.tools import render as tool

    monkeypatch.setattr(tool, "get_bridge", lambda: (_ for _ in ()).throw(AssertionError))
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    tool.register_render_tools(_Mcp())
    out = asyncio.run(captured["pcb_render_3d"]())
    assert out["ok"] is False and out["needs_choice"] == "background"
    # Every backdrop the renderer has is offered, and nothing it lacks.
    named = {k for k in out["choices"] if k[0] not in "#<"} - {"transparent"}
    assert named == set(BACKDROPS)


def test_a_plated_hole_has_a_copper_barrel_and_an_unplated_one_bare_laminate():
    pth = {"x": 300, "y": 500, "x_size": 70, "y_size": 70, "shape": "Round",
           "hole_size": 40, "layer": "MultiLayer", "plated": True}
    npth = dict(pth, x=700, x_size=40, y_size=40, plated=False)
    scene = B.build(_geom(pads=[pth, npth]), {}, [], B.Look(), px_per_mm=8, supersample=1)
    arrays = scene.mesh.arrays()
    walls = {}
    for tri, m in zip(arrays["indices"], arrays["material_ids"]):
        x = arrays["positions"][tri, 0].mean()
        if m in (3, 4):
            walls.setdefault(int(m), []).append(x)
    # Board x 300 mils sits left of the centre, 700 right of it.
    assert walls[3] and max(walls[3]) < 0                 # plated: copper wall
    assert walls[4] and min(walls[4]) > 0                 # unplated: laminate wall
    pic = _picture(_geom(pads=[pth, npth]), look=B.Look(mask_expansion_mils=20))
    assert tuple(_at(pic, 300 + 30, 500)[0][:3]) == B.FINISHES["enig"][0]   # plated ring
    assert tuple(_at(pic, 700 + 30, 500)[0][:3]) == B.LAMINATE               # no copper


def test_a_joint_follows_an_oblong_pad_round_a_slot():
    pad = {"x": 500, "y": 500, "x_size": 120, "y_size": 50, "shape": "Round",
           "hole_size": 25, "hole_width": 90, "hole_type": "Slot", "hole_rotation": 0,
           "rotation": 0, "layer": "MultiLayer", "plated": True, "comp": "J1"}
    geom = _geom(pads=[pad], components=[{"des": "J1", "x": 500, "y": 500,
                                          "layer": "TopLayer"}])
    mesh = B.Mesh()
    k = 0.0254
    assert B.solder_joints(mesh, geom, frozenset({"J1"}), lambda x, y: (x * k, y * k),
                           1.6, 5) == 1
    xs = [p[0] / k for p in mesh.pos]
    ys = [p[1] / k for p in mesh.pos]
    assert max(xs) - min(xs) > 110 and max(ys) - min(ys) < 55      # oblong, as the pad
    # Unplated, the same hole takes no solder.
    assert B.solder_joints(B.Mesh(), _geom(pads=[dict(pad, plated=False)],
                                           components=geom["components"]),
                           frozenset({"J1"}), lambda x, y: (x * k, y * k), 1.6, 5) == 0


def test_the_other_side_is_the_board_turned_over_not_mirrored():
    arrays = {"positions": np.array([[1, 2, 0], [1, 2, 1.6]], "<f4"),
              "normals": np.array([[0, 0, -1], [0, 1, 0]], "<f4")}
    out = E._turned_over(arrays, 1.6)
    # The bottom face comes up; x keeps its sense, so text reads as it should.
    assert np.allclose(out["positions"], [[1, -2, 1.6], [1, -2, 0]])
    assert out["normals"].tolist() == [[0, 0, 1], [0, -1, 0]]


def test_the_review_names_parts_without_a_model_and_placeholder_models():
    from eda_agent.render3d import parts as P

    z = np.zeros((0, 3))
    mesh = P.PartsMesh(z, z, np.zeros((0, 3), np.int64), [], np.zeros(0, np.int64), {},
                       ["U1", "R1"], [(14, 4000, 4), (1, 12, 1)])
    out = P.model_findings(mesh, ["U1", "R1", "J1"])
    assert out == {"parts_without_a_model": ["J1"], "placeholder_models": ["R1"]}
    assert P.model_findings(None, ["U1"])["parts_without_a_model"] == ["U1"]


@pytest.mark.parametrize("px_per_mm", [8.0, 20.0, 60.0])
def test_mask_over_a_track_rises_in_a_soft_shoulder_not_a_cliff(px_per_mm):
    # A cliff in the height map shades one side of every track as a dark
    # line: the mask levels the copper, keeping a low, rounded step.
    track = {"x1": 200, "y1": 500, "x2": 800, "y2": 500, "width": 20, "layer": "TopLayer"}
    geom = _geom(tracks=[track])
    pts = B.outline_points(geom["outline"])
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    frame = (min(xs) - 2, min(ys) - 2, max(xs) - min(xs) + 4, max(ys) - min(ys) + 4)
    k = 2
    px_per_mil = px_per_mm * 0.0254
    pic = B.side_picture(geom, [], "top", frame, px_per_mil * k, pts, B.Look())
    params = B._downsample_params(pic.params, k, px_per_mm)
    col = params[:, params.shape[1] // 2, 3].astype(float) * B.RELIEF_MM / 255.0
    slope = np.abs(np.diff(col)).max() * px_per_mm
    assert col.max() - col.min() > 0.005                 # the track still shows
    assert math.degrees(math.atan(slope)) < 15


@pytest.mark.parametrize("role, rgb, finish", [
    ("Body", (0.0, 0.2, 1.0), "body"),
    ("white", (0.9, 0.9, 0.7), "white"),
    ("", (0.04, 0.03, 0.02), "body"),
])
def test_step_colour_and_finish_are_independent(role, rgb, finish):
    from eda_agent.render3d.parts import MATERIALS, material_for, _srgb_to_linear

    original = MATERIALS[finish].copy()
    actual = material_for(role, rgb)
    assert actual == {**original, "base": tuple(map(_srgb_to_linear, rgb))}
    assert MATERIALS[finish] == original


@pytest.mark.parametrize("role, rgb, finish", [
    ("metal", (0.8, 0.4, 0.2), "metal"),
    ("gold", (0.5, 0.5, 0.5), "gold"),
    ("", (0.6, 0.6, 0.6), "metal"),
    ("", (0.8, 0.6, 0.1), "gold"),
])
def test_plating_keeps_the_colour_of_its_metal(role, rgb, finish):
    from eda_agent.render3d.parts import MATERIALS, material_for

    assert material_for(role, rgb) == MATERIALS[finish]


def test_step_optical_materials_and_missing_colours_keep_defaults():
    from eda_agent.render3d.parts import MATERIALS, material_for

    assert material_for("lens", (1, 0, 0)) == MATERIALS["lens"]
    assert material_for("body", None) == MATERIALS["body"]
    assert material_for("body", (1, 0, 0, 0.5)) == MATERIALS["body"]
    assert material_for("", (1, 0, 0, 0.5))["transmission"] == 0.5


def test_step_origin_translates_xy_once_without_changing_z_or_source():
    from eda_agent.tools.render import _absolute_step_positions

    vertices = np.array([[0, 0, 1.2], [2, -1, -0.3]], dtype=np.float32)
    source = vertices.copy()
    info = {"origin_x": "1000", "origin_y": -500}
    for _ in range(2):
        result = _absolute_step_positions(vertices, info)
        assert result.dtype == vertices.dtype
        np.testing.assert_allclose(result[:, :2], [[25.4, -12.7], [27.4, -13.7]])
        np.testing.assert_array_equal(result[:, 2], source[:, 2])
        np.testing.assert_array_equal(vertices, source)


def test_step_origin_defaults_and_invalid_coordinates():
    from eda_agent.tools.render import _absolute_step_positions

    vertices = np.zeros((1, 3))
    assert _absolute_step_positions(vertices, {}) is vertices
    assert _absolute_step_positions(vertices, {"origin_x": 0, "origin_y": 0}) is vertices
    np.testing.assert_allclose(
        _absolute_step_positions(vertices, {"origin_y": 100}), [[0, 2.54, 0]])
    with pytest.raises(ValueError):
        _absolute_step_positions(vertices, {"origin_x": "nan"})
