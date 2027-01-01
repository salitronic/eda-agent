# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tests for schematic circuit group-box helpers and sch_place_group_box tool."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from eda_agent.design.group_box import (
    build_group_box_create_ops,
    compute_group_bounds,
    extract_group_boxes,
    find_box_overlaps,
    infer_sheet_box_style,
)


def _rect(
    x1: int, y1: int, x2: int, y2: int,
    *, line_style: int = 1, line_width: int = 1, color: int = 0, is_solid: bool = False,
) -> dict[str, Any]:
    return {
        "Location.X": str(x1),
        "Location.Y": str(y1),
        "Corner.X": str(x2),
        "Corner.Y": str(y2),
        "LineStyle": str(line_style),
        "LineWidth": str(line_width),
        "Color": str(color),
        "IsSolid": "true" if is_solid else "false",
    }


def test_extract_and_infer_sheet_group_box_style() -> None:
    rects = [
        # Valid dashed group box
        _rect(1000, 4000, 6000, 6000, line_style=1, line_width=1, color=0),
        # Another dashed group box with the same style
        _rect(6500, 4000, 11000, 6000, line_style=1, line_width=1, color=0),
        # Filled rectangle (IC body) must be ignored
        _rect(2000, 4500, 3000, 5500, line_style=0, is_solid=True),
        # Tiny outline rectangle must be ignored
        _rect(2000, 2000, 2300, 2200, line_style=1, is_solid=False),
    ]
    labels = [
        {"Text": "POWER INPUT", "Location.X": "1080", "Location.Y": "5805", "FontId": "25", "Color": "0"},
        {"Text": "LDO STAGE", "Location.X": "6580", "Location.Y": "5805", "FontId": "25", "Color": "0"},
        {"Text": "D", "Location.X": "2500", "Location.Y": "4800", "FontId": "1", "Color": "0"},
    ]
    boxes = extract_group_boxes(rects, labels, sheet="power.SchDoc")
    assert len(boxes) == 2
    assert [b.title for b in boxes] == ["POWER INPUT", "LDO STAGE"]
    assert all(b.title_font_id == 25 for b in boxes)

    style = infer_sheet_box_style(boxes)
    assert style["matched_sheet"] is True
    assert style["line_style"] == 1
    assert style["line_width"] == 1
    assert style["color"] == 0
    assert style["title_font_id"] == 25


def test_infer_style_defaults_when_sheet_has_no_boxes() -> None:
    style = infer_sheet_box_style([])
    assert style["matched_sheet"] is False
    assert style["line_style"] == 1
    assert style["line_width"] == 1
    assert style["color"] == 0
    assert style["title_font_id"] == 1


def test_compute_group_bounds_encloses_attached_stubs_and_ignores_unrelated_ports() -> None:
    comps = [
        {
            "Designator.Text": "TP1",
            "BoundingRectangle.X1": "3900",
            "BoundingRectangle.Y1": "3300",
            "BoundingRectangle.X2": "4100",
            "BoundingRectangle.Y2": "3400",
            "Location.X": "3937",
            "Location.Y": "3346",
        },
        {
            "Designator.Text": "TP2",
            "BoundingRectangle.X1": "3900",
            "BoundingRectangle.Y1": "2830",
            "BoundingRectangle.X2": "4100",
            "BoundingRectangle.Y2": "2920",
            "Location.X": "3937",
            "Location.Y": "2874",
        },
    ]
    desigs = [
        {
            "Text": "TP1",
            "BoundingRectangle.X1": "4170",
            "BoundingRectangle.Y1": "3296",
            "BoundingRectangle.X2": "4380",
            "BoundingRectangle.Y2": "3396",
            "IsHidden": "false",
        },
        {
            "Text": "TP2",
            "BoundingRectangle.X1": "4170",
            "BoundingRectangle.Y1": "2824",
            "BoundingRectangle.X2": "4380",
            "BoundingRectangle.Y2": "2924",
            "IsHidden": "false",
        },
    ]
    wires = [
        {"Vertex.1.X": "3937", "Vertex.1.Y": "3346", "Vertex.2.X": "3622", "Vertex.2.Y": "3346"},
        {"Vertex.1.X": "3937", "Vertex.1.Y": "2874", "Vertex.2.X": "3622", "Vertex.2.Y": "2874"},
    ]
    ports = [
        {
            "Text": "VCC_5V",
            "Location.X": "3622",
            "Location.Y": "3346",
            "BoundingRectangle.X1": "3100",
            "BoundingRectangle.Y1": "3296",
            "BoundingRectangle.X2": "3622",
            "BoundingRectangle.Y2": "3396",
        },
        # Distant unrelated port must NOT bloat the box.
        {
            "Text": "GND",
            "Location.X": "9000",
            "Location.Y": "9000",
            "BoundingRectangle.X1": "8900",
            "BoundingRectangle.Y1": "8700",
            "BoundingRectangle.X2": "9100",
            "BoundingRectangle.Y2": "9000",
        },
    ]

    bounds, found, not_found = compute_group_bounds(
        ["TP1", "TP2", "TP99"],
        comps,
        desigs,
        wires,
        ports,
        padding_mils=200.0,
        title_headroom_mils=250.0,
        has_title=True,
    )
    assert found == ["TP1", "TP2"]
    assert not_found == ["TP99"]
    assert bounds == (2900.0, 2624.0, 4580.0, 3850.0)


def test_find_box_overlaps_and_build_ops() -> None:
    existing = extract_group_boxes(
        [_rect(1000, 1000, 4000, 3000, line_style=1)],
        [{"Text": "REGULATOR", "Location.X": "1080", "Location.Y": "2810", "FontId": "25", "Color": "0"}],
    )
    assert find_box_overlaps((5000, 1000, 7000, 3000), existing) == []
    hits = find_box_overlaps((3500, 1500, 6000, 3500), existing)
    assert len(hits) == 1
    assert hits[0]["title"] == "REGULATOR"
    assert hits[0]["overlap_mils"] == 500

    ops = build_group_box_create_ops(
        1000, 1000, 4000, 3000,
        line_style=1, line_width=1, color=0,
        title="TEST POINTS", title_font_id=25, title_color=0,
    )
    assert len(ops) == 2
    assert ops[0]["object_type"] == "eRectangle"
    assert "LineStyle=1" in ops[0]["properties"]
    assert "IsSolid=false" in ops[0]["properties"]
    assert ops[1]["object_type"] == "eLabel"
    assert "Text=TEST POINTS" in ops[1]["properties"]
    assert "FontId=25" in ops[1]["properties"]


class _FakeAsyncBridge:
    def __init__(self, by_type: dict[str, list[dict[str, Any]]]) -> None:
        self.by_type = by_type
        self.commands: list[tuple[str, dict[str, Any]]] = []

    async def send_command_async(
        self, command: str, params: dict[str, Any] | None = None, timeout: float | None = None,
    ) -> Any:
        p = dict(params or {})
        self.commands.append((command, p))
        if command == "generic.query_objects":
            return {"objects": self.by_type.get(p.get("object_type", ""), [])}
        if command == "generic.batch_create":
            ops = [s for s in str(p.get("operations", "")).split("~~") if s]
            return {"created": len(ops), "failed": 0, "total": len(ops)}
        return {"success": True}


def test_sch_place_group_box_mcp_tool_auto_sizes_and_matches_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.fastmcp import FastMCP
    import eda_agent.bridge as bridge_pkg
    from eda_agent.tools import register_backend

    fake = _FakeAsyncBridge({
        "eRectangle": [_rect(1000, 5000, 6000, 7000, line_style=1, line_width=1, color=0)],
        "eLabel": [{"Text": "EXISTING", "Location.X": "1080", "Location.Y": "6805", "FontId": "25", "Color": "0"}],
        "eSchComponent": [
            {
                "Designator.Text": "R1",
                "BoundingRectangle.X1": "2000",
                "BoundingRectangle.Y1": "2000",
                "BoundingRectangle.X2": "2400",
                "BoundingRectangle.Y2": "2300",
                "Location.X": "2200",
                "Location.Y": "2150",
            }
        ],
        "eDesignator": [
            {
                "Text": "R1",
                "BoundingRectangle.X1": "2000",
                "BoundingRectangle.Y1": "2310",
                "BoundingRectangle.X2": "2150",
                "BoundingRectangle.Y2": "2410",
                "IsHidden": "false",
            }
        ],
    })
    monkeypatch.setattr(bridge_pkg, "get_bridge", lambda: fake)
    import eda_agent.tools.generic as generic_mod
    monkeypatch.setattr(generic_mod, "get_bridge", lambda: fake)

    mcp = FastMCP("test")
    register_backend(mcp, "altium")
    res = asyncio.run(
        mcp.call_tool(
            "sch_place_group_box",
            {"title": "PULLUPS", "designators": ["R1"], "padding_mils": 200, "title_headroom_mils": 200},
        )
    )
    if isinstance(res, tuple):
        res = res[0]
    payload = json.loads(res[0].text)

    assert payload["success"] is True
    assert payload["designators_found"] == ["R1"]
    assert payload["not_found"] == []
    assert payload["style"]["matched_sheet"] is True
    assert payload["style"]["line_style"] == "dashed"
    assert payload["style"]["title_font_id"] == 25
    assert payload["bbox"]["x1"] == 1800.0
    assert payload["bbox"]["y1"] == 1800.0
    assert payload["bbox"]["x2"] == 2600.0
    assert payload["bbox"]["y2"] == 2810.0
    assert payload["overlaps_existing_boxes"] == []
    batch_cmds = [p for c, p in fake.commands if c == "generic.batch_create"]
    assert len(batch_cmds) == 1
    assert "Text=PULLUPS" in batch_cmds[0]["operations"]
    assert "FontId=25" in batch_cmds[0]["operations"]


def test_a_box_whose_line_style_is_not_read_is_not_taken_as_solid() -> None:
    row = {**_rect(1000, 1000, 4000, 3000, line_width=2), "LineStyle": ""}
    boxes = extract_group_boxes([row])
    assert [b.line_style for b in boxes] == [None]
    assert extract_group_boxes([row], require_non_solid_style=True) == []
    style = infer_sheet_box_style(boxes)
    assert style["line_style"] == 1 and style["line_width"] == 2


def test_the_reply_says_when_the_line_style_was_not_applied(monkeypatch) -> None:
    import eda_agent.tools.generic as generic_mod
    from mcp.server.fastmcp import FastMCP
    from eda_agent.tools import register_backend

    class _Old(_FakeAsyncBridge):
        async def send_command_async(self, command, params=None, timeout=None):
            out = await super().send_command_async(command, params, timeout)
            if command == "generic.batch_create":
                out["property_problems"] = [{"index": 0, "object_type": "eRectangle",
                                             "properties": {"unknown": ["LineStyle"]}}]
            return out

    fake = _Old({"eRectangle": [{**_rect(1000, 5000, 6000, 7000), "LineStyle": ""}]})
    monkeypatch.setattr(generic_mod, "get_bridge", lambda: fake)
    mcp = FastMCP("test")
    register_backend(mcp, "altium")
    res = asyncio.run(mcp.call_tool("sch_place_group_box", {
        "title": "A", "x1": 0, "y1": 0, "x2": 2000, "y2": 2000}))
    if isinstance(res, tuple):
        res = res[0]
    payload = json.loads(res[0].text)
    assert payload["success"] is True and payload["style"]["line_style"] is None
    assert "not drawn dashed" in payload["note"] and "not matched" in payload["note"]
