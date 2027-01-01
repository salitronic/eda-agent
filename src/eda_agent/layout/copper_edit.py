# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Small copper edits, planned on a LayoutBoard and checked before writing.

Three edits share one check (``Obstacles``): the new copper against every
piece of copper of another net on its layer, at the gap the board's own
clearance rules ask for that pair, against keep-outs, and against the board
outline. An edit with a clash is not written; the clash is reported with
where it is, so nothing has to be undone afterwards.

* ``fanout``: a short track from a surface pad to a via beside it, the via
  out of the pad and pointing away from the part, as a person drops a via
  by each ground or supply pad before routing.
* ``route_path``: one net through the caller's waypoints, every leg at 0,
  45 or 90 degrees, a via wherever the next waypoint names another layer.
* ``drag``: a via or a track segment moved, and the tracks of its net that
  end on it stretched to follow, so nothing it was joined to comes loose.

All lengths are mils, positions absolute (as pcb_get_vias gives them).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import geom
from .drc import Item, conductive_items
from .model import LayoutBoard, Pad
from .rules import RuleSet

EPS = 1e-6
#: Two ends closer than this are the same point (Altium keeps 1e-4 mil).
JOIN_TOL = 0.01
_CELL = 100.0


def _r(v: float) -> float:
    return round(float(v), 4)


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

class Obstacles:
    """The board's copper, keep-outs and outline, asked about new copper.

    ``clearance`` is a floor under the board's rules: the gap asked for is
    the larger of the two. Copper added with ``add`` is an obstacle to what
    comes after it, so a plan of many pieces cannot clash with itself.

    A pour of another net is not an obstacle: Altium takes its copper back
    from new tracks and vias at the next repour. ``crossed`` holds the
    (net, layer) of each pour the new copper lies on or too near to, since
    until that repour the two are joined, and a pour that is a reference or
    a supply is cut by what crosses it.

    An internal plane is not an obstacle to a via: Altium makes the antipad
    from its plane clearance rule. But where the via's own net has a part of
    that split layer, another net's part is one: a via there misses its plane.
    A track there clashes, since a line drawn on a plane layer splits it.
    """

    def __init__(self, board: LayoutBoard, rules: Optional[RuleSet] = None,
                 clearance: float = 0.0) -> None:
        self.board = board
        self.rules = rules or RuleSet.from_board(board)
        self.floor = max(0.0, float(clearance or 0.0))
        self.reach = max(self.rules.max_clearance(), self.floor)
        self.crossed: set[tuple[str, str]] = set()
        self._grid: dict[tuple[str, int, int], list[Item]] = {}
        for it in conductive_items(board):
            self._put(it)
        self._plane_nets = {(g.layer, g.net) for g in board.regions if g.kind == "plane"}
        self.keepouts: list[tuple[str, geom.Shape]] = []
        copper = set(board.copper_layers())
        for t in board.tracks:
            if t.keepout:
                self.keepouts.append((t.layer, t.shape()))
        for a in board.arcs:
            if a.keepout:
                self.keepouts.extend((a.layer, s) for s in a.shapes())
        for g in board.regions:
            if g.kind == "keepout" or g.keepout:
                self.keepouts.append((g.layer, g.shape()))
        self.keepouts = [(lay if lay in copper else "*", s) for lay, s in self.keepouts]
        self.outline = board.outline_shape() if len(board.outline) >= 3 else None

    def _keys(self, layer: str, bbox, pad: float):
        x0, y0, x1, y1 = bbox
        for i in range(int(math.floor((x0 - pad) / _CELL)), int(math.floor((x1 + pad) / _CELL)) + 1):
            for j in range(int(math.floor((y0 - pad) / _CELL)), int(math.floor((y1 + pad) / _CELL)) + 1):
                yield (layer, i, j)

    def _put(self, it: Item) -> None:
        for k in self._keys(it.layer, it.shape.bbox, 0.0):
            self._grid.setdefault(k, []).append(it)

    def near(self, layer: str, shape: geom.Shape, pad: float = 0.0) -> list[Item]:
        seen: dict[int, Item] = {}
        for k in self._keys(layer, shape.bbox, pad + self.reach):
            for it in self._grid.get(k, ()):
                seen[id(it)] = it
        return list(seen.values())

    def add(self, item: Item) -> None:
        self._put(item)

    def required(self, new: Item, old: Item) -> float:
        return max(self.rules.clearance(new, old, self.board), self.floor)

    def clashes(self, new: Item, ignore: Iterable[tuple[str, int]] = ()) -> list[dict[str, Any]]:
        """Every reason ``new`` cannot go where it is, empty when it can."""
        skip = set(ignore)
        out: list[dict[str, Any]] = []
        for old in self.near(new.layer, new.shape):
            if (old.kind, old.idx) in skip or old is new:
                continue
            if old.net and old.net == new.net:
                continue
            if (old.kind == "plane" and new.kind == "via"
                    and (new.layer, new.net) not in self._plane_nets):
                continue
            need = self.required(new, old)
            gap = geom.clearance(new.shape, old.shape)
            if gap < need - EPS:
                if (old.kind == "region" and old.idx >= 0
                        and self.board.regions[old.idx].kind == "pour"):
                    self.crossed.add((old.net, new.layer))
                    continue
                out.append({"with": _describe(self.board, old), "layer": new.layer,
                            "gap": _r(gap), "required": _r(need)})
        for layer, s in self.keepouts:
            if layer in ("*", new.layer) and geom.clearance(new.shape, s) < -EPS:
                out.append({"with": "keep-out", "layer": new.layer, "gap": _r(geom.clearance(new.shape, s)),
                            "required": 0.0})
        if self.outline is not None:
            g = geom.shape_to_outline_clearance(new.shape, self.outline)
            if g < -EPS:
                out.append({"with": "board edge", "layer": new.layer, "gap": _r(g), "required": 0.0})
        return out

    # -- what the board's rules give a net ------------------------------------

    def width_for(self, net: str, layer: str) -> float:
        w = self.rules.width(self.rules.facts(Item("track", -1, net, layer, geom.circle(0, 0, 0)), self.board))
        return float(w.get("preferred") or w.get("min") or 10.0)

    def via_for(self, net: str) -> tuple[float, float]:
        rr = self.rules.unary("via", self.rules.facts(
            Item("via", -1, net, self.board.copper_layers()[0] if self.board.layers else "TopLayer",
                 geom.circle(0, 0, 0)), self.board))
        v = rr.values if rr else {}
        size = v.get("preferedwidth") or v.get("preferredwidth") or 20.0
        hole = v.get("preferredholewidth") or v.get("preferedholewidth") or min(10.0, size - 8.0)
        return float(size), float(hole)


def _describe(board: LayoutBoard, it: Item) -> str:
    if it.kind == "pad":
        p = board.pads[it.idx]
        name = f"{p.comp}-{p.name}" if p.comp else f"pad {p.name}"
        return f"{name} ({p.net or 'no net'})"
    return f"{it.kind} {it.net or 'no net'}" if it.idx >= 0 else f"new {it.kind} {it.net}"


def crossed_pours(obs: Obstacles) -> list[dict[str, str]]:
    return [{"net": net, "layer": layer} for net, layer in sorted(obs.crossed)]


def pad_point(board: LayoutBoard, name: str) -> tuple[Optional[tuple[float, float]], str]:
    """The centre of the pad ``R1.2`` (or ``R1-2``), or why there is none."""
    want = str(name or "").strip().lower()
    found = [p for p in board.pads
             if want in (f"{p.comp}.{p.name}".lower(), f"{p.comp}-{p.name}".lower())]
    if not found:
        return None, f"the board has no pad {name!r}; a pad is named as R1.2"
    if len({(p.x, p.y) for p in found}) > 1:
        return None, (f"{len(found)} pads are named {name}: give the x and y of one of them: "
                      + "; ".join(f"{_r(p.x)}, {_r(p.y)}" for p in found[:8]))
    return (found[0].x, found[0].y), ""


def track_items(layer: str, x1, y1, x2, y2, width, net) -> list[Item]:
    return [Item("track", -1, net, layer, geom.capsule(x1, y1, x2, y2, width))]


def via_items(board: LayoutBoard, x, y, size, low, high, net) -> list[Item]:
    copper = set(board.copper_layers())
    return [Item("via", -1, net, lay, geom.circle(x, y, size))
            for lay in board.layers_between(low, high) if lay in copper]


def _span(board: LayoutBoard, low: str, high: str) -> tuple[str, str]:
    order = board.copper_layers()
    low = board.layer_id(low) if low else (order[0] if order else "TopLayer")
    high = board.layer_id(high) if high else (order[-1] if order else "BottomLayer")
    return low, high


# ---------------------------------------------------------------------------
# Fan-out
# ---------------------------------------------------------------------------

def _extent(shape: geom.Shape, c, d) -> float:
    return max((px - c[0]) * d[0] + (py - c[1]) * d[1] for px, py in shape.pts) + shape.r


def _turn(u, deg: float) -> tuple[float, float]:
    a = math.radians(deg)
    return (u[0] * math.cos(a) - u[1] * math.sin(a), u[0] * math.sin(a) + u[1] * math.cos(a))


def _snap8(dx: float, dy: float) -> tuple[float, float]:
    a = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
    return (round(math.cos(a), 12), round(math.sin(a), 12))


def _away(board: LayoutBoard, pad: Pad) -> tuple[float, float]:
    """Out of the part: from a two-pad part's other pad, else from the
    part's centre along the pad's long side, else from the centre."""
    mates = [p for p in board.pads if p.comp and p.comp == pad.comp]
    if len(mates) == 2:
        other = mates[0] if mates[1] is pad else mates[1]
        dx, dy = pad.x - other.x, pad.y - other.y
        if math.hypot(dx, dy) > EPS:
            return _snap8(dx, dy)
    comp = board.component(pad.comp) if pad.comp else None
    cx, cy = (comp.x, comp.y) if comp else (pad.x, pad.y)
    dx, dy = pad.x - cx, pad.y - cy
    c = pad.copper[0]
    if abs(c.w - c.h) > 0.01 * max(c.w, c.h, EPS):
        a = math.radians(pad.rotation + (0.0 if c.w > c.h else 90.0))
        u = (round(math.cos(a), 12), round(math.sin(a), 12))
        return u if u[0] * dx + u[1] * dy >= -EPS else (-u[0], -u[1])
    return _snap8(dx, dy) if math.hypot(dx, dy) > EPS else (1.0, 0.0)


def pad_label(p: Pad) -> str:
    return f"{p.comp}-{p.name}" if p.comp else str(p.name)


def select_pads(board: LayoutBoard, designators=(), nets=(), pads=()) -> tuple[list[int], list[str]]:
    """Indices of the pads the three filters name together, and the names
    that match nothing. Designators and nets narrow each other; ``pads``
    ("U1-3") adds pads by name."""
    want_d = {d.strip().upper() for d in designators or () if d.strip()}
    want_n = {n.strip().upper() for n in nets or () if n.strip()}
    want_p = {p.strip().upper() for p in pads or () if p.strip()}
    out, seen_d, seen_n, seen_p = [], set(), set(), set()
    for i, p in enumerate(board.pads):
        d, n, label = p.comp.upper(), p.net.upper(), pad_label(p).upper()
        if label in want_p:
            seen_p.add(label)
            out.append(i)
            continue
        if not (want_d or want_n):
            continue
        if want_d and d not in want_d:
            continue
        if want_n and n not in want_n:
            continue
        seen_d.add(d)
        seen_n.add(n)
        out.append(i)
    missing = sorted((want_d - seen_d) | (want_n - seen_n) | (want_p - seen_p))
    return out, missing


def _joined(board: LayoutBoard, obs: Obstacles, i: int, layer: str) -> bool:
    """Whether copper of the pad's own net already lands on it."""
    p = board.pads[i]
    s = p.shape_on(layer)
    if s is None:
        return False
    for it in obs.near(layer, s):
        if it.kind in ("track", "arc", "via") and it.net == p.net and geom.clearance(s, it.shape) <= EPS:
            return True
    return False


def fanout(board: LayoutBoard, pad_indices: list[int], *, width: float = 0.0,
           via_size: float = 0.0, via_hole: float = 0.0, low_layer: str = "",
           high_layer: str = "", max_distance: float = 60.0, step: float = 1.0,
           clearance: float = 0.0, rules: Optional[RuleSet] = None) -> dict[str, Any]:
    """A via and a track to it for each pad, or the reason there is none.

    Each via goes out of the part first, then at 45 and 90 degrees either
    side of that, as close to the pad as the board's clearances allow and
    never touching any pad, its own included. ``max_distance`` caps how far
    the via's centre may sit past the pad's edge.
    """
    obs = Obstacles(board, rules, clearance)
    low, high = _span(board, low_layer, high_layer)
    span = set(board.layers_between(low, high))
    web = max(obs.rules.default_clearance(), obs.floor, 4.0)
    vias, tracks, skipped = [], [], []
    for i in pad_indices:
        p = board.pads[i]
        name = pad_label(p)
        if not p.is_smd:
            skipped.append({"pad": name, "why": "a through-hole pad already reaches every layer"})
            continue
        if not p.net:
            skipped.append({"pad": name, "why": "the pad has no net"})
            continue
        if not p.copper:
            skipped.append({"pad": name, "why": "the pad has no copper"})
            continue
        layer = p.copper[0].layer
        if layer not in span:
            skipped.append({"pad": name, "why": f"the vias span {low} to {high}, not the pad's {layer}"})
            continue
        if _joined(board, obs, i, layer):
            skipped.append({"pad": name, "why": "copper of its net already lands on it"})
            continue
        size, hole = via_size, via_hole
        if not size or not hole:
            ds, dh = obs.via_for(p.net)
            size, hole = size or ds, hole or dh
        w = width or min(obs.width_for(p.net, layer), min(p.copper[0].w, p.copper[0].h))
        shape = p.shape_on(layer)
        c = (p.x, p.y)
        out = _away(board, p)
        dirs = [out, _turn(out, 45), _turn(out, -45), _turn(out, 90), _turn(out, -90)]
        placed = None
        last = []
        for k, d in enumerate(dirs):
            edge = _extent(shape, c, d)
            dist = edge + web + size / 2
            stop = edge + max_distance
            while dist <= stop + EPS and placed is None:
                x, y = c[0] + dist * d[0], c[1] + dist * d[1]
                vitems = via_items(board, x, y, size, low, high, p.net)
                clash = [h for v in vitems for h in obs.clashes(v)]
                if not clash:
                    for v in vitems:
                        for q in obs.near(v.layer, v.shape):
                            if q.kind == "pad" and geom.clearance(v.shape, q.shape) < web - EPS:
                                clash.append({"with": _describe(board, q), "layer": v.layer,
                                              "gap": _r(geom.clearance(v.shape, q.shape)),
                                              "required": _r(web)})
                                break
                if not clash:
                    titems = track_items(layer, p.x, p.y, x, y, w, p.net)
                    clash = [h for t in titems for h in obs.clashes(t)]
                if not clash:
                    placed = (x, y, vitems, titems)
                else:
                    last = clash
                dist += max(step, 0.1)
            if placed:
                break
        if placed is None:
            skipped.append({"pad": name, "why": "no room within max_distance",
                            "blocked_by": last[:3]})
            continue
        x, y, vitems, titems = placed
        for it in vitems + titems:
            obs.add(it)
        vias.append({"pad": name, "x": _r(x), "y": _r(y), "size": _r(size), "hole_size": _r(hole),
                     "low_layer": low, "high_layer": high, "net": p.net})
        tracks.append({"pad": name, "x1": _r(p.x), "y1": _r(p.y), "x2": _r(x), "y2": _r(y),
                       "width": _r(w), "layer": layer, "net_name": p.net})
    return {"vias": vias, "tracks": tracks, "skipped": skipped,
            "crosses_pours": crossed_pours(obs)}


# ---------------------------------------------------------------------------
# A route through waypoints
# ---------------------------------------------------------------------------

def legs(a: tuple[float, float], b: tuple[float, float],
         diagonal_first: bool = False) -> list[tuple[float, float]]:
    """The corner points from ``a`` to ``b`` with every leg at 0, 45 or 90
    degrees: a straight leg and a 45 degree one, in that order unless
    ``diagonal_first``. Returns the points after ``a``."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    adx, ady = abs(dx), abs(dy)
    if adx < EPS or ady < EPS or abs(adx - ady) < EPS:
        return [b]
    sx, sy = math.copysign(1, dx), math.copysign(1, dy)
    if adx > ady:
        straight = (adx - ady) * sx, 0.0
    else:
        straight = 0.0, (ady - adx) * sy
    if diagonal_first:
        m = min(adx, ady)
        corner = (a[0] + m * sx, a[1] + m * sy)
    else:
        corner = (a[0] + straight[0], a[1] + straight[1])
    return [corner, b]


def route_path(board: LayoutBoard, net: str, start: dict, waypoints: list[dict], *,
               layer: str = "", width: float = 0.0, via_size: float = 0.0,
               via_hole: float = 0.0, diagonal_first: bool = False,
               clearance: float = 0.0, rules: Optional[RuleSet] = None) -> dict[str, Any]:
    """The tracks and vias of the path, and every clash they would make."""
    obs = Obstacles(board, rules, clearance)
    known = set(board.nets()) | {r.net for r in board.regions if r.net}
    if net not in known:
        return {"error": f"the board has no net {net!r}"}
    order = board.copper_layers()
    cur = board.layer_id(start.get("layer") or layer or (order[0] if order else "TopLayer"))
    if cur not in order:
        return {"error": f"the board has no copper layer {start.get('layer') or layer!r}"}
    size, hole = via_size, via_hole
    if not size or not hole:
        ds, dh = obs.via_for(net)
        size, hole = size or ds, hole or dh
    pos = (float(start["x"]), float(start["y"]))
    tracks, vias, clashes = [], [], []
    for n, wp in enumerate(waypoints):
        target = (float(wp["x"]), float(wp["y"]))
        w = width or obs.width_for(net, cur)
        for pt in legs(pos, target, diagonal_first):
            if math.hypot(pt[0] - pos[0], pt[1] - pos[1]) > EPS:
                it = track_items(cur, pos[0], pos[1], pt[0], pt[1], w, net)[0]
                for h in obs.clashes(it):
                    clashes.append({**h, "piece": f"track {len(tracks)}"})
                obs.add(it)
                tracks.append({"x1": _r(pos[0]), "y1": _r(pos[1]), "x2": _r(pt[0]), "y2": _r(pt[1]),
                               "width": _r(w), "layer": cur, "net_name": net})
            pos = pt
        nxt = wp.get("layer")
        if nxt:
            nl = board.layer_id(nxt)
            if nl not in order:
                return {"error": f"waypoint {n}: the board has no copper layer {nxt!r}"}
            if nl != cur:
                lo, hi = sorted((order.index(cur), order.index(nl)))
                vlow, vhigh = (order[0], order[-1]) if wp.get("through", True) else (order[lo], order[hi])
                for it in via_items(board, pos[0], pos[1], size, vlow, vhigh, net):
                    for h in obs.clashes(it):
                        clashes.append({**h, "piece": f"via {len(vias)}"})
                    obs.add(it)
                vias.append({"x": _r(pos[0]), "y": _r(pos[1]), "size": _r(size), "hole_size": _r(hole),
                             "low_layer": vlow, "high_layer": vhigh, "net": net})
                cur = nl
    return {"tracks": tracks, "vias": vias, "clashes": clashes,
            "crosses_pours": crossed_pours(obs)}


# ---------------------------------------------------------------------------
# Drag
# ---------------------------------------------------------------------------

def _same(a, b) -> bool:
    return abs(a[0] - b[0]) <= JOIN_TOL and abs(a[1] - b[1]) <= JOIN_TOL


def _on_inside(p, t) -> bool:
    """Whether point ``p`` lies on track ``t``'s centre line, not at an end."""
    a, b = (t.x1, t.y1), (t.x2, t.y2)
    if _same(p, a) or _same(p, b):
        return False
    return geom._pt_seg(p[0], p[1], a[0], a[1], b[0], b[1]) <= JOIN_TOL


@dataclass
class DragPlan:
    vias: list[dict] = field(default_factory=list)       # {index, from, to}
    tracks: list[dict] = field(default_factory=list)     # {index, from, to}
    refused: list[str] = field(default_factory=list)
    clashes: list[dict] = field(default_factory=list)
    crosses_pours: list[dict] = field(default_factory=list)


def find_via(board: LayoutBoard, x: float, y: float) -> list[int]:
    return [i for i, v in enumerate(board.vias) if _same((v.x, v.y), (x, y))]


def find_track(board: LayoutBoard, x1, y1, x2, y2, layer: str = "") -> list[int]:
    lay = board.layer_id(layer) if layer else ""
    out = []
    for i, t in enumerate(board.tracks):
        if lay and t.layer != lay:
            continue
        a, b = (t.x1, t.y1), (t.x2, t.y2)
        if (_same(a, (x1, y1)) and _same(b, (x2, y2))) or (_same(a, (x2, y2)) and _same(b, (x1, y1))):
            out.append(i)
    return out


def drag(board: LayoutBoard, *, via: Optional[int] = None, track: Optional[int] = None,
         dx: float = 0.0, dy: float = 0.0, clearance: float = 0.0,
         rules: Optional[RuleSet] = None) -> DragPlan:
    """What moves, what stretches, and whether it may: see the module."""
    plan = DragPlan()
    # Points that move, per layer ("*" = every layer the via spans).
    moving: list[tuple[tuple[float, float], set[str], str]] = []
    moved_vias: set[int] = set()
    moved_tracks: set[int] = set()
    net = ""
    if via is not None:
        v = board.vias[via]
        net = v.net
        if v.comp:
            plan.refused.append(f"the via belongs to {v.comp}; move the part instead")
            return plan
        moved_vias.add(via)
    elif track is not None:
        t = board.tracks[track]
        net = t.net
        if t.comp:
            plan.refused.append(f"the track belongs to {t.comp}; move the part instead")
            return plan
        moved_tracks.add(track)
        for i, v in enumerate(board.vias):
            if v.net == t.net and not v.comp and (_same((v.x, v.y), (t.x1, t.y1))
                                                  or _same((v.x, v.y), (t.x2, t.y2))):
                moved_vias.add(i)
    else:
        plan.refused.append("name a via or a track to move")
        return plan
    for i in moved_vias:
        v = board.vias[i]
        moving.append(((v.x, v.y), set(board.layers_between(v.low_layer, v.high_layer)), v.net))
    for i in moved_tracks:
        t = board.tracks[i]
        moving.append(((t.x1, t.y1), {t.layer}, t.net))
        moving.append(((t.x2, t.y2), {t.layer}, t.net))

    # Track ends of the net on a moving point follow; anything that cannot
    # follow refuses the drag.
    follow: dict[int, list[int]] = {}     # track index -> ends (1, 2) that stretch
    for i, t in enumerate(board.tracks):
        if i in moved_tracks or t.keepout or t.net != net or not net:
            continue
        for pt, layers, _ in moving:
            if t.layer not in layers:
                continue
            ends = [k for k, e in ((1, (t.x1, t.y1)), (2, (t.x2, t.y2))) if _same(e, pt)]
            if ends:
                if t.comp:
                    plan.refused.append(f"a track of {t.comp} ends at ({_r(pt[0])}, {_r(pt[1])})")
                follow.setdefault(i, [])
                for k in ends:
                    if k not in follow[i]:
                        follow[i].append(k)
            elif _on_inside(pt, t):
                plan.refused.append(
                    f"a {net} track on {t.layer} runs through ({_r(pt[0])}, {_r(pt[1])}) without ending "
                    "there; moving would leave it unconnected")
    for i in moved_tracks:
        t = board.tracks[i]
        for j, o in enumerate(board.tracks):
            if j == i or j in moved_tracks or o.net != net or o.layer != t.layer:
                continue
            for e in ((o.x1, o.y1), (o.x2, o.y2)):
                if _on_inside(e, t):
                    plan.refused.append(
                        f"a {net} track ends partway along the moved track at ({_r(e[0])}, {_r(e[1])}); "
                        "it would be left behind")
        # What else is joined to the segment between its ends. A via at an
        # end is in moved_vias, unless it belongs to a footprint.
        line = geom.capsule(t.x1, t.y1, t.x2, t.y2, 0.0)
        ends = [geom.circle(x, y, 0.0) for x, y in ((t.x1, t.y1), (t.x2, t.y2))]
        for j, v in enumerate(board.vias):
            if (net and v.net == net and j not in moved_vias
                    and t.layer in board.layers_between(v.low_layer, v.high_layer)
                    and geom.clearance(geom.circle(v.x, v.y, 0.0), line) <= t.width / 2 + EPS):
                plan.refused.append(f"a via{f' of {v.comp}' if v.comp else ''} lies on the moved track "
                                    f"at ({_r(v.x)}, {_r(v.y)}); it would be left behind")
        for p in board.pads:
            s = p.shape_on(t.layer) if net and p.net == net else None
            if s is not None and geom.clearance(line, s) <= EPS < min(geom.clearance(e, s) for e in ends):
                plan.refused.append(f"the moved track crosses {pad_label(p)}; it would be left behind")
    for a in board.arcs:
        if a.net != net or not net or a.keepout:
            continue
        pts = geom.arc_points(a.cx, a.cy, a.radius, a.a1, a.a2)
        for pt, layers, _ in moving:
            if a.layer in layers and (_same(pts[0], pt) or _same(pts[-1], pt)):
                plan.refused.append(f"an arc ends at ({_r(pt[0])}, {_r(pt[1])}); arcs do not stretch")
        for i in moved_tracks:
            for e in (pts[0], pts[-1]):
                if a.layer == board.tracks[i].layer and _on_inside(e, board.tracks[i]):
                    plan.refused.append(f"an arc ends partway along the moved track at ({_r(e[0])}, "
                                        f"{_r(e[1])}); it would be left behind")
    for p in board.pads:
        for pt, layers, _ in moving:
            for c in p.copper:
                if c.layer not in layers:
                    continue
                s = p.shape_on(c.layer)
                if s is not None and geom.clearance(geom.circle(pt[0], pt[1], 0), s) <= EPS:
                    plan.refused.append(f"{pad_label(p)} lies under ({_r(pt[0])}, {_r(pt[1])}); "
                                        "move the part, not the copper on its pad")
                    break
    if plan.refused:
        plan.refused = list(dict.fromkeys(plan.refused))
        return plan

    def mv(p):
        return (p[0] + dx, p[1] + dy)

    obs = Obstacles(board, rules, clearance)
    ignore = {("via", i) for i in moved_vias} | {("track", i) for i in moved_tracks} \
        | {("track", i) for i in follow}
    for i in sorted(moved_vias):
        v = board.vias[i]
        nx, ny = mv((v.x, v.y))
        plan.vias.append({"index": i, "net": v.net, "from": [_r(v.x), _r(v.y)], "to": [_r(nx), _r(ny)]})
        for it in via_items(board, nx, ny, v.diameter, v.low_layer, v.high_layer, v.net):
            plan.clashes.extend(obs.clashes(it, ignore))
            obs.add(it)
    for i in sorted(moved_tracks | set(follow)):
        t = board.tracks[i]
        a, b = (t.x1, t.y1), (t.x2, t.y2)
        if i in moved_tracks:
            a, b = mv(a), mv(b)
        else:
            if 1 in follow[i]:
                a = mv(a)
            if 2 in follow[i]:
                b = mv(b)
        if _same(a, b):
            plan.refused.append(f"a {t.net} track on {t.layer} would shrink to nothing")
            continue
        plan.tracks.append({"index": i, "net": t.net, "layer": t.layer, "width": _r(t.width),
                            "from": [_r(t.x1), _r(t.y1), _r(t.x2), _r(t.y2)],
                            "to": [_r(a[0]), _r(a[1]), _r(b[0]), _r(b[1])]})
        it = track_items(t.layer, a[0], a[1], b[0], b[1], t.width, t.net)[0]
        plan.clashes.extend(obs.clashes(it, ignore))
        obs.add(it)
    plan.crosses_pours = crossed_pours(obs)
    return plan


# ---------------------------------------------------------------------------
# Netlist before and after
# ---------------------------------------------------------------------------

def netlist_from_pins(pins: Iterable[dict]) -> dict[str, list[str]]:
    """``{net: sorted ["R1-2", ...]}`` from project.get_nets pin records."""
    out: dict[str, set[str]] = {}
    for p in pins or ():
        if not isinstance(p, dict):
            continue
        net = str(p.get("net") or p.get("net_name") or "").strip()
        comp = str(p.get("component") or p.get("designator") or "").strip()
        pin = str(p.get("pin") or p.get("pin_number") or "").strip()
        if net and comp:
            out.setdefault(net, set()).add(f"{comp}-{pin}" if pin else comp)
    return {n: sorted(v) for n, v in sorted(out.items())}


def netlist_diff(before: dict[str, list[str]], after: dict[str, list[str]],
                 limit: int = 200) -> dict[str, Any]:
    """What changed between two netlists.

    A net whose name went and whose exact pins came back under another name
    is a rename, not a removal and an addition. A pin on one net before and
    another after has moved; one only before was removed, only after added.
    """
    gone = {n: set(p) for n, p in before.items() if n not in after}
    new = {n: set(p) for n, p in after.items() if n not in before}
    renamed = []
    for n, pins in sorted(gone.items()):
        match = [m for m, q in new.items() if q == pins]
        if len(match) == 1:
            renamed.append({"from": n, "to": match[0], "pins": len(pins)})
            new.pop(match[0])
    for r in renamed:
        gone.pop(r["from"])
    where_b = {p: n for n, ps in before.items() for p in ps}
    where_a = {p: n for n, ps in after.items() for p in ps}
    rename_to = {r["from"]: r["to"] for r in renamed}
    moved = [{"pin": p, "from": where_b[p], "to": where_a[p]}
             for p in sorted(set(where_b) & set(where_a))
             if rename_to.get(where_b[p], where_b[p]) != where_a[p]]
    removed_pins = [{"pin": p, "net": where_b[p]} for p in sorted(set(where_b) - set(where_a))]
    added_pins = [{"pin": p, "net": where_a[p]} for p in sorted(set(where_a) - set(where_b))]
    changed = []
    for n in sorted(set(before) & set(after)):
        b, a = set(before[n]), set(after[n])
        if a != b:
            changed.append({"net": n, "gained": sorted(a - b), "lost": sorted(b - a)})
    single = sorted(n for n, p in after.items() if len(p) == 1)
    single_before = {n for n, p in before.items() if len(p) == 1}
    out = {
        "nets_before": len(before), "nets_after": len(after),
        "renamed": renamed[:limit],
        "removed_nets": sorted(gone)[:limit],
        "added_nets": sorted(new)[:limit],
        "changed_nets": changed[:limit],
        "moved_pins": moved[:limit],
        "removed_pins": removed_pins[:limit],
        "added_pins": added_pins[:limit],
        "single_pin_nets": single[:limit],
        "new_single_pin_nets": [n for n in single if n not in single_before][:limit],
    }
    out["unchanged"] = not any(out[k] for k in ("renamed", "removed_nets", "added_nets",
                                                 "changed_nets", "moved_pins", "removed_pins",
                                                 "added_pins"))
    return out
