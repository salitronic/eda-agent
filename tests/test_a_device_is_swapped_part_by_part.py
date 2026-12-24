# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Every part of a multi-part device is swapped, or none is, and a device
split between two revisions is found."""
from __future__ import annotations

import asyncio

from eda_agent.bridge.exceptions import AltiumError
from eda_agent.tools.part_swap import mixed_items, swap_every_part


class _Bridge:
    """U1 on two sheets, and U2. ``moved``: parts whose pins would move;
    ``fails``: the part whose swap Altium refuses."""

    def __init__(self, moved=(), fails=None, ids=("1", "2")):
        self.moved, self.fails, self.swapped = set(moved), fails, []
        self.rows = [
            {"_doc": "A.SchDoc", "Designator": "U1", "CurrentPartID": ids[0],
             "Location.X": "100", "Location.Y": "200"},
            {"_doc": "B.SchDoc", "Designator": "U1", "CurrentPartID": ids[1],
             "Location.X": "300", "Location.Y": "400"},
            {"_doc": "B.SchDoc", "Designator": "U2", "CurrentPartID": "1",
             "Location.X": "500", "Location.Y": "600"}]

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "project.load_project_sheets":
            return {"total_sheets": 2, "failed": []}
        if command == "generic.query_objects":
            return {"objects": self.rows}
        part = next(r["CurrentPartID"] for r in self.rows
                    if (r["_doc"], r["Location.X"], r["Location.Y"]) == (
                        params["sheet_path"], params["location_x"], params["location_y"]))
        reply = {"pins_missing": [], "pins_kept": 3,
                 "pins_moved": ["5"] if part in self.moved else []}
        if params.get("dry_run") == "true":
            return reply
        if part == self.fails:
            raise AltiumError("refused")
        self.swapped.append((params["designator"], part))
        return reply


def _swap(bridge, dry_run=False, **more):
    return asyncio.run(swap_every_part(
        bridge, {"designator": "U1", "design_item_id": "CMP-1-3", **more}, dry_run))


def test_every_part_on_every_sheet_is_swapped_and_no_other_device():
    bridge = _Bridge()
    out = _swap(bridge)
    assert out["ok"] and out["symbol_replaced"]
    assert bridge.swapped == [("U1", "1"), ("U1", "2")]
    assert [p["sheet"] for p in out["parts"]] == ["A.SchDoc", "B.SchDoc"]


def test_a_dry_run_swaps_nothing_and_says_what_would_move():
    bridge = _Bridge(moved={"2"})
    out = _swap(bridge, dry_run=True)
    assert not bridge.swapped and out["pins_would_change"] is True
    assert out["parts"][1]["pins_moved"] == ["5"]


def test_one_part_with_a_moved_pin_stops_the_whole_device():
    bridge = _Bridge(moved={"2"})
    out = _swap(bridge)
    assert out["ok"] is False and not bridge.swapped
    assert "part 2" in out["reason"]
    assert _swap(bridge, allow_pin_changes="true")["ok"] is True
    assert len(bridge.swapped) == 2


def test_a_swap_that_stops_half_way_names_what_is_left():
    out = _swap(_Bridge(fails="2"))
    assert out["ok"] is False
    assert [p["part_id"] for p in out["parts"]] == ["1"]
    assert [p["part_id"] for p in out["not_swapped"]] == ["2"]


def test_the_same_part_twice_is_two_devices_and_is_refused():
    bridge = _Bridge(ids=("1", "1"))
    out = _swap(bridge)
    assert out["ok"] is False and "annotate" in out["reason"] and not bridge.swapped


def test_a_device_on_two_revisions_is_found():
    def row(name, part, revision):
        return {"_doc": "A", "Designator": name, "CurrentPartID": part,
                "DesignItemId": "CMP-1", "RevisionGUID": revision}
    found = mixed_items([row("U1", "1", "a"), row("U1", "2", "b"), row("U2", "1", "a"),
                         row("U2", "2", "a"), row("U?", "1", "a"), row("U?", "1", "b")])
    assert [d["designator"] for d in found] == ["U1"]
    assert {i["revision_guid"] for i in found[0]["items"]} == {"a", "b"}
