# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB_CheckPlacementCollision must not Continue out of a Try..Except block.

On AD 26.1.1.7, advancing `Other := Iterator.NextPCBObject` and calling
`Continue` inside `Try ... Except End;` for a cross-side component exited the
Try block without continuing the While loop. When the last component on the
board sat on the opposite side, `Other` became Nil and fell through to
`BBoxOther := Other.BoundingRectangle`, raising `Undeclared identifier:
BoundingRectangle` and halting the polling loop.
"""
from __future__ import annotations

import re

from tests.test_handlers_verify_their_outcome import _body, _decommented, _src


def test_check_placement_collision_has_no_continue_in_loop_and_advances_once():
    body = _decommented(_body(_src("PCB.pas"), "PCB_CheckPlacementCollision"))
    assert "Continue;" not in body
    assert body.count("Iterator.NextPCBObject") == 1
    assert re.search(
        r"If\s+\(OtherDes\s*<>\s*DesStr\)\s+And\s+\(OtherLayer\s*=\s*TargetLayer\)\s+Then",
        body,
    )
    assert body.index("OtherLayer := LayerDisplayName(Other.Layer)") < body.index(
        "Other.BoundingRectangle"
    )
