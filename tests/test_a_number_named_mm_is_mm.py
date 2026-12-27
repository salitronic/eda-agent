# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Inside a package, a number under the key ``mm`` is mm in any session.

A package is read in the session's unit. In a mil session the ``mm`` of a
drawing_dims row was scaled with it, 1.27 mm becoming 0.03, while the bare
numbers of drawing_numbers beside it were not scaled at all, their name
reading as a count. The two could not agree in a mil session. A key that is
a unit now means it, and the printed numbers are lengths like the rest.
"""
from __future__ import annotations

import json

import pytest

from eda_agent import lengths

TOOL = "lib_create_footprint_from_package"


def _package(k):
    """One drawing, its bare numbers in the session's unit (k per mm)."""
    return {"family": "custom", "body_x": 2.54 * k,
            "custom_pads": [{"name": "1", "x": 1.27 * k, "y": 0, "w": 0.508 * k, "h": 0.254 * k}],
            "drawing_numbers": [2.54 * k, 0.508 * k, {"mm": 1.0, "not_built": "tab"}],
            "drawing_dims": [{"from": "1", "to": "2", "mm": 1.27, "axis": "x"},
                             {"pad": "1", "mm": [0.4, 0.6], "axis": "x"}]}


def _near(a, b):
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_near(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_near, a, b))
    return a == pytest.approx(b) if isinstance(a, (int, float)) else a == b


@pytest.mark.parametrize("as_text", [False, True])
def test_one_drawing_reaches_the_tool_the_same_from_either_unit(as_text):
    want = _package(1)
    for unit, k in (("mm", 1), ("mil", 1 / 0.0254)):
        given = _package(k)
        got = lengths.args_in(TOOL, {"package": json.dumps(given) if as_text else given},
                              unit, {"package"})["package"]
        got = json.loads(got) if isinstance(got, str) else got
        assert _near(got, want), unit


def test_mm_numbers_given_bare_in_a_mil_session_no_longer_agree_with_the_drawing():
    # The usual slip: a datasheet in mm typed into a mil session. Scaled all
    # alike, the drawing's own numbers agreed with a body 39 times too small.
    got = lengths.args_in(TOOL, {"package": _package(1)}, "mil", {"package"})["package"]
    assert got["body_x"] == pytest.approx(2.54 * 0.0254)
    assert got["drawing_dims"][0]["mm"] == 1.27
