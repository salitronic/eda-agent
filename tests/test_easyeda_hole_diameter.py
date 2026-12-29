# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EasyEDA HOLE records store a radius, not a diameter.

In EasyEDA's footprint format, ``HOLE~cx~cy~radius~id~locked`` records
the hole RADIUS in field 3 (in 10-mil canvas units), matching the radius
convention of ``PAD``'s ``holeRadius`` field. Reading field 3 directly as
``EeHole.diameter`` halved every non-plated locating/mounting hole in
both Altium plans and KiCad footprints (e.g. a 1.20 mm RJ45 locating
hole ``r=2.3622`` became 24 mil / 0.61 mm, and a 0.70 mm Type-C locating
hole ``r=1.378`` became 14 mil / 0.36 mm).
"""

from __future__ import annotations

import re

import pytest

from eda_agent.libimport.easyeda import (
    build_altium_plan,
    footprint_to_kicad_mod,
    parse_component,
)
from eda_agent.libimport.easyeda.shapes import parse_footprint_shapes


def _component_with_hole(hole_record: str) -> dict:
    return {
        "result": {
            "code": "C7205136",
            "packageDetail": {
                "title": "TEST_HOLE_FP",
                "dataStr": {
                    "head": {"x": 4000, "y": 3000},
                    "shape": [
                        "PAD~RECT~4000~2990~6~6~1~~1~0~~0~gge1~0~~Y",
                        hole_record,
                    ],
                },
            },
        }
    }


def test_hole_record_doubles_easyeda_radius_to_diameter():
    # Real EasyEDA HOLE record from LCSC C7205136 (RJ-053-1):
    # radius = 2.3622 * 10 mil = 23.622 mil = 0.60 mm -> diameter = 1.20 mm.
    [hole] = parse_footprint_shapes("HOLE~3974.803~3010~2.3622~gge430~0")
    assert hole.kind == "hole"
    assert hole.diameter == pytest.approx(4.7244)


@pytest.mark.parametrize(
    ("hole_record", "expected_mils", "expected_mm"),
    [
        # LCSC C7205136 (RJ-053-1): 1.20 mm locating hole (r = 0.60 mm)
        ("HOLE~3974.803~3010~2.3622~gge430~0", 47.244, 1.20),
        # LCSC C2765186 (TYPE-C 16PIN 2MD(073)): 0.70 mm locating hole (r = 0.35 mm)
        ("HOLE~3999.449~3004.213~1.378~gge152~0", 27.56, 0.70),
    ],
)
def test_parse_component_emits_full_hole_diameter_in_altium_and_kicad(
    hole_record: str, expected_mils: float, expected_mm: float
):
    comp = parse_component(_component_with_hole(hole_record))
    holes = [s for s in comp.footprint.shapes if s.kind == "hole"]
    assert len(holes) == 1
    assert holes[0].diameter == pytest.approx(expected_mils, abs=1e-3)

    plan_mil = build_altium_plan(comp, "T.SchLib", "T.PcbLib")
    [pad_step] = [
        st for st in plan_mil["steps"] if st["tool"] == "lib_add_footprint_pads"
    ]
    [npth] = [p for p in pad_step["args"]["pads"] if p.get("plated") is False]
    assert npth["designator"] == ""
    assert npth["hole_size"] == round(expected_mils)
    assert npth["x_size"] == round(expected_mils)
    assert npth["y_size"] == round(expected_mils)

    plan_exact = build_altium_plan(comp, "T.SchLib", "T.PcbLib", exact=True)
    [pad_step_exact] = [
        st for st in plan_exact["steps"] if st["tool"] == "lib_add_footprint_pads"
    ]
    [npth_exact] = [
        p for p in pad_step_exact["args"]["pads"] if p.get("plated") is False
    ]
    assert npth_exact["hole_size"] == pytest.approx(expected_mm, abs=1e-3)

    mod = footprint_to_kicad_mod(comp)
    m = re.search(
        r'\(pad "" np_thru_hole circle \(at [^)]+\) \(size ([0-9.]+) ([0-9.]+)\) \(drill ([0-9.]+)\)',
        mod,
    )
    assert m is not None, mod
    assert float(m.group(1)) == pytest.approx(expected_mm, abs=1e-3)
    assert float(m.group(2)) == pytest.approx(expected_mm, abs=1e-3)
    assert float(m.group(3)) == pytest.approx(expected_mm, abs=1e-3)
