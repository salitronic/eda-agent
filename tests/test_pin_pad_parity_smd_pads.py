# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""Surface-mount pads that Altium reads as Plated = False (issue #484).

Altium stores Plated = False on many SMD pads, so the parity check used to
count every pad of a SOT-223 as a mounting hole and refuse the link. The
library pad read now says what the pad is (``IPCB_Pad.IsSurfaceMount``),
and only an unplated pad that is not surface mount is left out.
"""
from __future__ import annotations

from pathlib import Path

from eda_agent.design.pin_pad_parity import pin_pad_parity
from tests.pascal_source import load

_LIBRARY = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Library.pas"


def _pins(*numbers):
    return [{"designator": n, "display_mode": 0} for n in numbers]


def test_surface_pads_read_as_unplated_still_carry_a_net():
    # A SOT-223 as the library pad read reports it.
    pads = [{"name": n, "plated": False, "smd": True, "hole_mm": 0, "layer": "top"}
            for n in ("1", "2", "3", "4")]
    found = pin_pad_parity(_pins("1", "2", "3", "4"), pads)
    assert found["ok"] and found["pads"] == 4 and found["ignored_pads"] == 0


def test_an_unplated_pad_that_is_not_surface_mount_is_a_mounting_hole():
    pads = [{"name": n, "plated": True, "smd": True} for n in ("1", "2")]
    pads.append({"name": "MH", "plated": False, "smd": False, "hole_mm": 3.2})
    found = pin_pad_parity(_pins("1", "2"), pads)
    assert found["ok"] and found["ignored_pads"] == 1


def test_a_read_without_the_flag_goes_by_plated_alone():
    # An older bridge, or a pad whose flag could not be read (smd null).
    pads = [{"name": "1", "plated": True}, {"name": "MH", "plated": False},
            {"name": "MH2", "plated": False, "smd": None}]
    found = pin_pad_parity(_pins("1"), pads)
    assert found["ok"] and found["ignored_pads"] == 2


def test_the_library_pad_read_reports_whether_a_pad_is_surface_mount():
    body = load(_LIBRARY)["Lib_GetPadGeometry"]
    assert "',\"smd\":' + BoolToJsonStr(Pad.IsSurfaceMount)" in body
