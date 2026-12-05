# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A pad binding reaches every pad of the pin and the nets' own lists, and
the 3D render does not call every part model-less when it read no models."""

import re
from pathlib import Path

from eda_agent.tools.render import model_report

PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def _bind_pad_nets() -> str:
    text = PCB.read_text(encoding="utf-8")
    start = text.index("Function PCB_BindPadNets(")
    return text[start:text.index("\nFunction ", start + 1)]


def test_every_pad_of_the_pin_is_bound():
    body = _bind_pad_nets()
    loop = body[body.index("GrpIter.FirstPCBObject"):body.index("GroupIterator_Destroy")]
    assert "PadList.Add(Pad)" in loop
    assert "Break" not in loop, "the search stopped at the first pad with the name"
    assert "Bound := Bound + PadList.Count" in body


def test_the_pad_leaves_its_old_net_and_joins_the_new_one():
    body = _bind_pad_nets()
    write = body[body.index("For J := 0 To PadList.Count - 1"):]
    assert "OldNet.RemovePCBObject(PadFound)" in write
    assert "BindPrimitiveToNet(Net, PadFound)" in write
    assert not re.search(r"PadFound\.Net\s*:=", write), "Pad.Net alone skips the net's list"


def test_no_parts_mesh_says_the_check_did_not_run():
    out = model_report(None, ["U1", "R1"], ["the parts' STEP needs the models3d extra"])
    assert out["checked"] is False
    assert out["parts_without_a_model"] is None
    assert "models3d" in out["reason"]
    assert model_report(None, ["U1"], [])["reason"]
