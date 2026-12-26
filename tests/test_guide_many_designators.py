# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Moving hundreds of designators to given positions has one quick route,
rows_read and rows_write, and tool_guide must name it first."""

from __future__ import annotations

import pytest

from eda_agent.tools.guidance import guidance_for


@pytest.mark.parametrize("task", [
    "move 375 designators to different positions on the board",
    "place silkscreen designators at given coordinates in bulk",
    "move many silkscreen designators to given x and y",
])
def test_the_bulk_route_comes_first(task):
    first = guidance_for(task, "board", "altium")["recipes"][0]
    assert "rows_write" in first["use"], first["task"]


def test_resetting_the_automatic_position_keeps_its_own_recipe():
    first = guidance_for("reset designator autoposition", "board",
                         "altium")["recipes"][0]
    assert "pcb_auto_position_text" in first["use"]
