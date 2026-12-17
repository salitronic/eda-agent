# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""lib_add_symbol_polygon takes the vertices obj_query returns.

obj_query reads a polygon's Vertices as "100,-100;100,100;300,0" and
obj_modify takes the same text. Here it was refused with "At least 3
vertices are required", three having been given. The unit conversion
splits it the same way: left as it was, an mm session's numbers would
have been drawn as mils.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent import lengths
from eda_agent.tools import library as lib

TOOL = "lib_add_symbol_polygon"


@pytest.fixture
def add(monkeypatch):
    sent = []

    class _Bridge:
        async def send_command_async(self, command, params=None, **kw):
            sent.append(dict(params or {}))
            return {"success": True}

    tools = {}

    class _Capture:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    lib.register_library_tools(_Capture())
    monkeypatch.setattr(lib, "get_bridge", lambda: _Bridge())
    return lambda text, **kw: (asyncio.run(tools[TOOL](vertices=text, **kw)),
                               sent[-1]["vertices"])[1]


def test_both_forms_send_the_same(add):
    flat = add("100,-75,100,75,200,0")
    assert flat == "100,-75,100,75,200,0"
    assert add("100,-75;100,75;200,0") == flat
    assert add(" 100,-75; 100,75; 200,0; ") == flat


def test_the_grid_snaps_both(add):
    assert add("101,-74;99,76;201,0") == "100,-75,100,75,200,0"
    assert add("100,-80;100,80;200,0", grid=0) == "100,-80,100,80,200,0"


def test_two_vertices_are_still_left_for_the_script_to_refuse(add):
    assert add("0,0;100,0") == "0,0,100,0"


def test_lengths_are_converted_in_both_forms():
    names = ["vertices", "grid"]
    flat = lengths.args_in(TOOL, {"vertices": "2.54,0,0,2.54,5.08,0"}, "mm", names)
    pairs = lengths.args_in(TOOL, {"vertices": "2.54,0;0,2.54;5.08,0"}, "mm", names)
    assert flat["vertices"] == "100,0,0,100,200,0"
    assert pairs["vertices"] == "100,0;0,100;200,0"


def test_text_that_is_neither_is_left_alone():
    got = lengths.args_in(TOOL, {"vertices": "2.54,0;a,b"}, "mm", ["vertices"])
    assert got["vertices"] == "2.54,0;a,b"
