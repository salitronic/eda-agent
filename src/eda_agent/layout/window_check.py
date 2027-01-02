# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Screen a PCB window without constructing or caching a full board.

All geometry here is absolute, in mils. Only the read boundary uses coords.
Endpoint checks answer a local question, never connectivity between pads.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Optional

from . import drc, geom
from .partial import _box, _names, read_geometry
from .read_altium import _m, _pad, _pt

_SIGNAL = re.compile(r"(?:TopLayer|BottomLayer|MidLayer[1-9][0-9]*)$")
_PAD_SHAPES = {"round", "circle", "rounded", "oval", "obround", "rect", "rectangle",
               "roundrect", "roundedrect", "rounded_rectangle", "roundedrectangular",
               "octagon", "octagonal"}
_EPS = 1e-8  # Rounding noise only, well below a single Altium coordinate.
#: A pour keeps exactly the clearance, and its rounded corners are stored on
#: whole coordinates, so its gap reads a hair under. Ten coordinates.
_GAP_TOLERANCE = 0.001
_RULES = ("short", "clearance", "width", "dangling")


async def _window(bridge, file, section, bounds, margin):
    rows = []
    offset = 0
    while True:
        # Never pass the target nets here. The other side of a collision
        # is normally a net we weren't asked to check.
        # Skip the full-board polygon outline pass. Only real copper is checked.
        data = await read_geometry(bridge, expect_file=file, section=section,
                                   kinds="track,arc,via,region,fill" if section == "copper" else "",
                                   bounds=bounds, margin=margin, limit=10000, offset=offset)
        rows.extend(data[section])
        if not data["more"]:
            return rows
        offset = data["next_offset"]


def _clip(a, b, bounds, grow):
    """Clip the centreline for gap measurements, keeping both real ends separately."""
    lo, hi = 0.0, 1.0
    for i in (0, 1):
        start, step = a[i], b[i] - a[i]
        left, right = bounds[i] - grow, bounds[i + 2] + grow
        if not step:
            if not left <= start <= right:
                return None
            continue
        t, u = (left - start) / step, (right - start) / step
        lo, hi = max(lo, min(t, u)), min(hi, max(t, u))
        if hi < lo:
            return None
    return [(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])) for t in (lo, hi)]


def _shapes(pads, copper, bounds, margin, unsupported):
    """One item per conductive layer. An outline is not its poured copper."""
    items, ends = [], {}
    for i, raw in enumerate(pads):
        pad = _pad(raw)
        if not pad.copper:
            unsupported["empty_pad_stack"] += 1
        for c in pad.copper:
            if not _SIGNAL.fullmatch(c.layer):
                continue
            if c.shape.lower() not in _PAD_SHAPES or min(c.w, c.h) <= 0:
                unsupported["pad_shape"] += 1
                continue
            items.append(drc.Item("pad", i, pad.net, c.layer, pad.shape_on(c.layer), pad.key))

    for i, raw in enumerate(copper):
        kind, layer = raw["k"], raw["layer"]
        if raw.get("keepout") or kind == "polygon" or raw.get("cutout"):
            continue
        if kind != "via" and not _SIGNAL.fullmatch(layer):
            continue
        net, comp = raw.get("net") or raw.get("pour_net", ""), raw.get("comp", "")
        if kind == "via":
            x, y, d, hole = map(_m, raw["v"])
            sizes = {l: _m(s) for l, s in raw.get("sizes") or []}
            if not sizes:
                # Without the layer stack we cannot infer a blind or buried
                # span. Its two stated ends are still usable.
                unsupported["missing_via_stack"] += 1
                sizes = {raw.get(k, ""): d for k in ("low", "high")}
            for lay, size in sizes.items():
                if not _SIGNAL.fullmatch(lay) or max(size, hole) <= 0:
                    unsupported["via_layer"] += 1
                    continue
                shape = geom.circle(x, y, max(size, hole))
                items.append(drc.Item("via", i, net, lay, shape, comp))
            continue
        if kind == "track":
            x1, y1, x2, y2, width = map(_m, raw["v"])
            if width <= 0:
                raise ValueError("Invalid trace width in scoped geometry")
            a, b = (x1, y1), (x2, y2)
            clipped = _clip(a, b, bounds, margin + width / 2)
            if not clipped:
                continue
            shape = geom.capsule(*clipped[0], *clipped[1], width)
            if not comp and not raw.get("in_polygon"):
                ends[len(items)] = (a, b)
        elif kind == "region":
            if raw.get("copper") is False:
                continue
            rings = [raw["pts"], *(raw.get("holes") or [])]
            if any(len(r) < 3 or any(len(p) != 2 for p in r) for r in rings):
                unsupported["region_contour"] += 1
                continue
            shape = geom.polygon(map(_pt, rings[0]), [map(_pt, r) for r in rings[1:]])
        elif kind == "fill":
            x1, y1, x2, y2, rotation = raw["v"]
            shape = geom.pad_shape(_m(x1 + x2) / 2, _m(y1 + y2) / 2,
                                   _m(abs(x2 - x1)), _m(abs(y2 - y1)), "rect", rotation)
        else:
            unsupported[kind] += 1
            continue
        items.append(drc.Item(kind, i, net, layer, shape, comp))
    return items, ends


def _pairs(items, boxes, reach):
    """Layer-local sweep. A board-wide pour never populates millions of cells."""
    active = []
    for i in sorted(range(len(items)), key=lambda j: (items[j].layer, boxes[j][0])):
        x0, y0, _, y1 = boxes[i]
        active = [j for j in active if items[j].layer == items[i].layer
                  and boxes[j][2] + reach >= x0]
        for j in active:
            if boxes[j][3] + reach >= y0 and boxes[j][1] <= y1 + reach:
                yield i, j
        active.append(i)


def _zoom(a, b):
    """Midpoint of shared extents (or the intervening gap), for navigation."""
    return [round((max(a[k], b[k]) + min(a[k + 2], b[k + 2])) / 2, 5) for k in (0, 1)]


def _screen(items, ends, bounds, names, clearance, min_width, limit):
    x0, y0, x1, y1 = bounds
    window = geom.pad_shape((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, "rect")
    boxes = [it.shape.bbox for it in items]
    distances = drc._Distances(items)
    target = {i for i, it in enumerate(items)
              if (not names or it.net.casefold() in names)
              and distances.gap(i, it.shape, -1, window, _EPS) <= _EPS}
    counts = dict.fromkeys(_RULES, 0)
    results = {rule: [] for rule in _RULES}
    checked = 0

    def report(rule, i, at, j=None, **values):
        counts[rule] += 1
        if len(results[rule]) >= limit:
            return
        it = items[i]
        row = dict(rule=rule, layer=it.layer, net=it.net, a=it.label, at=list(at), **values)
        if j is not None:
            row.update(other_net=items[j].net, b=items[j].label)
        results[rule].append(row)

    # Test the original endpoint centre, never an artificial window edge.
    # A branch ending on the middle of a same-net track is connected here.
    loose = {}
    for i, endpoints in ends.items():
        if i not in target:
            continue
        width = 2 * items[i].shape.r
        if width + _EPS < min_width:
            report("width", i, _zoom(boxes[i], bounds), width_mils=width, required_mils=min_width)
        if items[i].net:
            loose[i] = {p for p in endpoints if x0 <= p[0] <= x1 and y0 <= p[1] <= y1}

    for i, j in _pairs(items, boxes, clearance + _EPS):
        if i not in target and j not in target:
            continue
        if i not in target:
            i, j = j, i
        a, b = items[i], items[j]
        if a.net.casefold() == b.net.casefold():
            for end, other in ((i, j), (j, i)):
                for p in tuple(loose.get(end, ())):
                    if distances.gap(other, items[other].shape, -1, geom.circle(*p, 0), _EPS) <= _EPS:
                        loose[end].remove(p)
            continue
        if a.kind in ("region", "fill") and b.kind in ("region", "fill"):
            continue
        checked += 1
        gap = distances.gap(i, a.shape, j, b.shape, clearance + _EPS)
        if gap <= _EPS or gap + _GAP_TOLERANCE < clearance:
            rule = "short" if gap <= _EPS and a.net and b.net else "clearance"
            report(rule, i, _zoom(boxes[i], boxes[j]), j,
                   gap_mils=round(gap, 7), required_mils=clearance)

    for i, points in loose.items():
        for p in sorted(points):
            report("dangling", i, p)
    findings = [row for rule in _RULES for row in results[rule]][:limit]
    # "width" and "clearance" are converted as lengths by the MCP unit layer.
    # Counts must survive a metric session unchanged.
    summary = dict(short=counts["short"], clearance_count=counts["clearance"],
                   width_count=counts["width"], dangling=counts["dangling"],
                   total=sum(counts.values()), shown=len(findings),
                   checked_pairs=checked, target_shapes=len(target), shapes=len(items))
    seen = {items[i].net.casefold() for i in target}
    return summary, findings, [n for k, n in names.items() if k not in seen]


async def check_window(bridge: Any, *, expect_file: str, bounds: list[float],
                      clearance: float, min_width: float, nets: Optional[list[str]] = None,
                      limit: int = 100) -> dict:
    """Local geometry screen in absolute mils, with all neighboring nets included."""
    if not bounds or not all(math.isfinite(x) and x >= 0 for x in (clearance, min_width)):
        raise ValueError("Supply bounds and finite nonnegative clearance and min_width")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    names = _names(nets, "nets")
    margin = clearance + 0.0001  # one raw coordinate for inclusive contacts
    _box(bounds, margin)
    pads = await _window(bridge, expect_file, "pads", bounds, margin)
    copper = await _window(bridge, expect_file, "copper", bounds, margin)
    unsupported = Counter()
    try:
        items, ends = _shapes(pads, copper, bounds, margin, unsupported)
        summary, findings, unseen = _screen(items, ends, bounds, names, clearance, min_width, limit)
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Malformed scoped geometry, local check aborted") from exc
    summary.update(pads_read=len(pads), copper_read=len(copper),
                   unknown_bounds=sum(r["bounds"] is None for rows in (pads, copper) for r in rows))
    return {
        "ok": True, "partial": True, "file": expect_file, "bounds": bounds,
        "clearance_mils": clearance, "min_width_mils": min_width,
        "summary": summary, "findings": findings, "truncated": summary["total"] > limit,
        "unsupported": dict(unsupported), "unseen_nets": unseen,
        "limitations": [
            "Local screen only. No Altium rule scopes, net ties, planes, mask, holes or board edges.",
            "Pairs are counted per signal layer with a track, pad or via. "
            "Polygon outlines are not copper. Widths and loose ends cover free straight tracks.",
            "Dangling means no same-net copper at the endpoint centre. "
            "No end-to-end connectivity test. Unsupported shapes may hide gaps or joins.",
            "Coordinates are zoom hints. Gaps can include adjacent copper just outside the window. "
            "Pages are separate reads. Keep the board unchanged during the check.",
        ],
    }
