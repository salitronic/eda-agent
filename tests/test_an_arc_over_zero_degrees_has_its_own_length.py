# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""An arc's length comes from its counter-clockwise sweep.

The lengths behind a differential pair's skew took Abs(end - start): an arc
from 315 to 45 degrees counted as 270 degrees, so a matched pair with such a
corner in one half read as skewed.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"
PCB = (SCRIPTS / "PCB.pas").read_text(encoding="utf-8", errors="replace")


def _sweep(start: float, end: float) -> float:
    """PcbArcSweep, its three statements read from the script."""
    body = re.search(r"Function PcbArcSweep\(.*?Begin(.*?)End;", PCB, re.S).group(1)
    first, up, down = [s.strip() for s in body.split(";") if s.strip()]
    assert first == "Result := EndAngle - StartAngle"
    assert up == "While Result <= 0 Do Result := Result + 360"
    assert down == "While Result > 360 Do Result := Result - 360"
    result = end - start
    while result <= 0:
        result += 360
    while result > 360:
        result -= 360
    return result


@pytest.mark.parametrize("start, end, sweep", [
    (0, 90, 90), (315, 45, 90), (270, 0, 90), (45, 315, 270), (0, 360, 360), (90, 90, 360)])
def test_the_sweep(start, end, sweep):
    assert _sweep(start, end) == sweep


def test_no_length_is_taken_from_the_bare_difference():
    for path in sorted(SCRIPTS.glob("*.pas")):
        if path.name == "Altium_MCP.pas":   # generated from the others
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        assert not re.search(r"Abs\(\s*\w+\.EndAngle\s*-\s*\w+\.StartAngle", text), path.name


def test_the_function_stands_before_its_uses():
    """The engine resolves a call only to what stands above it."""
    uses = [m.start() for m in re.finditer(r"PcbArcSweep\(Arc", PCB)]
    assert len(uses) == 2 and PCB.index("Function PcbArcSweep(") < min(uses)
