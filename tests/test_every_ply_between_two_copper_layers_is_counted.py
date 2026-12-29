# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A dielectric of several plies is read whole.

The layer stack read fills its dielectrics from the physical stack, where
each ply is a layer of its own. Only the first ply under a copper layer was
taken, so two 4 mil plies read as 4 mil: the board came out thinner, an
impedance worked out from the reply was wrong, and a correct board did not
match its fab template.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.bridge.stackup import layer_stackup
from eda_agent.export.stackup_csv import stackup_total_thickness_mils

COPPER = ["Top Layer", "Mid-Layer 1", "Mid-Layer 2", "Bottom Layer"]


class _Bridge:
    def __init__(self, gaps):
        self.stack = []
        for name, plies in zip(COPPER, gaps + [[]]):
            self.stack.append({"kind": "copper", "name": name, "thickness_mils": 1.4})
            for height, constant, material in plies:
                self.stack.append({"kind": "dielectric", "thickness_mils": height,
                                   "constant": constant, "material": material})

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "pcb.physical_stack":
            mask = {"kind": "solder_mask", "thickness_mils": 0.4, "constant": 3.5}
            return {"layers": [mask, *self.stack, mask]}
        assert command == "pcb.get_layer_stackup"
        return {"layers": [{"name": n, "order": i, "copper_thickness_mils": 1.4,
                            "dielectric_type": "none", "dielectric_height_mils": 0,
                            "dielectric_constant": 0}
                           for i, n in enumerate(COPPER, 1)]}


def _read(*gaps):
    return asyncio.run(layer_stackup(_Bridge(list(gaps))))


CORE = [(40, 4.6, "Core")]


def test_two_plies_read_as_their_total_height():
    two = [(4, 4.2, "Prepreg"), (4, 4.2, "Prepreg")]
    got = _read(two, CORE, two)
    top, _, inner, bottom = got["layers"]
    assert top["dielectric_height_mils"] == inner["dielectric_height_mils"] == 8
    assert top["dielectric_constant"] == pytest.approx(4.2)
    assert top["dielectric_type"] == "Prepreg" and top["dielectric_plies"] == 2
    assert bottom["dielectric_height_mils"] == 0, "nothing beneath the bottom"
    assert stackup_total_thickness_mils(got) == pytest.approx(4 * 1.4 + 8 + 40 + 8)


def test_the_constant_of_unlike_plies_is_weighted_by_thickness():
    got = _read([(3, 4.0, "Prepreg A"), (1, 4.4, "Prepreg B")], CORE, CORE)
    top = got["layers"][0]
    assert top["dielectric_height_mils"] == 4
    assert top["dielectric_constant"] == pytest.approx(4.1)
    assert top["dielectric_type"] == "Prepreg A"
    assert top["dielectric_materials"] == ["Prepreg A", "Prepreg B"]


def test_a_ply_without_a_constant_leaves_the_constant_unknown():
    got = _read([(3, 4.0, "Prepreg"), (1, 0, "Prepreg")], CORE, CORE)
    top = got["layers"][0]
    assert top["dielectric_height_mils"] == 4 and top["dielectric_constant"] == 0


def test_a_single_dielectric_reads_as_before():
    core = _read(CORE, CORE, CORE)["layers"][1]
    assert (core["dielectric_height_mils"], core["dielectric_constant"],
            core["dielectric_type"]) == (40, 4.6, "Core")
    assert "dielectric_plies" not in core


def test_a_gap_of_core_and_prepreg_keeps_its_place_in_the_kicad_stack():
    from eda_agent.convert.altium_kicad.altium_side import stackup_block
    got = _read([(4, 4.2, "Prepreg")], [(40, 4.6, "Core"), (4, 4.2, "Prepreg")],
                [(4, 4.2, "Prepreg")])
    text, mm = stackup_block(got["layers"])
    assert text.count('(layer "dielectric') == 3
    assert mm == pytest.approx((4 * 1.4 + 4 + 44 + 4) * 0.0254 + 0.02, abs=0.001)


def test_a_ply_of_a_named_material_is_known_by_its_kind():
    from eda_agent.convert.altium_kicad.altium_side import stackup_block
    bridge = _Bridge([[(8, 4.2, "FR-4")], CORE, [(8, 4.2, "FR-4")]])
    for ply in bridge.stack:
        if ply["kind"] == "dielectric":
            ply["dielectric_type"] = 2 if ply["material"] == "FR-4" else 1
    text, _ = stackup_block(asyncio.run(layer_stackup(bridge))["layers"])
    assert text.count('(type "prepreg")') == 2 and text.count('(type "core")') == 1


def test_what_lies_under_the_bottom_copper_is_not_summed():
    bridge = _Bridge([CORE, CORE, CORE])
    bridge.stack += [{"kind": "dielectric", "thickness_mils": h, "constant": 3, "material": m}
                     for h, m in ((1, "Coverlay"), (10, "Stiffener"))]
    bottom = asyncio.run(layer_stackup(bridge))["layers"][-1]
    assert (bottom["dielectric_type"], bottom["dielectric_height_mils"]) == ("Coverlay", 1)
