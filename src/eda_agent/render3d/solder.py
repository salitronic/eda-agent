# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Solder joints from the physics of molten solder wetting copper.

A joint is about a millimetre across, well under solder's capillary
length (sqrt(gamma / rho g) is about 2.6 mm for SAC305: gamma about
0.5 N/m, rho about 7400 kg/m3; a Bond number near 0.15 at 1 mm), so
surface tension shapes it and gravity hardly does. The molten surface
then has one mean curvature throughout (Young-Laplace: the pressure is
the same everywhere in the drop), and a fillet's cross-section is a
circular arc. Where the arc meets a surface it makes that surface's
contact angle: about 30 degrees on a copper land, about 20 up a tinned
termination or lead, which is why solder climbs a pin. How far it climbs
is set by how much solder there is: for a surface part, the paste the
stencil prints (aperture x 0.12 mm, half of it metal once the flux has
gone); for a through-hole pin, the barrel's fill and the fillet a wave or
an iron leaves, as tall as the lead allows. With too little to reach the
land's angle, the contact line stays pinned at the land's edge and the
angle there is smaller: a lean joint.

What stands over each land (a chip's end face, a gull-wing lead's foot
and heel) and the section of each lead in its hole are read from the
part's own 3D model, as placed on the board.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np

#: Contact angles, degrees: molten SAC305 on a copper land, and up a
#: tinned lead or termination.
THETA_LAND = 30.0
THETA_LEAD = 20.0
#: Stencil thickness (mm), and the share of printed paste that is metal
#: by volume.
STENCIL = 0.12
METAL = 0.5
#: The layer of solder left on all of a wetted land (mm).
FILM = 0.012
#: How high a through-hole fillet stands at most up its lead: on the far
#: face, where the wave or the iron fills it, and on the part's own,
#: where solder wicked up the barrel (mm).
THT_FAR = 0.8
THT_OWN = 0.3
#: How far a joint's surface sits above the face it lies on (mm), so it
#: never fights the face for the same depth.
LIFT = 0.002


def smoothstep(a: float, b: float, x):
    t = np.clip((np.asarray(x, dtype=np.float64) - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@dataclass(frozen=True)
class Meniscus:
    """A concave meniscus between a wall (x = 0, wetted up to h) and a
    land (out to the toe at x = l): a circular arc meeting the land at the
    land's contact angle (smaller when there is too little solder to make
    it) and the wall at the lead's, or steeper when the solder runs out
    before it climbs that high."""
    l: float
    h: float
    r: float
    xc: float
    zc: float

    @staticmethod
    def new(l: float, cap: float) -> "Meniscus":
        """The meniscus over a land l long whose wall it climbs at most cap up."""
        l = max(l, 1e-6)
        cap = max(cap, 1e-4)
        tl = math.radians(THETA_LAND)
        pw_eq = math.radians(90.0 - THETA_LEAD)

        def height(tl: float, pw: float) -> float:
            return l * (math.cos(tl) - math.cos(pw)) / (math.sin(pw) - math.sin(tl))

        if cap < l * math.tan(tl) * 1.02:
            # Too little to make the land's angle: pinned at the land's
            # edge, flatter there.
            tl = math.atan(cap / l) * 0.6
        if height(tl, pw_eq) <= cap:
            pw = pw_eq
        else:
            # The wall angle that brings the arc to the wall at cap.
            a, b = tl + 1e-6, pw_eq
            for _ in range(60):
                m = (a + b) / 2
                if height(tl, m) < cap:
                    a = m
                else:
                    b = m
            pw = (a + b) / 2
        r = l / (math.sin(pw) - math.sin(tl))
        return Meniscus(l, r * (math.cos(tl) - math.cos(pw)), r,
                        l + r * math.sin(tl), r * math.cos(tl))

    @staticmethod
    def by_volume(l: float, tall: float, wide: float, v: float) -> "Meniscus":
        """The meniscus v mm3 of solder makes along a fillet wide across,
        its land l long, on a wall tall high: as much as the solder fills,
        never above the wall."""
        full = Meniscus.new(l, tall)
        if full.area() * wide <= v:
            return full
        a, b = 1e-3, full.h
        for _ in range(40):
            m = (a + b) / 2
            if Meniscus.new(l, m).area() * wide < v:
                a = m
            else:
                b = m
        return Meniscus.new(l, (a + b) / 2)

    def z(self, x):
        """The height at x from the wall: h at the wall, 0 at the toe."""
        x = np.clip(np.asarray(x, dtype=np.float64), 0.0, self.l)
        s = np.clip((self.xc - x) / self.r, -1.0, 1.0)
        return np.clip(self.zc - self.r * np.sqrt(1 - s * s), 0.0, self.h)

    def area(self) -> float:
        """The cross-section's area under the meniscus (mm2)."""
        n = 32
        x = (np.arange(n) + 0.5) / n * self.l
        return float(self.z(x).sum() * self.l / n)


@dataclass(frozen=True)
class Over:
    """What stands over a surface land, from the part's model, in the
    land's frame (along: outward from the part's middle; across: from the
    land's centre line), mm."""
    face: float          # how far out the part reaches over the land
    toe_wall: float      # how high the termination stands at that face
    foot_in: float       # where the foot ends inwards; past it a lead lifts off
    heel_wall: float     # how high the lead stands where it lifts off
    half: float          # the foot's half width
    mid: float           # and its centre across the land


def over_land(pts: np.ndarray, dir_: tuple[float, float], across: tuple[float, float],
              centre: float, middle: float, length: float, wid: float) -> Optional[Over]:
    """What of the part stands over a land, from its model's points
    (N x 3: x, y relative to the part's middle, z up from the land's
    face). None when the model has nothing there."""
    foot = 0.3
    inner, outer = centre - length / 2, centre + length / 2
    a = pts[:, 0] * dir_[0] + pts[:, 1] * dir_[1]
    c = pts[:, 0] * across[0] + pts[:, 1] * across[1] - middle
    z = pts[:, 2]
    keep = (np.abs(c) <= wid / 2 + 0.05) & (a >= inner - 0.5) & (a <= outer + 0.05)
    if not keep.any():
        return None
    a, c, z = a[keep], c[keep], z[keep]
    face = float(a.max())
    toe_wall = float(max(0.0, z[a >= face - 0.2].max()))
    low = z <= foot
    if low.any():
        foot_in = float(a[low].min())
        c0, c1 = float(c[low].min()), float(c[low].max())
        half, mid = float(np.clip((c1 - c0) / 2, 0.05, wid / 2)), (c0 + c1) / 2
    else:
        foot_in, half, mid = float("inf"), wid / 2, 0.0
    near = (a >= foot_in - 0.05) & (a <= foot_in + 0.2)
    heel_wall = min(0.6, float(z[near].max())) if near.any() else 0.0
    return Over(face, max(toe_wall, 0.05), foot_in, max(heel_wall, 0.0), half, mid)


def surface_grid(pad_xy: tuple[float, float], size: tuple[float, float], rot_deg: float,
                 part_xy: tuple[float, float], pts: Optional[np.ndarray],
                 round_: bool) -> Optional[np.ndarray]:
    """A surface pad's joint as a grid (rows, cols, 3) of x, y (board mm)
    and height above the land, from what stands over the land: the layer
    over all of it; at the toe (the land beyond the part's end face or a
    lead's tip) the meniscus from the land's outer edge up the
    termination; at the heel (the land inside where a lead lifts off) one
    up the lead's bend; along the foot's sides, where the land is wider
    than the lead, one up its sides. Toe and heel share the printed paste
    by volume. A land under the part's middle (a thermal pad) gets the
    layer only. ``pts`` are the part's model points relative to the
    part's middle, z up from the land's face."""
    na, nc = 34, 24
    w, h = size
    if w <= 0 or h <= 0:
        return None
    sr, cr = math.sin(math.radians(rot_deg)), math.cos(math.radians(rot_deg))
    px, py = pad_xy[0] - part_xy[0], pad_xy[1] - part_xy[1]
    ax, ay = (cr, sr), (-sr, cr)
    dx, dy = px * ax[0] + py * ax[1], px * ay[0] + py * ay[1]
    under = abs(dx / (w / 2)) < 0.3 and abs(dy / (h / 2)) < 0.3
    along_x = abs(dx / w) >= abs(dy / h)
    length, wid, sign = (w, h, math.copysign(1.0, dx)) if along_x else (h, w, math.copysign(1.0, dy))
    axis = ax if along_x else ay
    dir_ = (axis[0] * sign, axis[1] * sign)
    across = (-dir_[1], dir_[0])
    centre = px * dir_[0] + py * dir_[1]
    middle = px * across[0] + py * across[1]
    inner, outer = centre - length / 2, centre + length / 2
    over = over_land(pts, dir_, across, centre, middle, length, wid) if pts is not None and len(pts) else None
    if over is None:
        over = Over(centre - length / 4, 0.4, inner - 1.0, 0.0, wid / 2, 0.0)
    toe = float(np.clip(outer - over.face, 0.0, length))
    heel = (min(over.foot_in - inner, length - toe)
            if over.foot_in > inner + 0.05 and over.heel_wall > 0.05 else 0.0)
    width = 2 * over.half
    spare = max(0.0, length * wid * (STENCIL * METAL - FILM))
    want_t = Meniscus.new(toe, over.toe_wall * 0.95).area() if toe >= 0.03 else 0.0
    want_h = Meniscus.new(heel, over.heel_wall * 0.95).area() if heel >= 0.03 else 0.0

    def share(want: float) -> float:
        return spare * want / (want_t + want_h) if want_t + want_h > 0 else 0.0

    mt = (Meniscus.by_volume(toe, over.toe_wall * 0.95, width, share(want_t))
          if want_t > 0 and not under else None)
    mh = (Meniscus.by_volume(heel, over.heel_wall * 0.95, width, share(want_h))
          if want_h > 0 and not under else None)
    side_room = max(0.0, wid / 2 - over.half)
    ms = (Meniscus.new(side_room, min(mt.h, over.toe_wall))
          if mt is not None and side_room > 0.03 else None)

    ua = np.linspace(-1.0, 1.0, na + 1)[:, None] * np.ones((1, nc + 1))
    uc = np.linspace(-1.0, 1.0, nc + 1)[None, :] * np.ones((na + 1, 1))
    din = (1 - ua) / 2 * length
    c = uc * wid / 2
    off = np.maximum(np.abs(c - over.mid) - over.half, 0.0)
    edge = smoothstep(0.0, 0.04 * length, din) * (1 - smoothstep(0.96 * length, length, din))
    rim = 1 - smoothstep(0.88 * wid / 2, wid / 2, np.abs(c))
    taper = (np.clip(1 - off / side_room, 0, 1) ** 2) if side_room > 1e-3 else rim
    z = FILM * edge * rim
    if mt is not None:
        fall = np.where(din <= toe, mt.z(toe - din),
                        mt.h * (1 - smoothstep(toe, toe + 0.08, din)))
        z = np.maximum(z, FILM * edge + fall * taper)
    if mh is not None:
        start = length - heel
        fall = np.where(din >= start, mh.z(din - start),
                        mh.h * smoothstep(start - 0.08, start, din))
        z = np.maximum(z, FILM * edge + fall * taper)
    if ms is not None:
        sides = (off > 0) & (din > toe) & (din < length - heel)
        z = np.where(sides, np.maximum(z, FILM * edge + ms.z(off) * rim), z)
    if round_:
        a = ua * np.sqrt(1 - uc * uc / 2)
        b = uc * np.sqrt(1 - ua * ua / 2)
    else:
        a, b = ua, uc
    la, lc = a * length / 2 * 0.985, b * wid / 2 * 0.985
    lx, ly = (la * sign, lc) if along_x else (lc, la * sign)
    x = pad_xy[0] + lx * cr - ly * sr
    y = pad_xy[1] + lx * sr + ly * cr
    return np.dstack([x, y, z])


def _stadium_frame() -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Points round a stadium about its centre, its core either side of
    the middle along x: the right end's arc, the upper side, the left
    end's arc, the lower side, closed; each as (core point at core 1,
    outward normal). Stadiums of any size sampled alike line up point for
    point."""
    arc, side = 16, 6
    out = []
    for i in range(arc):
        th = -math.pi / 2 + math.pi * i / arc
        out.append(((1.0, 0.0), (math.cos(th), math.sin(th))))
    for i in range(side):
        out.append(((1.0 - 2.0 * i / side, 0.0), (0.0, 1.0)))
    for i in range(arc):
        th = math.pi / 2 + math.pi * i / arc
        out.append(((-1.0, 0.0), (math.cos(th), math.sin(th))))
    for i in range(side):
        out.append(((-1.0 + 2.0 * i / side, 0.0), (0.0, -1.0)))
    out.append(out[0])
    return out


@dataclass(frozen=True)
class Stadium:
    c: tuple[float, float]
    a: float
    r: float

    def at(self, cn, grow: float = 0.0) -> tuple[float, float]:
        (core, n) = cn
        return (self.c[0] + self.a * core[0] + (self.r + grow) * n[0],
                self.c[1] + self.a * core[1] + (self.r + grow) * n[1])

    def contains(self, u, v, margin: float):
        du = np.maximum(np.abs(u - self.c[0]) - self.a, 0.0)
        dv = v - self.c[1]
        return du * du + dv * dv <= (self.r + margin) ** 2


def lead_in_hole(tris: np.ndarray, local: Callable, hole: Stadium,
                 thick: float) -> Optional[tuple[Stadium, bool]]:
    """A lead's section inside a hole, from the part's model (triangles,
    T x 3 x 3, z 0 at the board's top face): the box of where the model
    crosses the board's middle plane within the hole, as a stadium in the
    hole's frame; and whether the model comes out of the far face there."""
    if tris is None or not len(tris):
        return None
    mid = -thick / 2
    us, vs = [], []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        a, b = tris[:, i], tris[:, j]
        cross = (a[:, 2] - mid) * (b[:, 2] - mid) < 0
        if not cross.any():
            continue
        a, b = a[cross], b[cross]
        k = (mid - a[:, 2]) / (b[:, 2] - a[:, 2])
        x = a[:, 0] + (b[:, 0] - a[:, 0]) * k
        y = a[:, 1] + (b[:, 1] - a[:, 1]) * k
        u, v = local(x, y)
        inside = hole.contains(u, v, 0.05)
        us.append(u[inside])
        vs.append(v[inside])
    u = np.concatenate(us) if us else np.zeros(0)
    v = np.concatenate(vs) if vs else np.zeros(0)
    if not len(u):
        return None
    p = tris.reshape(-1, 3)
    pu, pv = local(p[:, 0], p[:, 1])
    through = bool(((p[:, 2] < -thick - 0.05) & hole.contains(pu, pv, 0.05)).any())
    hu, hv = (u.max() - u.min()) / 2, (v.max() - v.min()) / 2
    a, r = (hu - hv, hv) if hu >= hv else (0.0, hv)
    return Stadium(((u.max() + u.min()) / 2, (v.max() + v.min()) / 2), a, max(r, 0.02)), through


def through_hole_grids(pad_xy: tuple[float, float], size: tuple[float, float], rot_deg: float,
                       drill: float, slot: float, part_on_top: bool, thick: float,
                       tris: Optional[np.ndarray]) -> list[tuple[np.ndarray, bool]]:
    """A drilled pad's joint, round or slotted, on both faces: (grid,
    on top). Where a lead comes out of a face (the part's own face always,
    the far one when the model reaches through) the solder fills the
    barrel round it and climbs it in a meniscus from the land's edge, the
    land's angle at the toe, the lead's at the top, following the lead's
    own section and the land's outline. Where none comes out the barrel
    is filled to a shallow dish and the land carries a low rim. ``tris``
    are the part's model triangles in board mm, z 0 at the top face."""
    cap_n, ring_n = 6, 14
    w, h = size
    along_x = w >= h
    length, wid = (w, h) if along_x else (h, w)
    slot = max(slot, drill)
    hole = Stadium((0.0, 0.0), max(0.0, (slot - drill) / 2), drill / 2)
    land = Stadium((0.0, 0.0), max(0.0, (length - wid) / 2), wid / 2 * 0.985)
    if land.r <= hole.r:
        return []
    sr, cr = math.sin(math.radians(rot_deg)), math.cos(math.radians(rot_deg))

    def local(x, y):
        dx, dy = x - pad_xy[0], y - pad_xy[1]
        lx, ly = dx * cr + dy * sr, -dx * sr + dy * cr
        return (lx, ly) if along_x else (ly, lx)

    def place(u: float, v: float) -> tuple[float, float]:
        lx, ly = (u, v) if along_x else (v, u)
        return pad_xy[0] + lx * cr - ly * sr, pad_xy[1] + lx * sr + ly * cr

    lead = lead_in_hole(tris, local, hole, thick) if tris is not None else None
    floor = 0.009
    frame = _stadium_frame()
    out = []
    for top in (True, False):
        own_side = top == part_on_top
        stem = lead[0] if lead is not None and (own_side or lead[1]) else None
        rows = []
        for cn in frame:
            row = []
            if stem is not None:
                inner, edge = stem.at(cn), land.at(cn)
                span = math.hypot(edge[0] - inner[0], edge[1] - inner[1])
                m = Meniscus.new(max(span, 0.02), THT_OWN if own_side else THT_FAR)
                for j in range(ring_n + 1):
                    k = j / ring_n
                    p = place(inner[0] + (edge[0] - inner[0]) * k, inner[1] + (edge[1] - inner[1]) * k)
                    row.append((*p, max(FILM + float(m.z(span * k)), floor)))
            else:
                dish = 0.04
                for j in range(cap_n + 1):
                    q = j / cap_n
                    p = Stadium(hole.c, hole.a, hole.r * q).at(cn)
                    row.append((*place(*p), floor + dish * q * q))
                inner, edge = hole.at(cn), land.at(cn)
                span = math.hypot(edge[0] - inner[0], edge[1] - inner[1])
                m = Meniscus.new(max(span, 0.02), floor + dish - FILM)
                for j in range(1, ring_n + 1):
                    k = j / ring_n
                    p = place(inner[0] + (edge[0] - inner[0]) * k, inner[1] + (edge[1] - inner[1]) * k)
                    row.append((*p, FILM + float(m.z(span * k))))
            rows.append(row)
        out.append((np.array(rows, np.float64), top))
    return out


def part_geometry(parts: Any, mm_per_mil: float) -> dict[str, np.ndarray]:
    """Each part's model triangles (T x 3 x 3, board mm in Altium's frame,
    z 0 at the board's top face), by designator, from a parts mesh."""
    if parts is None or not len(getattr(parts, "indices", ())):
        return {}
    out: dict[str, np.ndarray] = {}
    start = 0
    for des, stat in zip(parts.designators, parts.part_stats):
        n = int(stat[1])
        if n:
            out[des] = parts.positions[parts.indices[start:start + n]].astype(np.float64)
        start += n
    return out
