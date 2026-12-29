# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A list of items counts an item that was refused, or did nothing, as failed.

The summary knew ``ok``/``success`` false and ``placed 0, failed 1`` only.
Many tools refuse with ``{"error": ...}`` or count under another name, so
pcb_move_components with two items that moved nothing answered
``succeeded 2, failed 0`` over items that said otherwise.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import bulk


@pytest.mark.parametrize("reply", [
    {"error": "No valid moves provided", "moves_applied": 0},
    {"error": "NO_COMPONENTS", "reason": "none"},
    {"moves_applied": 0, "failed": 1},
    {"applied": 0, "failed": 2, "items": []},
    {"added": 0, "failed": 1},
    {"updated": 0, "created": 0, "failed": 1},
    {"renamed": 0, "failed": 2},
    {"pads_bound": 0, "failed": 3},
    {"tracks": 0, "arcs": 0, "vias": 0, "failed": 2},
    {"applied": 0, "created": 0, "failed": [{"designator": "1"}]},
])
def test_a_refusal_or_nothing_done_is_a_failure(reply):
    assert bulk._failed(reply)


@pytest.mark.parametrize("reply", [
    {"moved": 3, "error": ""},
    {"tables": 2, "error": None},
    {"moves_applied": 2, "failed": 1},
    {"updated": 0, "created": 1, "failed": 1},
    {"changed": 0, "unchanged": 4, "failed": 1},
    {"moves_applied": 0, "failed": 0},
    {"failed": 1},
    {"applied": 1, "failed": [{"designator": "1"}]},
    {"updated": 0, "would_update": 9, "failed": 1},
])
def test_work_done_or_no_error_is_not(reply):
    assert not bulk._failed(reply)


def test_the_summary_agrees_with_its_items():
    replies = iter([{"error": "No valid moves provided", "moves_applied": 0},
                    {"moves_applied": 0, "failed": 1},
                    {"moves_applied": 1, "failed": 0}])

    async def move(x: int = 0) -> dict:
        """Move."""
        return next(replies)

    # A kicad_ name runs its items one after another, so no bridge is needed.
    out = asyncio.run(bulk.with_items(move, "kicad_move_things")(
        items=[{"x": 1}, {"x": 2}, {"x": 3}]))
    assert (out["count"], out["succeeded"], out["failed"]) == (3, 1, 2)
