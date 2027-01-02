# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Read one filtered page without creating or caching a LayoutBoard."""

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import PureWindowsPath
from typing import Any, Optional

_KINDS = {"track", "arc", "via", "fill", "region", "polygon"}
_IDENTITY = {"k", "ref", "comp", "name", "net", "pour_net", "pour", "layer",
             "low", "high", "keepout", "in_polygon", "bounds"}
_MIN, _MAX = -(2**31), 2**31 - 1


def _names(values: Optional[list[str]], key: str) -> dict[str, str]:
    if values is None:
        return {}
    if not values:
        raise ValueError(f"Omit {key} to read all, or give at least one name")
    out: dict[str, str] = {}
    for value in values:
        name = value.strip()
        if not name or "," in name or any(ord(c) < 32 for c in value):
            raise ValueError(f"Each entry in {key} must be a nonblank name without commas or controls")
        out.setdefault(name.casefold(), name)
    return out


def _box(bounds: Optional[list[float]], margin: float) -> list[int]:
    """Absolute mils to inclusive raw coordinates, rounding outwards."""
    if bounds is None:
        if margin != 0:
            raise ValueError("margin needs bounds")
        return []
    if len(bounds) != 4:
        raise ValueError("bounds needs [xmin, ymin, xmax, ymax]")
    pad = Decimal(str(margin))
    corners = [Decimal(str(x)) for x in bounds]
    if not all(x.is_finite() for x in [pad, *corners]) or pad < 0:
        raise ValueError("Use finite coordinates and a nonnegative margin")
    if corners[0] > corners[2] or corners[1] > corners[3]:
        raise ValueError("Each lower bound must be at or below its upper bound")
    raw = [int(((x - pad if i < 2 else x + pad) * 10000).to_integral_value(
        rounding=ROUND_FLOOR if i < 2 else ROUND_CEILING)) for i, x in enumerate(corners)]
    if not all(_MIN <= x <= _MAX for x in raw):
        raise ValueError("The expanded box exceeds Altium's coordinate range")
    return raw


def _valid_page(data: Any, file: PureWindowsPath, section: str, offset: int,
                limit: int, routes_only: bool) -> bool:
    if (not isinstance(data, dict) or data.get("error") or data.get("ok") is False
            or data.get("success") is False or data.get("complete") is False):
        return False
    rows = data.get(section)
    return (type(data.get("scope_version")) is int and data["scope_version"] == 1
            and data.get("section") == section and data.get("units") == "coord"
            and data.get("coord_per_mil") == 10000 and isinstance(data.get("file"), str)
            and PureWindowsPath(data["file"]) == file
            and data.get("routes_only", False) is routes_only
            and isinstance(rows, list) and type(data.get("offset")) is int
            and data["offset"] == offset and type(data.get("count")) is int
            and data["count"] == len(rows) <= limit and type(data.get("more")) is bool
            and (not data["more"] or len(rows) == limit))


async def read_geometry(bridge: Any, *, expect_file: str, section: str = "copper",
                        nets: Optional[list[str]] = None, components: Optional[list[str]] = None,
                        bounds: Optional[list[float]] = None, margin: float = 0,
                        kinds: str = "", layer: str = "", selected: bool = False,
                        routes_only: bool = False, include_neighbors: bool = False,
                        bounds_only: bool = False, offset: int = 0,
                        limit: int = 1500) -> dict[str, Any]:
    """A window is a candidate search, never a clearance or routing model."""
    file = PureWindowsPath(expect_file)
    if not file.is_absolute() or file.suffix.lower() != ".pcbdoc" or ".." in file.parts:
        raise ValueError("expect_file needs the full path of a .PcbDoc")
    if section not in ("copper", "components", "pads"):
        raise ValueError("Choose copper, pads or components")
    if offset < 0 or limit <= 0 or offset + limit > _MAX:
        raise ValueError("Use offset >= 0 and limit > 0 within the integer range")
    box = _box(bounds, margin)
    names = _names(nets, "nets")
    refs = _names(components, "components")
    kinds_list = list(dict.fromkeys(k.strip().lower() for k in kinds.split(","))) if kinds else []
    layer = layer.strip()
    if any(k not in _KINDS for k in kinds_list):
        raise ValueError("Choose from track, arc, via, fill, region and polygon")
    if section != "copper" and (kinds_list or layer or selected or routes_only):
        raise ValueError("Only copper supports kinds, layer, selected and routes_only")
    if section == "components" and names:
        raise ValueError("Use pads to find net connections on components")
    if routes_only and (not names or kinds_list or refs or layer or selected or include_neighbors):
        raise ValueError("routes_only needs nets and supports only an optional box and paging")
    if include_neighbors and not (box and (names or refs)):
        raise ValueError("include_neighbors requires bounds and target nets or components")
    if include_neighbors and (selected or kinds_list or layer):
        raise ValueError("Omit selected, kinds and layer to include neighboring objects across layers")
    if not (box or names or refs or selected or kinds_list or layer):
        raise ValueError("Provide a window, names, selection, layer or kinds to narrow the read")

    ask = {"scope_version": "1", "expect_file": str(file), "section": section,
           "offset": str(offset), "limit": str(limit)}
    ask.update(zip(("xmin", "ymin", "xmax", "ymax"), map(str, box)))
    if not include_neighbors:
        if names:
            ask["nets"] = ",".join(names.values())
        if refs:
            ask["components"] = ",".join(refs.values())
    if kinds_list:
        ask["kinds"] = ",".join(kinds_list)
    elif box and section == "copper" and not routes_only:
        # A separate pass for outlines lets the other kinds use the spatial index.
        ask["kinds"] = "track,arc,via,region,fill,polygon"
    if layer:
        ask["layer"] = layer
    if selected:
        ask["selected"] = "true"
    if routes_only:
        ask["routes_only"] = "true"
    if bounds_only:
        ask["bounds_only"] = "true"

    data = await bridge.send_command_async("pcb.get_layout_model", ask, timeout=300)
    if (not _valid_page(data, file, section, offset, limit, routes_only)
            or data.get("bounds_only", False) is not bounds_only):
        raise ValueError("Unverified geometry page. Check the focused PCB and restart the updated Altium script")
    rows = []
    unknown = 0
    for row in data[section]:
        if not isinstance(row, dict) or "bounds" not in row:
            raise ValueError("A geometry row has no bounds field")
        rect = row["bounds"]
        if rect is None:
            unknown += 1
        elif (not isinstance(rect, list) or len(rect) != 4
              or not all(type(v) is int for v in rect)
              or rect[0] > rect[2] or rect[1] > rect[3]
              or (box and (rect[0] > box[2] or rect[1] > box[3]
                           or rect[2] < box[0] or rect[3] < box[1]))):
            raise ValueError("Invalid or out-of-window geometry in response")
        owner = row.get("ref" if section == "components" else "comp", "")
        match = ((not refs or str(owner).casefold() in refs)
                 and (not names or any(str(row.get(k, "")).casefold() in names
                                       for k in ("net", "pour_net"))))
        if not match and not include_neighbors:
            raise ValueError("Geometry response did not respect the requested names")
        if section == "copper" and (row.get("k") not in (kinds_list or _KINDS)
                                    or (routes_only and (row.get("k") not in ("track", "arc", "via")
                                                         or row.get("in_polygon") or owner))):
            raise ValueError("Unexpected copper kind in response")
        if section == "pads" and "name" not in row or section == "components" and "ref" not in row:
            raise ValueError("Incomplete object identity in response")
        item = {k: v for k, v in row.items() if not bounds_only or k in _IDENTITY}
        if include_neighbors:
            item["target"] = bool(match)
        rows.append(item)
    return {**data, section: rows, "partial": True, "bounds_only": bounds_only,
            "unknown_bounds": unknown, "window_coord": box or None,
            "next_offset": offset + len(rows) if data["more"] else None}
