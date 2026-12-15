# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Draw one library symbol, from the primitives ``rows.read_rows`` gives for
a SchLib symbol, as an SVG thumbnail.

Coordinates are mils, y up as Altium keeps them; the drawing flips y. A pin
row's ``x, y`` is its electrical end, where a wire connects; the pin runs
``length`` back to the body, against its orientation (degrees: 0 points
right, 90 up, 180 left, 270 down; 0 to 3 are taken as quarter turns).
"""
from __future__ import annotations

import math
from html import escape
from typing import Any, Iterable

_DIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
INK = "#00007f"
BODY = "#ffffb0"
PIN = "#000000"


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _pin_ends(r: dict) -> tuple[float, float, float, float, int, int]:
    """``(hot_x, hot_y, body_x, body_y, dx, dy)`` of one pin row."""
    turn = int(round(_num(r.get("orientation"))))
    degrees = turn * 90 if 0 <= turn <= 3 else turn % 360
    dx, dy = _DIR.get(degrees, (1, 0))
    x, y, ln = _num(r.get("x")), _num(r.get("y")), _num(r.get("length"))
    return x, y, x - dx * ln, y - dy * ln, dx, dy


def _pts(vertices: Any) -> list[tuple[float, float]]:
    out = []
    for v in vertices or []:
        if isinstance(v, dict):
            out.append((_num(v.get("x")), _num(v.get("y"))))
        elif isinstance(v, (list, tuple)) and len(v) >= 2:
            out.append((_num(v[0]), _num(v[1])))
    return out


def _extent(prims: dict[str, list[dict]]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []

    def add(x: float, y: float) -> None:
        xs.append(x)
        ys.append(y)

    for r in prims.get("pin", []):
        hx, hy, bx, by, _, _ = _pin_ends(r)
        add(hx, hy)
        add(bx, by)
    for kind in ("rectangle", "round_rectangle", "line", "frame"):
        for r in prims.get(kind, []):
            add(_num(r.get("x1")), _num(r.get("y1")))
            add(_num(r.get("x2")), _num(r.get("y2")))
    for kind in ("polyline", "polygon"):
        for r in prims.get(kind, []):
            for x, y in _pts(r.get("vertices")):
                add(x, y)
    for kind in ("arc", "ellipse", "elliptical_arc"):
        for r in prims.get(kind, []):
            rx = _num(r.get("radius"))
            ry = _num(r.get("radius_y"), rx) or rx
            add(_num(r.get("x")) - rx, _num(r.get("y")) - ry)
            add(_num(r.get("x")) + rx, _num(r.get("y")) + ry)
    for r in prims.get("text", []):
        add(_num(r.get("x")), _num(r.get("y")))
    if not xs:
        return (0.0, 0.0, 100.0, 100.0)
    return (min(xs), min(ys), max(xs), max(ys))


def count_primitives(prims: dict[str, list[dict]]) -> dict[str, int]:
    return {k: len(v) for k, v in sorted(prims.items()) if v}


def render_symbol_svg(prims: dict[str, list[dict]], title: str = "",
                      size: int = 400, margin: float = 100.0) -> str:
    """An SVG of the symbol drawn by ``prims`` ({kind: [row, ...]})."""
    x0, y0, x1, y1 = _extent(prims)
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    w, h = max(x1 - x0, 1.0), max(y1 - y0, 1.0)
    scale = size / max(w, h)

    def X(x: float) -> float:
        return round((x - x0) * scale, 2)

    def Y(y: float) -> float:
        return round((y1 - y) * scale, 2)

    sw = max(1.0, 10 * scale)
    font = max(8.0, 60 * scale)
    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{round(w * scale)}" '
        f'height="{round(h * scale)}" viewBox="0 0 {round(w * scale, 2)} '
        f'{round(h * scale, 2)}">',
        f'<title>{escape(title)}</title>',
        '<rect width="100%" height="100%" fill="#ffffff"/>']

    def fill_of(r: dict) -> str:
        return BODY if r.get("solid") else "none"

    for r in prims.get("rectangle", []) + prims.get("round_rectangle", []):
        xa, xb = sorted((_num(r.get("x1")), _num(r.get("x2"))))
        ya, yb = sorted((_num(r.get("y1")), _num(r.get("y2"))))
        rx = _num(r.get("corner_x")) * scale
        out.append(f'<rect x="{X(xa)}" y="{Y(yb)}" width="{round((xb - xa) * scale, 2)}" '
                   f'height="{round((yb - ya) * scale, 2)}" rx="{round(rx, 2)}" '
                   f'fill="{fill_of(r)}" stroke="{INK}" stroke-width="{sw}"/>')
    for r in prims.get("polygon", []):
        pts = " ".join(f"{X(x)},{Y(y)}" for x, y in _pts(r.get("vertices")))
        out.append(f'<polygon points="{pts}" fill="{fill_of(r)}" stroke="{INK}" '
                   f'stroke-width="{sw}"/>')
    for r in prims.get("ellipse", []):
        rx = _num(r.get("radius"))
        ry = _num(r.get("radius_y"), rx) or rx
        out.append(f'<ellipse cx="{X(_num(r.get("x")))}" cy="{Y(_num(r.get("y")))}" '
                   f'rx="{round(rx * scale, 2)}" ry="{round(ry * scale, 2)}" '
                   f'fill="{fill_of(r)}" stroke="{INK}" stroke-width="{sw}"/>')
    for r in prims.get("line", []):
        out.append(f'<line x1="{X(_num(r.get("x1")))}" y1="{Y(_num(r.get("y1")))}" '
                   f'x2="{X(_num(r.get("x2")))}" y2="{Y(_num(r.get("y2")))}" '
                   f'stroke="{INK}" stroke-width="{sw}"/>')
    for r in prims.get("polyline", []):
        pts = " ".join(f"{X(x)},{Y(y)}" for x, y in _pts(r.get("vertices")))
        out.append(f'<polyline points="{pts}" fill="none" stroke="{INK}" '
                   f'stroke-width="{sw}"/>')
    for r in prims.get("arc", []) + prims.get("elliptical_arc", []):
        out.append(_arc(r, X, Y, scale, sw))
    for r in prims.get("pin", []):
        if r.get("hidden"):
            continue
        out.extend(_pin(r, X, Y, sw, font))
    for r in prims.get("text", []):
        out.append(f'<text x="{X(_num(r.get("x")))}" y="{Y(_num(r.get("y")))}" '
                   f'font-family="Arial" font-size="{font}" fill="{INK}">'
                   f'{escape(str(r.get("text") or ""))}</text>')
    out.append("</svg>")
    return "\n".join(out)


def _arc(r: dict, X, Y, scale: float, sw: float) -> str:
    cx, cy = _num(r.get("x")), _num(r.get("y"))
    rx = _num(r.get("radius"))
    ry = _num(r.get("radius_y"), rx) or rx
    a0, a1 = _num(r.get("start_angle")), _num(r.get("end_angle"))
    sweep = (a1 - a0) % 360 or 360
    if sweep >= 359.99:
        return (f'<ellipse cx="{X(cx)}" cy="{Y(cy)}" rx="{round(rx * scale, 2)}" '
                f'ry="{round(ry * scale, 2)}" fill="none" stroke="{INK}" stroke-width="{sw}"/>')
    sx = cx + rx * math.cos(math.radians(a0))
    sy = cy + ry * math.sin(math.radians(a0))
    ex = cx + rx * math.cos(math.radians(a1))
    ey = cy + ry * math.sin(math.radians(a1))
    large = 1 if sweep > 180 else 0
    return (f'<path d="M {X(sx)} {Y(sy)} A {round(rx * scale, 2)} {round(ry * scale, 2)} '
            f'0 {large} 0 {X(ex)} {Y(ey)}" fill="none" stroke="{INK}" stroke-width="{sw}"/>')


def _pin(r: dict, X, Y, sw: float, font: float) -> Iterable[str]:
    ex, ey, x, y, dx, dy = _pin_ends(r)
    yield (f'<line x1="{X(x)}" y1="{Y(y)}" x2="{X(ex)}" y2="{Y(ey)}" stroke="{PIN}" '
           f'stroke-width="{sw}" data-pin="{escape(str(r.get("designator") or ""))}"/>')
    if r.get("show_designator", True):
        mx, my = (x + ex) / 2, (y + ey) / 2
        yield (f'<text x="{X(mx)}" y="{round(Y(my) - sw - 2, 2)}" font-family="Arial" '
               f'font-size="{font * 0.8}" text-anchor="middle" fill="{PIN}">'
               f'{escape(str(r.get("designator") or ""))}</text>')
    if r.get("show_name", True) and r.get("name"):
        # The name sits inside the body, beside the pin's body end.
        anchor = {1: "end", -1: "start"}.get(dx, "middle")
        nx, ny = x - dx * 30, y - dy * 30
        yield (f'<text x="{X(nx)}" y="{Y(ny) + font / 3}" font-family="Arial" '
               f'font-size="{font}" text-anchor="{anchor}" fill="{PIN}">'
               f'{escape(str(r.get("name")))}</text>')
