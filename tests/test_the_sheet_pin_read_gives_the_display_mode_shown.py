# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""generic.get_sch_doc_pins gives the pins of the display mode a part shows.

SEEN on AD 23.3.1 with a capacitor symbol drawn two ways: the sheet read gave
every pin twice, so sch_draw_template listed C101.1 twice in its net and put
a junction where one pin meets one wire. Altium's compiled nets were right.
The library read already skipped the other modes, so the preview was too.
"""
from __future__ import annotations

from pathlib import Path

from tests.pascal_source import load

_ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _body() -> str:
    return load(_ALTIUM / "Generic.pas", minimum=40)["Gen_GetSchDocPins"]


def test_a_pin_of_another_mode_is_left_out():
    body = _body()
    assert "ShownMode := Comp.DisplayMode" in body
    assert "PinMode := Pin.OwnerPartDisplayMode" in body
    assert ("If ((Owner = 0) Or (Owner = PartId)) And (PinMode = ShownMode) Then"
            in body)


def test_a_mode_that_cannot_be_read_keeps_the_pin():
    body = _body()
    assert body.index("PinMode := ShownMode;") < body.index("Pin.OwnerPartDisplayMode")
    assert "Except PinMode := ShownMode; End;" in body


def test_the_mode_is_read_for_each_part_before_its_pins():
    body = _body()
    assert (body.index("ShownMode := 0;") < body.index("Comp.DisplayMode")
            < body.index("PinIter := Comp.SchIterator_Create"))
