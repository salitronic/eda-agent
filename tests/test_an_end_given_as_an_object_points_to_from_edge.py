# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""An end of a drawing dimension written as an object is sent to
from_edge / to_edge.

A dimension to a land's edge was written ``{"from": "1", "to": {"pad":
"7", "edge": "right"}, ...}``, after the ``{pad, edge}`` form of an
outline edge. The object was read as a pad's name, and the check answered
"no pad named {'PAD': '7', 'EDGE': 'RIGHT'} in the footprint", which names
neither the mistake nor the argument that says it: ``to_edge``.
"""
from __future__ import annotations

import pytest

from eda_agent.design.landpattern.drawing_dims import read_dims
from eda_agent.design.landpattern.spec import SpecError


@pytest.mark.parametrize("name", ["from", "to"])
def test_an_object_as_an_end_is_refused_with_the_edge_argument(name):
    dim = {"from": "1", "to": "7", "mm": 5.0, "axis": "x",
           name: {"pad": "7", "edge": "right"}}
    with pytest.raises(SpecError) as refused:
        read_dims([dim])
    said = str(refused.value)
    assert f"{name}_edge" in said and "centre, near or far" in said
    assert "pad number or ORIGIN" in said


def test_a_list_as_an_end_is_refused_the_same_way():
    with pytest.raises(SpecError, match="to_edge"):
        read_dims([{"from": "1", "to": ["7", "far"], "mm": 5.0, "axis": "x"}])


def test_the_working_forms_are_unchanged():
    dims = read_dims([
        {"from": "1", "to": "7", "mm": 5.0, "axis": "x", "between": "centres"},
        {"from": "ORIGIN", "to": 7, "mm": 2.5, "axis": "x", "to_edge": "far"},
        {"pad": "1", "mm": 0.6, "axis": "y"},
    ])
    assert [d.kind for d in dims] == ["centres", "edges", "size"]
    assert dims[1].end == "7" and dims[1].end_edge == "far"
