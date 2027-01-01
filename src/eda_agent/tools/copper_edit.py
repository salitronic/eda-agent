# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Small copper edits checked against the board's rules before they are
written (layout/copper_edit.py), and the netlist before and after an edit.

Each board tool reads the focused board, plans the edit, and writes it
only when no piece of the new copper is closer to another net than the
board's clearance rules ask, crosses a keep-out or leaves the board. A
plan with a clash is returned, not written. ``dry_run`` returns the plan
without writing it either way.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from ..bridge import get_bridge

#: Netlists saved by proj_compare_netlist, per project and name, for as
#: long as this server runs. Kept in memory: nothing is written to disk.
_NETLISTS: dict[tuple[str, str], dict[str, list[str]]] = {}


def _fmt(v: Any) -> str:
    x = float(v)
    return str(int(x)) if x.is_integer() else f"{x:.4f}".rstrip("0").rstrip(".")


async def _read(expect_file: str):
    from ..layout.read_altium import WrongBoard, read_live_board
    try:
        return await asyncio.to_thread(read_live_board, expect_file, fresh=True), None
    except WrongBoard as exc:
        return None, {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported to the caller
        return None, {"error": f"board read failed: {exc}"}


async def _still_focused(bridge, expect_file: str) -> Optional[dict]:
    from ..layout.read_altium import _same_file
    head = await bridge.send_command_async("pcb.get_layout_model", {"section": "board"},
                                           timeout=120.0)
    focused = str((head or {}).get("file", ""))
    if not _same_file(focused, expect_file):
        return {"error": f"the focused board is {focused or '(none)'}, not {expect_file}; "
                         "nothing was written"}
    return None


async def _place(bridge, expect_file: str, tracks: list[dict], vias: list[dict]) -> dict:
    out = {"tracks": {"placed": 0, "failed": 0}, "vias": {"placed": 0, "failed": 0}}
    if tracks:
        parts = [",".join([_fmt(t["x1"]), _fmt(t["y1"]), _fmt(t["x2"]), _fmt(t["y2"]),
                           _fmt(t["width"]), str(t["layer"]), str(t.get("net_name", ""))])
                 for t in tracks]
        r = await bridge.send_command_async(
            "pcb.place_tracks", {"tracks": "|".join(parts), "board_path": expect_file},
            timeout=120.0)
        out["tracks"] = {"placed": int((r or {}).get("placed", 0)),
                         "failed": int((r or {}).get("failed", 0))}
    if vias:
        parts = [",".join([_fmt(v["x"]), _fmt(v["y"]), _fmt(v["size"]), _fmt(v["hole_size"]),
                           str(v["low_layer"]), str(v["high_layer"]), str(v.get("net", ""))])
                 for v in vias]
        r = await bridge.send_command_async(
            "pcb.place_vias", {"vias": "|".join(parts), "board_path": expect_file},
            timeout=120.0)
        out["vias"] = {"placed": int((r or {}).get("placed", 0)),
                       "failed": int((r or {}).get("failed", 0))}
    return out


def _say_repour(out: dict[str, Any]) -> None:
    """The step new copper across another net's pour leaves to be done."""
    if out.get("crosses_pours"):
        out["next_step"] = (
            "This copper lies on another net's pour (crosses_pours) and is "
            "joined to it until the pour is laid again: once the group is "
            "placed, pcb_repour_polygons with clean_first=true, then check that "
            "the pour is still whole where it carries current or a return path")


def register_copper_edit_tools(mcp) -> None:
    @mcp.tool()
    async def pcb_fanout_pads(
        expect_file: str,
        designators: Optional[list[str]] = None,
        nets: Optional[list[str]] = None,
        pads: Optional[list[str]] = None,
        width: float = 0,
        via_size: float = 0,
        hole_size: float = 0,
        low_layer: str = "",
        high_layer: str = "",
        max_distance: float = 60,
        clearance: float = 0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Fan out surface pads: a short track from each pad to a via beside it,
        e.g. to take an IC's ground and supply pads down to their planes.

        Each via goes out of the part first (away from a two-pad part's
        other pad, else along the pad's long side away from the part's
        centre), then at 45 and 90 degrees either side, as close as the
        board's clearance rules allow. It never touches a pad, its own
        included, so no via goes into a pad. Pads that already have copper
        of their net on them, through-hole pads and pads with no net are
        skipped with the reason. Vias placed earlier in the same call are
        obstacles to later ones.

        Select pads with ``designators`` and ``nets`` together (``["U1"]``
        and ``["GND"]`` = U1's ground pads) and/or ``pads`` by name
        (``"U1-3"``).

        Args:
            expect_file: full path of the focused board; refused otherwise.
            designators, nets, pads: which pads.
            width: track width; 0 takes the net's width rule (preferred),
                no wider than the pad.
            via_size, hole_size: the via; 0 takes the Routing Via rule's
                preferred size (20 / 10 mil when the board has none).
            low_layer, high_layer: the via's span; default the outer
                layers (a through via).
            max_distance: how far past the pad's edge a via centre may go.
            clearance: a floor under the board's clearance rules.
            dry_run: plan only, write nothing.

        Returns:
            ``vias`` and ``tracks`` (one per pad, with ``pad``), ``skipped``
            (pad and why, with ``blocked_by`` when there was no room),
            ``unknown`` names that matched no pad, and ``placed`` counts
            unless ``dry_run``.
        """
        from ..layout import copper_edit as ce

        board, err = await _read(expect_file)
        if err:
            return err
        chosen, missing = ce.select_pads(board, designators or (), nets or (), pads or ())
        if not chosen:
            return {"error": "no pad matches the selection", "unknown": missing}
        plan = await asyncio.to_thread(
            ce.fanout, board, chosen, width=width, via_size=via_size, via_hole=hole_size,
            low_layer=low_layer, high_layer=high_layer, max_distance=max_distance,
            clearance=clearance)
        out: dict[str, Any] = {**plan, "unknown": missing, "written": False}
        _say_repour(out)
        if dry_run or not plan["vias"]:
            return out
        bridge = get_bridge()
        refusal = await _still_focused(bridge, expect_file)
        if refusal:
            return {**out, **refusal}
        out["placed"] = await _place(bridge, expect_file, plan["tracks"], plan["vias"])
        out["written"] = True
        out["next"] = "Run pcb_run_drc, and repour the planes' pours if any."
        return out

    @mcp.tool()
    async def pcb_route_path(
        expect_file: str,
        net: str,
        start: dict[str, Any],
        waypoints: list[dict[str, Any]],
        layer: str = "",
        width: float = 0,
        via_size: float = 0,
        hole_size: float = 0,
        diagonal_first: bool = False,
        clearance: float = 0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Route one net through waypoints you choose, every leg at 0, 45 or
        90 degrees, with a via wherever a waypoint names another layer, and
        check the new copper before writing it.

        Between two points not in line the path takes a straight leg and a
        45 degree one (the diagonal first with ``diagonal_first``). The
        tracks and vias are checked against every other net's copper at the
        gap the board's clearance rules ask, against keep-outs and the
        board edge. Nothing is written when any piece clashes: the
        ``clashes`` say which piece, with what, and by how much, so move a
        waypoint and call again. A pour gives way at the next repour, so
        crossing one is no clash: ``crosses_pours`` names it. A via passes
        another net's internal plane, unless its own net has a part of that
        split plane; a track on a plane layer clashes.

        Args:
            expect_file: full path of the focused board; refused otherwise.
            net: the net the copper belongs to.
            start: ``{x, y, layer}`` or ``{pad: "R1.2", layer}``, a pad's
                centre (layer defaults to ``layer``, then the top layer).
            waypoints: ``[{x, y, layer?, through?}, ...]``, or ``pad`` for
                x and y. A waypoint with
                a layer other than the current one gets a via there and the
                path goes on in that layer; the via is a through via unless
                ``through`` is false (then it spans only the two layers).
            layer: the start layer when ``start`` names none.
            width: track width; 0 takes the net's width rule.
            via_size, hole_size: 0 takes the Routing Via rule's preferred.
            diagonal_first: take the 45 degree leg before the straight one.
            clearance: a floor under the board's clearance rules.
            dry_run: plan and check only, write nothing.

        Returns:
            ``tracks``, ``vias``, ``clashes`` (each ``piece``, ``with``,
            ``layer``, ``gap`` and ``required``; ``ok`` is false then),
            ``crosses_pours`` (net and layer), ``written`` and, when
            written, ``placed``.
        """
        from ..layout import copper_edit as ce

        if not waypoints:
            return {"error": "give at least one waypoint"}
        points = [start, *waypoints]
        for n, p in enumerate(points):
            if not isinstance(p, dict) or not (p.get("pad") or ("x" in p and "y" in p)):
                return {"error": f"{'start' if n == 0 else f'waypoint {n - 1}'} needs x and y, "
                                 "or pad (\"R1.2\")"}
        board, err = await _read(expect_file)
        if err:
            return err
        for n, p in enumerate(points):
            if p.get("pad"):
                at, why = ce.pad_point(board, p["pad"])
                if at is None:
                    return {"error": f"{'start' if n == 0 else f'waypoint {n - 1}'}: {why}"}
                points[n] = {**p, "x": at[0], "y": at[1]}
        start, waypoints = points[0], points[1:]
        plan = await asyncio.to_thread(
            ce.route_path, board, net, start, waypoints, layer=layer, width=width,
            via_size=via_size, via_hole=hole_size, diagonal_first=diagonal_first,
            clearance=clearance)
        if "error" in plan:
            return plan
        out: dict[str, Any] = {**plan, "written": False}
        if plan["clashes"]:
            out["ok"] = False
            out["note"] = "Nothing was written: the path clashes. Move a waypoint and call again."
            return out
        _say_repour(out)
        if dry_run:
            return out
        bridge = get_bridge()
        refusal = await _still_focused(bridge, expect_file)
        if refusal:
            return {**out, **refusal}
        out["placed"] = await _place(bridge, expect_file, plan["tracks"], plan["vias"])
        out["written"] = True
        return out

    @mcp.tool()
    async def pcb_drag_copper(
        expect_file: str,
        dx: float = 0,
        dy: float = 0,
        via: Optional[dict[str, Any]] = None,
        track: Optional[dict[str, Any]] = None,
        clearance: float = 0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move a via or a track segment by (dx, dy) and keep it connected:
        tracks of its net that end on it stretch to follow, and a via at an
        end of a moved track moves with it, its tracks on the other layers
        following too.

        Refused, with the reason, when the move would leave copper behind:
        a track of the net passing through a moved point without ending
        there, a track or an arc ending partway along a moved track, a via or
        a pad of its net on it between its ends, an arc ending on
        a moved point (arcs do not stretch), a pad under a moved point
        (move the part instead), copper that belongs to a footprint, or a
        follower shrinking to nothing. Not written when the moved copper
        would clash with another net, a keep-out or the board edge. What
        lies partway along a track that stretches is not looked at.

        Args:
            expect_file: full path of the focused board; refused otherwise.
            dx, dy: the move.
            via: ``{x, y}`` of the via, as pcb_get_vias gives it.
            track: ``{x1, y1, x2, y2, layer?}`` of the segment, either end
                first, as pcb_get_copper gives it.
            clearance: a floor under the board's clearance rules.
            dry_run: plan and check only, write nothing.

        Returns:
            ``vias`` and ``tracks`` moved (each ``was`` and ``now``),
            ``refused`` reasons, ``clashes``, ``written``, and the bridge's
            ``results`` when written.
        """
        from ..layout import copper_edit as ce

        if (via is None) == (track is None):
            return {"error": "name exactly one of via or track"}
        board, err = await _read(expect_file)
        if err:
            return err
        if via is not None:
            hits = ce.find_via(board, float(via["x"]), float(via["y"]))
            what = "via"
        else:
            hits = ce.find_track(board, float(track["x1"]), float(track["y1"]),
                                 float(track["x2"]), float(track["y2"]),
                                 str(track.get("layer", "")))
            what = "track"
        if len(hits) != 1:
            return {"error": f"{len(hits)} {what}s are at that position; name exactly one"
                             + (" (give the track's layer)" if what == "track" and hits else "")}
        plan = await asyncio.to_thread(
            ce.drag, board, via=hits[0] if what == "via" else None,
            track=hits[0] if what == "track" else None, dx=float(dx), dy=float(dy),
            clearance=clearance)
        out: dict[str, Any] = {
            "vias": [{"net": v["net"], "was": {"x": v["from"][0], "y": v["from"][1]},
                      "now": {"x": v["to"][0], "y": v["to"][1]}} for v in plan.vias],
            "tracks": [{"net": t["net"], "layer": t["layer"],
                        "was": dict(zip(("x1", "y1", "x2", "y2"), t["from"])),
                        "now": dict(zip(("x1", "y1", "x2", "y2"), t["to"]))} for t in plan.tracks],
            "refused": plan.refused, "clashes": plan.clashes,
            "crosses_pours": plan.crosses_pours, "written": False}
        if plan.refused or plan.clashes:
            out["ok"] = False
            return out
        _say_repour(out)
        if dry_run:
            return out
        ops = []
        for v in plan.vias:
            filt = f"X={_fmt(v['from'][0])}|Y={_fmt(v['from'][1])}"
            if v["net"]:
                filt += f"|Net={v['net']}"
            ops.append(f"scope=active_doc;object_type=eViaObject;filter={filt};"
                       f"set=X={_fmt(v['to'][0])}|Y={_fmt(v['to'][1])}")
        for t in plan.tracks:
            f = t["from"]
            n = t["to"]
            filt = f"X1={_fmt(f[0])}|Y1={_fmt(f[1])}|X2={_fmt(f[2])}|Y2={_fmt(f[3])}"
            if t["net"]:
                filt += f"|Net={t['net']}"
            ops.append(f"scope=active_doc;object_type=eTrackObject;filter={filt};"
                       f"set=X1={_fmt(n[0])}|Y1={_fmt(n[1])}|X2={_fmt(n[2])}|Y2={_fmt(n[3])}")
        if any("~~" in op for op in ops):
            return {**out, "error": "a net name holds '~~', which the bridge cannot carry"}
        bridge = get_bridge()
        refusal = await _still_focused(bridge, expect_file)
        if refusal:
            return {**out, **refusal}
        result = await bridge.send_command_async("generic.batch_modify",
                                                 {"operations": "~~".join(ops)})
        out["written"] = True
        out["results"] = result
        per = (result or {}).get("results") if isinstance(result, dict) else None
        if isinstance(per, list):
            off = [i for i, r in enumerate(per) if isinstance(r, dict) and r.get("matched") != 1]
            if off:
                out["warning"] = (f"{len(off)} of {len(per)} edits did not match exactly one "
                                  "object; read the copper back with pcb_get_copper")
        return out

    @mcp.tool()
    async def proj_compare_netlist(
        project_path: str = "",
        name: str = "last",
        save: bool = True,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Compare the compiled netlist with one saved earlier: the check
        before and after editing schematic sheets in place.

        Call it before an edit (the first call for a project and name only
        saves) and again after. It lists nets that were renamed (the same
        pins under a new name), removed or added, nets that gained or lost
        pins, pins that moved from one net to another, pins removed or
        added, and nets left with a single pin. With ``save`` (default) the
        netlist read now replaces the saved one, so each call compares with
        the one before it. Saved netlists live in this server's memory and
        are gone when it restarts. Nothing is saved to disk, and sheets
        edited but not saved compile as Altium holds them.

        Args:
            project_path: the project; empty is the focused one.
            name: which saved netlist ("last" by default); use another name
                to keep a fixed reference, e.g. "before_rework".
            save: replace the saved netlist with this one.
            limit: most entries listed per kind.

        Returns:
            ``compared`` (false on the first call), ``nets`` and ``pins``
            read now, and when compared ``renamed``, ``removed_nets``,
            ``added_nets``, ``changed_nets``, ``moved_pins``,
            ``removed_pins``, ``added_pins``, ``single_pin_nets``,
            ``new_single_pin_nets`` and ``unchanged``.
        """
        from ..layout import copper_edit as ce

        params: dict[str, Any] = {"limit": "0"}
        if project_path:
            params["project_path"] = project_path
        reply = await get_bridge().send_command_async("project.get_nets", params)
        if not isinstance(reply, dict) or not isinstance(reply.get("pins"), list):
            return {"error": "the project's netlist could not be read", "reply": reply}
        now = ce.netlist_from_pins(reply["pins"])
        key = ((project_path or "(focused)").replace("\\", "/").lower(), name or "last")
        before = _NETLISTS.get(key)
        out: dict[str, Any] = {"project": project_path or "(focused)", "name": key[1],
                               "nets": len(now), "pins": sum(len(p) for p in now.values()),
                               "compared": before is not None}
        if before is not None:
            out.update(ce.netlist_diff(before, now, limit=max(1, int(limit))))
        else:
            out["note"] = "Saved as the reference; call again after the edit to compare."
        if save or before is None:
            _NETLISTS[key] = now
            out["saved"] = True
        return out
