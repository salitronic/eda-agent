# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A board update says which net classes it removed.

Five net classes made on the board with pcb_create_net_class were deleted
by the next proj_sync_pcb: the change order removes a class the schematic
does not define. The reply said the parts were in sync and nothing about
classes, and every InNetClass rule fell back to its base rule unnoticed.
The differential pairs lost the same way were already reported; the net
classes are now read before and after and named, with a warning.
"""
from __future__ import annotations

import asyncio

from eda_agent.tools.project import _after_sync, _net_class_names


class _Bridge:
    def __init__(self, classes, fail=False):
        self.classes, self.fail, self.sent = classes, fail, []

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append((command, dict(params)))
        if command == "project.get_bom":
            return {"components": []}
        if command == "pcb.get_components":
            return {"components": []}
        if command == "pcb.get_differential_pairs":
            return {"pairs": []}
        if command == "pcb.get_net_classes":
            if self.fail:
                raise RuntimeError("no board")
            return {"net_classes": [{"name": n, "super_class": n == "All Nets"}
                                    for n in self.classes]}
        raise AssertionError(command)


def test_the_names_leave_out_altiums_own_class_and_skip_the_members():
    bridge = _Bridge(["All Nets", "PWR_HI", "ETH_MDI"])
    assert asyncio.run(_net_class_names(bridge)) == {"PWR_HI", "ETH_MDI"}
    assert bridge.sent == [("pcb.get_net_classes", {"members": "false"})]


def test_a_class_gone_after_the_update_is_named_with_a_warning():
    out = asyncio.run(_after_sync(_Bridge(["All Nets", "ETH_MDI"]), set(), (),
                                  {"PWR_HI", "SW_NODE", "ETH_MDI"}))
    assert out["net_classes_removed"] == ["PWR_HI", "SW_NODE"]
    assert "removed 2 board-only net class(es)" in out["warning"]
    assert "comparator" in out["warning"]


def test_nothing_removed_is_an_empty_list_and_no_warning():
    out = asyncio.run(_after_sync(_Bridge(["ETH_MDI"]), set(), (), {"ETH_MDI"}))
    assert out["net_classes_removed"] == [] and "warning" not in out


def test_classes_that_could_not_be_read_are_not_reported_as_removed():
    out = asyncio.run(_after_sync(_Bridge([], fail=True), set(), (), {"PWR_HI"}))
    assert "net_classes_removed" not in out and "warning" not in out
    out = asyncio.run(_after_sync(_Bridge(["X"]), set()))
    assert "net_classes_removed" not in out
    assert asyncio.run(_net_class_names(_Bridge([], fail=True))) is None
