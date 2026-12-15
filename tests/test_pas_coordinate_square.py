# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""No Pascal function squares a raw coordinate difference.

DelphiScript ignores Var types: ``DX := Track.X2 - Track.X1`` leaves DX an
Integer however DX is declared, and ``DX * DX`` wraps past 46341 coords (a
track 4.6 mil long). rows_read reported a wrong length for 3433 of 3565
tracks on a board this way. The difference must be taken of reals
(``Track.X2 * 1.0 - Track.X1 * 1.0``) or of converted values (CoordToMilsF).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.test_delphiscript_lint import (
    _iter_lines_outside_comments,
    _live_pas_files,
    _strip_string_literals,
)

_ROUTINE = re.compile(r"^\s*(Function|Procedure)\s+\w+", re.IGNORECASE)
_COORD = r"\w+\.(?:[XY][12]|[XY]Location|[XY]|CenterX|CenterY)"
# V := A.X2 - B.X1;  (nothing else on the right: no * 1.0, no conversion)
_RAW_DIFF = re.compile(rf"\b(\w+)\s*:=\s*{_COORD}\s*-\s*{_COORD}\s*;", re.IGNORECASE)


def raw_squares(src: str) -> list[tuple[int, str]]:
    """(line, variable) for each variable given a raw coordinate difference
    and then multiplied by itself in the same routine."""
    code = _strip_string_literals(src)
    hits: list[tuple[int, str]] = []
    raw: dict[str, int] = {}
    for lineno, line in _iter_lines_outside_comments(code):
        if _ROUTINE.match(line):
            raw = {}
        for m in _RAW_DIFF.finditer(line):
            raw[m.group(1).lower()] = lineno
        for var, at in list(raw.items()):
            if re.search(rf"\b{var}\s*\*\s*{var}\b", line, re.IGNORECASE):
                hits.append((at, var))
                del raw[var]
    return hits


def test_the_detector_sees_the_old_track_length():
    old = (
        "Function RowsTrackLength(Track : IPCB_Track) : Double;\n"
        "Var\n    DX, DY : Double;\nBegin\n"
        "    DX := Track.X2 - Track.X1;\n"
        "    DY := Track.Y2 - Track.Y1;\n"
        "    Result := Sqrt(DX * DX + DY * DY);\nEnd;\n"
    )
    assert raw_squares(old) == [(5, "dx"), (6, "dy")]


def test_the_detector_passes_reals_and_unsquared_differences():
    fixed = (
        "Function RowsTrackLength(Track : IPCB_Track) : Double;\nBegin\n"
        "    DX := Track.X2 * 1.0 - Track.X1 * 1.0;\n"
        "    Result := Sqrt(DX * DX);\nEnd;\n"
        "Procedure Box;\nBegin\n"
        "    Width := BBox.X2 - BBox.X1;\n"
        "    NewW := Width;\nEnd;\n"
    )
    assert raw_squares(fixed) == []


@pytest.mark.parametrize("pas_file", _live_pas_files(), ids=lambda p: p.name)
def test_no_raw_coordinate_difference_is_squared(pas_file: Path):
    hits = raw_squares(pas_file.read_text(encoding="utf-8", errors="replace"))
    assert not hits, (
        f"{pas_file.name}: " + ", ".join(f"line {n} ({v})" for n, v in hits)
        + ": take the difference of reals (A.X2 * 1.0 - A.X1 * 1.0) before squaring"
    )
