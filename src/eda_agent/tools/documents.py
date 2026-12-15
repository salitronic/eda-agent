# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tools that work on whole documents: comparing two boards or two sheets,
importing a DXF, drawing a library symbol, editing an OutJob's outputs, a
project's device sheets and version control, a Draftsman drawing's update
from its board, and a PcbLib's simple 3D bodies made STEP.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Optional

from ..bridge import get_bridge
from ..config import get_config

#: The SchLib primitive kinds a symbol drawing reads.
SYMBOL_KINDS = ("pin", "rectangle", "round_rectangle", "line", "polyline",
                "polygon", "arc", "ellipse", "elliptical_arc", "text")


def _data(reply: Any) -> Any:
    return reply.get("data", reply) if isinstance(reply, dict) else reply


async def _read_kind(bridge, doc: str, kind: str, fields: str = "",
                     extra: Optional[dict[str, str]] = None,
                     unit: str = "mil") -> list[dict[str, Any]]:
    """Every row of one kind, paged, with lengths in ``unit``."""
    from .rows import decode_reply, field_types, rows_as_dicts

    types = await field_types(bridge, doc, kind)
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {"doc": doc, "kind": kind, "fields": fields,
                  "offset": str(offset), "limit": "5000", **(extra or {})}
        raw = await bridge.send_command_async("rows.read_rows", params, timeout=180.0)
        if not isinstance(raw, dict):
            break
        reply = decode_reply(raw, types, unit)
        data = _data(reply)
        if not isinstance(data, dict):
            break
        got = rows_as_dicts(data)
        rows.extend(got)
        if not got or not data.get("more"):
            break
        offset += len(got)
    return rows


async def _focus_board(bridge, path: str) -> Any:
    return await bridge.send_command_async("pcb.focus_board", {"board_path": path})


async def _read_board(bridge, path: str, unit: str) -> dict[str, list[dict]]:
    from ..design.doc_diff import BOARD_KINDS

    await _focus_board(bridge, path)
    return {kind: await _read_kind(bridge, "pcb", kind, ",".join(fields),
                                   {"owner": "all"} if kind in ("track", "arc", "text",
                                                                "region") else None,
                                   unit)
            for kind, fields in BOARD_KINDS.items()}


def register_document_tools(mcp):
    """Register the whole-document tools."""

    @mcp.tool()
    async def pcb_compare_boards(board_a: str, board_b: str, tolerance: float = 0.0,
                                 footprint_primitives: bool = False) -> dict[str, Any]:
        """What differs between two open boards, object by object.

        Parts are paired by designator and pads by designator and pad
        name, and their changed fields listed (footprint, comment,
        side, place, rotation); free tracks, arcs, vias, texts, regions
        and pads are compared by their geometry, so a moved track reads
        as one only in A and one only in B. Polygons, fills, bodies and
        rules are not compared. Both boards are left
        as they were; each is focused in turn to be read.

        Args:
            board_a, board_b: Full paths of two open .PcbDoc files.
            tolerance: Lengths closer than this (session unit) count as
                equal. 0 compares to a millionth.
            footprint_primitives: Also compare the parts' own tracks,
                arcs, texts and regions (they move with their part, so a
                moved part lists each of them too).

        Returns:
            ``identical``, ``differences`` (total), and per kind
            ``count_a``, ``count_b``, ``only_in_a``, ``only_in_b``,
            ``changed`` (named kinds) with examples of each.
        """
        from ..design.doc_diff import compare_boards

        if Path(board_a).resolve() == Path(board_b).resolve():
            return {"ok": False, "reason": "board_a and board_b are the same file"}
        bridge = get_bridge()
        a = await _read_board(bridge, board_a, "mil")
        b = await _read_board(bridge, board_b, "mil")
        out = compare_boards(a, b, tolerance, footprint_primitives)
        out.update({"ok": True, "board_a": board_a, "board_b": board_b,
                    "examined": sorted(a)})
        return out

    @mcp.tool()
    async def sch_compare_sheets(sheet_a: str, sheet_b: str,
                                 tolerance: float = 0.0) -> dict[str, Any]:
        """What differs between two schematic sheets, object by object.

        Parts are paired by designator (library reference, place,
        rotation and parameters compared); wires, net labels, ports,
        power ports, junctions and sheet symbols are compared by where
        they are. Each sheet is brought to the front in turn to be read;
        nothing is changed.

        Args:
            sheet_a, sheet_b: Full paths of two .SchDoc files, open or
                in an open project.
            tolerance: Positions closer than this count as equal.

        Returns:
            ``identical``, ``differences`` and per kind the counts and
            examples, as pcb_compare_boards.
        """
        from ..design.doc_diff import compare_sheets

        if Path(sheet_a).resolve() == Path(sheet_b).resolve():
            return {"ok": False, "reason": "sheet_a and sheet_b are the same file"}
        bridge = get_bridge()
        geometry = []
        for path in (sheet_a, sheet_b):
            await bridge.send_command_async("application.set_active_document",
                                            {"file_path": path})
            g = _data(await bridge.send_command_async(
                "generic.get_sch_geometry", {}, timeout=60.0))
            if not isinstance(g, dict):
                return {"ok": False, "reason": f"no geometry read from {path}"}
            geometry.append(g)
        out = compare_sheets(geometry[0], geometry[1], tolerance)
        out.update({"ok": True, "sheet_a": sheet_a, "sheet_b": sheet_b})
        return out

    @mcp.tool()
    async def pcb_import_dxf(file_path: str, board_path: str = "",
                             drawing_units: str = "mm") -> dict[str, Any]:
        """Import an AutoCAD .dxf or .dwg into a board with Altium's own
        importer (File > Import), for a mechanical outline or drawing.

        Altium's file chooser and "Import from AutoCAD" dialog always
        come up; the chooser is answered with the file, the import
        dialog with the drawing's unit and its own other settings
        (layer map: each DXF layer to its own mechanical layer, blocks
        as primitives) and OK. A drawing that reaches outside the board's
        area is moved inside by Altium, which says so; that note and its
        closing "Done" are answered too.
        The board's objects are counted per kind and layer before and
        after, so ``added`` says what the drawing brought and where.
        The board is not saved.

        Args:
            file_path: Full path of the .dxf or .dwg.
            board_path: The .PcbDoc to import into; focused first.
                Default the board in front.
            drawing_units: What one unit of the drawing is: "mm", "mil"
                or "inch".

        Returns:
            ``added`` ({"kind@layer": n}), ``before``, ``after``,
            ``dialog`` (what was read and pressed in it).
        """
        from ..design.doc_diff import tally_added
        from ..ui.dialog_answer import Check, Pass, Press, Read
        from .answering import send_answering

        p = Path(file_path)
        if p.suffix.lower() not in (".dxf", ".dwg") or not p.is_file():
            return {"ok": False, "reason": "file_path must be an existing .dxf or .dwg"}
        unit = drawing_units.strip().lower()
        if unit not in ("mm", "mil", "inch"):
            return {"ok": False, "reason": "drawing_units is mm, mil or inch"}
        bridge = get_bridge()
        if board_path:
            await _focus_board(bridge, board_path)
        result, driven = await send_answering(
            bridge, "pcb.import_dxf", {"file_path": str(p)}, "Import from AutoCAD",
            [Check(unit, True), Read(), Press("OK", closes=True)],
            on_the_way={"Import File": "Open"},
            after={"Warning": Pass("OK", says="not wholly contained"),
                   "Information": Pass("OK", says="Done")})
        data = _data(result)
        if not isinstance(data, dict):
            return result
        data["added"] = tally_added(data.get("before"), data.get("after"))
        data["ok"] = bool(data["added"])
        if not data["added"]:
            data["reason"] = "the import added no objects"
        if driven is not None:
            data["dialog"] = driven
        return data

    @mcp.tool()
    async def lib_render_symbol(symbol: str = "", library_path: str = "",
                                path: str = "", png: bool = True,
                                size: int = 400) -> dict[str, Any]:
        """Draw one SchLib symbol as an SVG (and a PNG) thumbnail.

        The symbol's own primitives are read (pins, rectangles, lines,
        polylines, polygons, arcs, ellipses, texts) and drawn in its
        library's frame; hidden pins are left out.

        Args:
            symbol: The symbol's name; default the one on screen.
            library_path: The .SchLib; default the focused one.
            path: SVG to write; default <workspace>/renders/<symbol>_symbol.svg.
            png: Also write a PNG when a headless browser is there.
            size: Longest side in pixels.

        Returns:
            ``svg_path``, ``png_path``, ``primitives`` (count per kind).
        """
        from ..render.symbol_svg import count_primitives, render_symbol_svg

        bridge = get_bridge()
        extra: dict[str, str] = {}
        if symbol:
            extra["symbol"] = symbol
        if library_path:
            extra["library_path"] = library_path
        prims = {kind: await _read_kind(bridge, "schlib", kind, "", extra)
                 for kind in SYMBOL_KINDS}
        counts = count_primitives(prims)
        if not counts:
            return {"ok": False, "reason": "the symbol has no primitives to draw"}
        name = symbol or next((r.get("symbol") for rows in prims.values()
                               for r in rows if r.get("symbol")), "symbol")
        svg = render_symbol_svg(prims, title=str(name), size=size)
        if path:
            target = Path(path).with_suffix(".svg")
        else:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name)).strip("._") or "symbol"
            target = get_config().workspace_dir / "renders" / f"{safe}_symbol.svg"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(svg, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "reason": f"could not write {target}: {exc}"}
        out: dict[str, Any] = {"ok": True, "symbol": name, "svg_path": str(target),
                               "png_path": None, "primitives": counts}
        if png:
            from ..render import rasterize_svg, size_svg_for_raster

            sized, w_px, h_px = size_svg_for_raster(svg, target_width=size)
            raster = target.with_suffix(".raster.svg")
            try:
                raster.write_text(sized, encoding="utf-8")
                rr = await asyncio.to_thread(rasterize_svg, str(raster),
                                             str(target.with_suffix(".png")), w_px, h_px)
            finally:
                try:
                    raster.unlink()
                except OSError:
                    pass
            if rr.get("ok"):
                out["png_path"] = rr["png_path"]
            else:
                out["rasterize_note"] = rr.get("reason")
        return out

    @mcp.tool()
    async def proj_outjob_outputs(outjob_path: str, action: str = "list",
                                  outputer: str = "", index: int = -1,
                                  document_path: str = "", category: str = "",
                                  output_type: str = "", name: str = "",
                                  save: bool = False) -> dict[str, Any]:
        """List, re-point or add the outputs of an OutJob, through its own API.

        Args:
            outjob_path: The .OutJob.
            action: "list"; "set_source" points one output at another
                document (``outputer`` by name or ``index``, and
                ``document_path``, a file name of the project as the
                OutJob stores it; Altium does not check it exists);
                "add" makes a new output (``category`` and
                ``output_type`` as an OutJob file stores them, e.g.
                "Fabrication" / "Gerber", "Fabrication" / "NC Drill",
                "Documentation" / "PCB Print", optional ``name``). A
                new output is enabled on no medium: tick it in the
                OutJob editor, which no API reaches.
            save: Save the OutJob after an edit. Otherwise it stays
                modified in Altium.

        Returns:
            ``outputers`` (index, name, generator, document_kind,
            document_path), and for an edit what changed.
        """
        action = action.strip().lower()
        if action not in ("list", "set_source", "add"):
            return {"ok": False, "reason": "action is list, set_source or add"}
        if action == "set_source" and not outputer and index < 0:
            return {"ok": False, "reason": "set_source needs outputer or index"}
        if action == "add" and not (category and output_type):
            return {"ok": False, "reason": "add needs category and output_type"}
        params = {"outjob_path": outjob_path, "action": action, "outputer": outputer,
                  "index": str(index), "document_path": document_path,
                  "category": category, "output_type": output_type, "name": name,
                  "save": "true" if save else "false"}
        return await get_bridge().send_command_async("project.outjob_edit", params)

    @mcp.tool()
    async def proj_device_sheet_folders(project_path: str = "", action: str = "list",
                                        folder: str = "",
                                        include_subfolders: bool = True
                                        ) -> dict[str, Any]:
        """The folders a project searches for device sheets, or add one.

        Args:
            project_path: The .PrjPcb; default the focused project.
            action: "list" or "add".
            folder: The folder to add.
            include_subfolders: Search its subfolders too.

        Returns:
            ``folders`` (folder, include_subfolders), ``count``. An added
            folder changes the project in memory: save the project.
        """
        action = action.strip().lower()
        if action not in ("list", "add"):
            return {"ok": False, "reason": "action is list or add"}
        if action == "add" and not folder.strip():
            return {"ok": False, "reason": "add needs a folder"}
        return await get_bridge().send_command_async("project.device_sheet_folders", {
            "project_path": project_path, "action": action, "folder": folder,
            "include_subfolders": "true" if include_subfolders else "false"})

    @mcp.tool()
    async def sch_place_device_sheet(name: str, x: float, y: float,
                                     document_path: str = "") -> dict[str, Any]:
        """Place a device sheet (a reusable sheet in the project's device
        sheet folders) as a sheet symbol, with Altium's own command and no
        dialog. proj_device_sheet_folders lists and adds the folders.

        Args:
            name: The device sheet's file name without .SchDoc.
            x, y: Where its symbol goes, in mils.
            document_path: The sheet to place on; default the one in front.

        Returns:
            ``placed``, ``sheet_file_name``, ``sheet_name``,
            ``is_device_sheet`` and the sheet-symbol counts before and after.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        bridge = get_bridge()
        if document_path:
            await bridge.send_command_async("application.set_active_document",
                                            {"file_path": document_path})
        return await bridge.send_command_async("generic.place_device_sheet", {
            "name": Path(name.strip()).stem if name.lower().endswith(".schdoc")
            else name.strip(), "x": str(x), "y": str(y)})

    @mcp.tool()
    async def proj_vcs_status(project_path: str = "") -> dict[str, Any]:
        """Whether a project is under version control, as Altium binds it,
        and whether that binding is connected.

        Args:
            project_path: The .PrjPcb; default the focused project.

        Returns:
            ``binding_read`` (False: Altium raised on the question, so
            ``bound`` says nothing), ``bound``, ``connected`` and
            ``connected_read`` (False when Altium did not answer the
            connected question).
        """
        return await get_bridge().send_command_async(
            "project.vcs_binding", {"project_path": project_path})

    @mcp.tool()
    async def proj_update_drawing(drawing_path: str, save: bool = False) -> dict[str, Any]:
        """Bring a Draftsman drawing (.PCBDwf) up to date with its board:
        Altium's own Import Changes From Board.

        Args:
            drawing_path: The .PCBDwf; opened when it is not.
            save: Save the drawing afterwards.

        Returns:
            ``opened``, ``modified_before``, ``modified_after``, ``saved``.
        """
        if not drawing_path.lower().endswith(".pcbdwf"):
            return {"ok": False, "reason": "drawing_path must be a .PCBDwf"}
        bridge = get_bridge()
        # Draftsman shows an "Updating Board Information" progress window
        # with no button while it works: not a question to stop the call on.
        with bridge.expecting("Draftsman"):
            return await bridge.send_command_async("project.drawing_update", {
                "drawing_path": drawing_path, "save": "true" if save else "false"},
                timeout=300.0)

    @mcp.tool()
    async def lib_bodies_to_generic(library_path: str = "", footprint: str = "",
                                    dry_run: bool = True) -> dict[str, Any]:
        """Give a PcbLib's extruded, cylinder and sphere 3D bodies a STEP
        (generic) model of the same shape, so they export and render as
        models. Each body keeps its place; the library is not saved.

        Args:
            library_path: The .PcbLib; default the focused one.
            footprint: One footprint by exact name; default all.
            dry_run: Count only (default). False converts.

        Returns:
            ``bodies``, ``already_generic``, ``without_model``,
            ``converted`` (``would_convert`` on a dry run), ``failed``
            and ``per_footprint``.
        """
        return await get_bridge().send_command_async("library.bodies_to_generic", {
            "library_path": library_path, "footprint": footprint,
            "dry_run": "true" if dry_run else "false"})
