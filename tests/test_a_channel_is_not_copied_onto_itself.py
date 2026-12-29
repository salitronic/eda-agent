# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_replicate_layout refuses a copy that would land on its source.

Its docstring advised pcb_copy_component_placement first, which puts each
destination part exactly on its source. The transform is then zero: every
part fits it, no congruence warning is given, and the routing is copied onto
the source routing with the other channel's nets.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import pcb


class _Board:
    def __init__(self, parts):
        self.parts = [{"designator": d, "x": x, "y": y, "rotation": r}
                      for d, x, y, r in parts]
        self.writes = []

    async def send_command_async(self, command, params, **kwargs):
        if command == "pcb.get_components":
            return {"components": self.parts}
        self.writes.append((command, params))
        return {"copied": 4, "congruence_warnings": 0}


@pytest.fixture
def replicate(monkeypatch):
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())

    def run(parts, mapping, **kwargs):
        board = _Board(parts)
        monkeypatch.setattr(pcb, "get_bridge", lambda: board)
        return asyncio.run(captured["pcb_replicate_layout"](mapping, **kwargs)), board
    return run


@pytest.mark.parametrize("move", [False, True])
def test_a_destination_on_its_source_is_refused_before_anything_is_written(replicate, move):
    got, board = replicate([("R1", 100, 200, 0), ("R11", 100, 200, 360)],
                           {"R1": "R11"}, move_components=move)
    assert got["error"] == "ZERO_TRANSFORM" and got["copied"] == 0
    assert "R11" in got["reason"] and board.writes == []


@pytest.mark.parametrize("there", [(100, 700, 0), (100, 200, 90)])
def test_a_moved_or_turned_destination_is_copied(replicate, there):
    got, board = replicate([("R1", 100, 200, 0), ("R11", *there)], {"R1": "R11"},
                           move_components=True)
    assert got["copied"] == 4 and "pairs_not_found" not in got
    assert board.writes == [("pcb.replicate_layout",
                             {"mapping": "R1=R11", "move_components": "true"})]


def test_a_pair_that_is_not_on_the_board_is_named(replicate):
    got, _ = replicate([("R1", 0, 0, 0), ("R11", 0, 500, 0), ("C1", 50, 0, 0)],
                       {"R1": "R11", "C1": "C11"})
    assert got["copied"] == 4 and got["pairs_not_found"] == ["C1=C11"]
