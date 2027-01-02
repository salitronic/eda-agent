# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A multi-part device's symbols, found and swapped as one part.

Every sub-part of a device is a symbol of its own on some sheet of the
project. Swapping one and not the others leaves the device split between
two library items, which Altium's ERC then calls duplicate designators.
"""
from __future__ import annotations

from typing import Any

_PINS = ("pins_kept", "pins_missing", "pins_moved", "pins_added")
_OLD = ("old_lib_ref", "old_design_item_id", "old_revision_guid")
_NEW = ("design_item_id", "revision_guid", "linked", "unique_id_kept",
        "parameters_not_on_new_symbol", "parameters_kept", "parameters_changed")


async def placed_parts(bridge, designator: str = "",
                       extra: str = "") -> tuple[list[dict], str]:
    """The focused project's placed symbols, one row each, and a reason
    when they could not all be read. Loads the sheets that are not open."""
    loaded = await bridge.send_command_async("project.load_project_sheets", {}, timeout=300.0)
    if not isinstance(loaded, dict) or loaded.get("failed"):
        return [], "not every sheet of the project could be loaded"
    names = "Designator,Location.X,Location.Y,CurrentPartID,LibReference" + extra
    reply = await bridge.send_command_async("generic.query_objects", {
        "scope": "project", "object_type": "eSchComponent", "filter": "",
        "properties": names}, timeout=300.0)
    rows = reply.get("objects") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return [], "the parts of the project could not be read"
    wanted = designator.strip().upper()
    return [r for r in rows if not wanted
            or str(r.get("Designator") or "").strip().upper() == wanted], ""


def _row(part: dict, reply: Any) -> dict[str, Any]:
    out = {"sheet": part.get("_doc"), "part_id": part.get("CurrentPartID")}
    if isinstance(reply, dict):
        out.update({k: reply[k] for k in (*_OLD, *_NEW, *_PINS) if k in reply})
    return out


async def swap_every_part(bridge, params: dict[str, Any],
                          dry_run: bool) -> dict[str, Any]:
    """Swap all symbols of ``params["designator"]`` in the focused project.

    Every one is compared first, and none is swapped when a pin of any
    would move or vanish, unless ``allow_pin_changes``.
    """
    from ..bridge.exceptions import AltiumError

    found, problem = await placed_parts(bridge, params["designator"])
    if problem or not found:
        return {"ok": False, "reason": problem or
                f"no part is {params['designator']}; nothing was changed"}
    ids = [str(p.get("CurrentPartID")) for p in found]
    if len(set(ids)) != len(ids):
        return {"ok": False, "reason": "part " + ", ".join(sorted(
            i for i in set(ids) if ids.count(i) > 1))
            + f" of {params['designator']} is placed more than once: annotate "
              "first; nothing was changed",
            "parts": [_row(p, None) for p in found]}

    def aimed(part: dict, **more: str) -> dict[str, Any]:
        return {**params, "sheet_path": str(part.get("_doc") or ""),
                "location_x": str(part.get("Location.X")),
                "location_y": str(part.get("Location.Y")), **more}

    previews = []
    for part in found:
        reply = await bridge.send_command_async(
            "generic.replace_component", aimed(part, dry_run="true"), timeout=120.0)
        previews.append(_row(part, reply))
    changing = [p for p in previews if p.get("pins_missing") or p.get("pins_moved")]
    if dry_run:
        return {"ok": True, "dry_run": True, "symbol_replaced": False,
                "parts": previews, "pins_would_change": bool(changing)}
    if changing and params.get("allow_pin_changes") != "true":
        return {"ok": False, "symbol_replaced": False, "parts": previews,
                "reason": "pins of part " + ", ".join(
                    str(p["part_id"]) for p in changing)
                + " would move or disappear, so wires would come off them. "
                  "Nothing was changed; allow_pin_changes swaps anyway"}
    done = []
    for part in found:
        try:
            reply = await bridge.send_command_async(
                "generic.replace_component", aimed(part), timeout=120.0)
        except AltiumError as exc:
            return {"ok": False, "symbol_replaced": bool(done), "parts": done,
                    "not_swapped": [_row(p, None) for p in found[len(done):]],
                    "reason": f"the swap stopped after {len(done)} of "
                              f"{len(found)} parts: {exc}"}
        done.append(_row(part, reply))
    return {"ok": True, "symbol_replaced": True, "parts": done}


def mixed_items(rows: list[dict]) -> list[dict[str, Any]]:
    """Devices whose placed parts are linked to different library items or
    revisions: [{designator, items: [{design_item_id, revision_guid,
    parts}]}]. Parts still holding "?" belong to no device yet."""
    devices: dict[str, dict[tuple[str, str], list[dict]]] = {}
    for row in rows:
        name = str(row.get("Designator") or "").strip()
        if not name or "?" in name:
            continue
        link = (str(row.get("DesignItemId") or ""), str(row.get("RevisionGUID") or ""))
        devices.setdefault(name.upper(), {}).setdefault(link, []).append(row)
    out = []
    for links in devices.values():
        if len(links) < 2:
            continue
        out.append({
            "designator": str(next(iter(links.values()))[0]["Designator"]).strip(),
            "items": [{"design_item_id": item, "revision_guid": rev,
                       "parts": [{"sheet": r.get("_doc"),
                                  "part_id": r.get("CurrentPartID")} for r in rows_]}
                      for (item, rev), rows_ in links.items()]})
    return out
