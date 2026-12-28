# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Opt-in library zero for Altium authoring, independent of placement exports."""
from __future__ import annotations

import math
import os
from copy import deepcopy
from dataclasses import replace

from .landpattern.model import Arc, Circle, Line, Polygon, Text


def options(assembly):
    """An explicit call wins over the server's default, including 'off'."""
    if assembly is None:
        default = os.getenv("EDA_AGENT_FOOTPRINT_POLICY", "").strip()
        if not default:
            return None
        assembly = {"policy": default}
    if not isinstance(assembly, dict):
        raise ValueError("assembly must be an object")
    extra = set(assembly) - {"policy", "role", "pins"}
    if extra:
        raise ValueError(f"unknown assembly keys: {sorted(extra)}")
    policy = assembly.get("policy", "lower_left")
    if policy == "off":
        return None
    if policy != "lower_left":
        raise ValueError("assembly policy must be lower_left or off")
    if assembly.get("role", "auto") not in ("auto", "ic", "diode"):
        raise ValueError("assembly role must be auto, ic or diode")
    return assembly


def _turn(x, y, angle):
    # Exact quarter turns, including for offsets and asymmetric courtyards.
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[angle]


def _polarity(pins):
    if (str(pins.get("1", "")).strip().upper() not in ("K", "CATHODE")
            or str(pins.get("2", "")).strip().upper() not in ("A", "ANODE")):
        raise ValueError("diode requires symbol 1=K (cathode), 2=A (anode). "
                         "Check the drawing and symbol together. No renumbering.")


def decide(config, family, pads, imported_pins=None):
    """Pads are (designator, x, y) in the top view, in any one length unit."""
    role = config.get("role", "auto")
    if role == "auto":
        if family in ("soic", "son", "qfn", "qfp", "quad") or (
                family == "dual" and len(pads) >= 8 and len(pads) % 2 == 0):
            role = "ic"
        elif family == "sod":
            role = "diode"
        elif imported_pins and len(imported_pins) == 2:
            names = {str(v).strip().upper() for v in imported_pins.values()}
            if names & {"A", "ANODE"} and names & {"K", "CATHODE"}:
                role = "diode"
    review = []
    report = {"policy": "lower_left", "role": role, "rotation_ccw": 0,
              "review": review}
    numbers = {str(n) for n, x, y in pads if n}
    if not numbers and role == "auto" and not imported_pins and "pins" not in config:
        review.append("No numbered copper pads. Verify the footprint manually.")
        return report
    if not numbers:
        raise ValueError("no numbered copper pads for the assembly check")
    for pins in (config.get("pins"), imported_pins):
        if pins is None:
            continue
        if not isinstance(pins, dict) or set(pins) != numbers:
            raise ValueError("symbol pin numbers must match numbered copper pads "
                             "including any exposed pad")
        if role == "diode":
            _polarity(pins)
    if imported_pins is None and config.get("pins") is None:
        if role == "diode":
            raise ValueError('confirm diode symbol with assembly.pins {"1":"K","2":"A"}')
        review.append("No symbol supplied. Verify pin mapping including exposed pads.")
    if role == "auto":
        review.append(f"Review {family} orientation and polarity. No rotation inferred.")
        return report
    first = [(x, y) for n, x, y in pads if str(n) == "1"]
    if len(first) != 1 or not all(math.isfinite(v) for _, x, y in pads for v in (x, y)):
        raise ValueError("need one unambiguous pad 1 and finite coordinates")
    x, y = first[0]
    if role == "diode":
        if numbers != {"1", "2"} or len(pads) != 2:
            raise ValueError("diode needs exactly two pads numbered 1 and 2")
        x2, y2 = next((a, b) for n, a, b in pads if str(n) == "2")
        x, y = x - x2, y - y2
        if (abs(x) < 1e-8) == (abs(y) < 1e-8):
            raise ValueError("diode pads must form a horizontal or vertical pair")
    else:
        # Imported footprints can be anchored at pin 1. Find the corner
        # relative to the pad array but turn around the library origin.
        xs, ys = zip(*[(a, b) for n, a, b in pads if n])
        x -= (min(xs) + max(xs)) / 2
        y -= (min(ys) + max(ys)) / 2
        if abs(x) < 1e-8 or abs(y) < 1e-8:
            raise ValueError("pad 1 is on a centre line, review the IC orientation")
    for angle in (0, 90, 180, 270):
        a, b = _turn(x, y, angle)
        if a < -1e-8 and (abs(b) < 1e-8 if role == "diode" else b < -1e-8):
            report["rotation_ccw"] = angle
            return report
    raise ValueError("ambiguous pad 1 orientation")


def _track(t, angle):
    x1, y1 = _turn(t["x1"], t["y1"], angle)
    x2, y2 = _turn(t["x2"], t["y2"], angle)
    return dict(t, x1=x1, y1=y1, x2=x2, y2=y2)


def standard(geom, family, config, exposed_pad):
    report = decide(config, family, [(p["designator"], p["x"], p["y"])
                                     for p in geom.pads])
    if exposed_pad:
        raise ValueError("use lib_create_footprint_from_package for an exposed "
                         "pad with checked paste windows")
    report["review"].append("Check rule-driven mask and paste openings on the board.")
    if report["role"] == "diode" and (family != "chip" or not geom.silk_tracks):
        raise ValueError("use chip with silk enabled for a two-pad diode")
    if not geom.silk_tracks:
        report["review"].append("No silk. Verify the assembly polarity mark.")
    angle = report["rotation_ccw"]
    if not angle:
        return geom, report
    pads = []
    for pad in geom.pads:
        x, y = _turn(pad["x"], pad["y"], angle)
        w, h = pad["x_size"], pad["y_size"]
        if angle % 180:
            w, h = h, w
        pads.append(dict(pad, x=x, y=y, x_size=w, y_size=h))
    w, h = geom.width_mils, geom.height_mils
    if angle % 180:
        w, h = h, w
    return replace(geom, pads=tuple(pads), width_mils=w, height_mils=h,
                   silk_tracks=tuple(_track(t, angle) for t in geom.silk_tracks),
                   courtyard_tracks=tuple(_track(t, angle) for t in geom.courtyard_tracks)), report


def _openings(p):
    def check(label, expansion):
        if not math.isfinite(expansion) or min(p.width, p.height) + 2 * expansion <= 0:
            raise ValueError(f"pad {p.number}: invalid {label} opening")

    check("mask", p.mask_expansion)
    if p.role == "thermal" and not p.paste_apertures:
        raise ValueError(f"exposed pad {p.number} has no paste windows")
    if not p.paste_apertures:
        if p.kind == "smd" and p.paste:
            check("paste", p.paste_expansion)
        return
    if p.rotation % 90:
        raise ValueError("check angled paste windows manually")
    x0, y0, x1, y1 = p.bbox()
    windows = []
    for a in p.paste_apertures:
        left, right = a.x - a.width / 2, a.x + a.width / 2
        bottom, top = a.y - a.height / 2, a.y + a.height / 2
        if not (x0 - 1e-6 <= left < right <= x1 + 1e-6
                and y0 - 1e-6 <= bottom < top <= y1 + 1e-6):
            raise ValueError(f"pad {p.number}: invalid or out-of-bounds paste window")
        if any(left < r and right > l and bottom < t and top > b
               for l, b, r, t in windows):
            raise ValueError(f"pad {p.number}: overlapping paste windows")
        windows.append((left, bottom, right, top))


def package(model, config):
    report = decide(config, model.family, [(p.number, p.x, p.y) for p in model.pads])
    for p in model.pads:
        if p.kind == "smd":
            _openings(p)
    if any(not p.mask_expansion for p in model.pads):
        report["review"].append("Verify rule-driven solder mask openings on the board.")
    if report["role"] != "auto":
        first = model.pad("1")
        if model.pin1 != (first.x, first.y):
            raise ValueError("package pin 1 marker conflicts with pad 1")
        if not any(isinstance(g, Circle) and g.filled for g in model.layer("silk")):
            if report["role"] == "diode":
                raise ValueError("no cathode dot. Check space and set polarized=true")
            report["review"].append("No silk dot. Verify the pin 1 mark.")
    angle = report["rotation_ccw"]
    if not angle:
        return model, report
    # Keep the original in the drawing frame for STEP generation. The
    # assembly reference is re-centred upright by the Altium emitter.
    turned = deepcopy(model)
    for p in turned.pads:
        p.x, p.y = _turn(p.x, p.y, angle)
        p.rotation = (p.rotation + angle) % 360
        for a in p.paste_apertures:
            a.x, a.y = _turn(a.x, a.y, angle)
            if angle % 180:
                a.width, a.height = a.height, a.width
    for g in [*turned.graphics, turned.courtyard, turned.ref]:
        if isinstance(g, Line):
            g.x1, g.y1 = _turn(g.x1, g.y1, angle)
            g.x2, g.y2 = _turn(g.x2, g.y2, angle)
        elif isinstance(g, Polygon):
            g.points = [_turn(x, y, angle) for x, y in g.points]
        elif isinstance(g, (Arc, Circle, Text)):
            g.x, g.y = _turn(g.x, g.y, angle)
            if isinstance(g, Arc):
                g.start = (g.start + angle) % 360
        else:
            raise ValueError("unsupported footprint graphic")
    b = turned.body
    x, y = _turn(b.x0, b.y0, angle)
    u, v = _turn(b.x1, b.y1, angle)
    b.x0, b.y0, b.x1, b.y1 = min(x, u), min(y, v), max(x, u), max(y, v)
    turned.pin1 = _turn(*model.pin1, angle)
    return turned, report


def import_plan(plan, library_path, assembly):
    """Plan a native whole-footprint turn after art and STEP, before linking."""
    config = options(assembly)
    if config is None or not plan["summary"]["footprint"]:
        return
    pins, pads = {}, []
    steps = plan["steps"]
    for step in steps:
        args = step["args"]
        if step["tool"] == "lib_add_pins":
            for pin in args["pins"]:
                number = str(pin["designator"])
                if pins.setdefault(number, pin["name"]) != pin["name"]:
                    raise ValueError(f"conflicting symbol names for pin {number}")
        if step["tool"] == "lib_add_footprint_pads":
            pads.extend((p["designator"], p["x"], p["y"]) for p in args["pads"])
    report = decide(config, "import", pads, pins or None)
    report["review"].append("Verify imported markings, mask, paste and 3D alignment.")
    plan["summary"]["assembly"] = report
    plan["warnings"].extend(report["review"])
    angle = report["rotation_ccw"]
    if angle:
        create = next(i for i, step in enumerate(steps)
                      if step["tool"] == "lib_create_footprint")
        index = next((i for i in range(create + 1, len(steps))
                      if steps[i]["tool"] in ("app_set_active_document",
                                              "lib_link_footprint")), len(steps))
        steps.insert(index, {"tool": "lib_rotate_footprint", "args": {
            "library_path": library_path, "footprint": plan["summary"]["footprint"],
            "angle": angle, "save": False}})
        plan["summary"]["step_count"] = len(steps)
        plan["warnings"].append("Stop before linking if any primitives were not "
                                "turned or the rotation reports mismatches.")
