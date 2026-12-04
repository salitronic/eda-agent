# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Multi-board designs (.PrjMbd): the connections between boards, and the
checks of them.

The multi-board schematic's connectors and nets come from Altium's compiled
model of the multi-board project; each board's own nets come from that
board project, compiled by Altium. No design file is read here.
"""

from __future__ import annotations

from typing import Any

from ..bridge import get_bridge
from .. import multiboard as mb


async def _read(project_path: str, board_nets: bool) -> dict[str, Any]:
    """The raw reply, each module's board and each connection's ends."""
    bridge = get_bridge()
    params = {"project_path": project_path} if project_path else {}
    raw = await bridge.send_command_async("project.multiboard_connections", params)
    if not isinstance(raw, dict):
        return {"raw": {}, "boards": {}, "connections": [], "board_errors": {}}
    mods = mb.modules(raw.get("components") or [])
    replies = []
    errors: dict[str, str] = {}
    wanted = "~~".join(mb.designators_of(raw))
    if board_nets and wanted:
        for board in raw.get("boards") or []:
            try:
                reply = await bridge.send_command_async(
                    "project.get_connectivity_batch",
                    {"project_path": board, "designators": wanted})
            except Exception as exc:              # noqa: BLE001 - per board
                errors[board] = str(exc)[:300]
                reply = None
            replies.append((board, reply))
    parts = mb.board_parts_from(replies)
    boards = mb.match_boards(mods, parts) if board_nets else {
        m: {"board": "", "candidates": []} for m in mods}
    return {"raw": raw, "boards": boards,
            "connections": mb.connections(raw, boards, parts),
            "board_errors": errors}


def register_multiboard_tools(mcp) -> None:
    """Register the multi-board tools."""

    @mcp.tool()
    async def proj_multiboard_connections(
        project_path: str = "",
        board_nets: bool = True,
        offset: int = 0,
        limit: int = 500,
    ) -> dict[str, Any]:
        """The connections between the boards of a multi-board design.

        Reads the multi-board schematic (.MbsDoc) of an open .PrjMbd: its
        modules, their connectors, and each net that joins connector pins.
        With board_nets, each board project is compiled and every pin is
        given the net it carries on its own board, so a mating reads as
        "J13.2 (3V3) to P1.2 (3V3)". The 3D assembly (.MbaDoc) is not read:
        Altium does not give scripts its parts or mates.

        Args:
            project_path: An open .PrjMbd; default the focused project.
            board_nets: Also read each pin's net on its own board.
            offset: First connection returned.
            limit: Most connections returned (0 for all).

        Returns:
            ``modules`` (each with its ``board`` project, ``candidates``
            when several or none fit, and its ``connectors``),
            ``connections`` (``net`` and ``ends``: designator, module,
            board, pin, pin_name, board_net), ``total``, ``boards`` (the
            board projects of the design) and ``board_errors``.
        """
        got = await _read(project_path, board_nets)
        raw = got["raw"]
        mods = mb.modules(raw.get("components") or [])
        modules = [{"module": m, **got["boards"].get(m, {}),
                    "connectors": [{"designator": c.get("designator", ""),
                                    "comment": c.get("comment", ""),
                                    "pin_count": c.get("pin_count", 0),
                                    "path": (c.get("parameters") or {}).get("PhysicalPath", "")}
                                   for c in comps]}
                   for m, comps in mods.items()]
        conns = got["connections"]
        page = conns[max(offset, 0):] if limit <= 0 else conns[max(offset, 0):max(offset, 0) + limit]
        return {"project": raw.get("project", ""), "kind": raw.get("kind", ""),
                "documents": raw.get("documents", []), "boards": raw.get("boards", []),
                "modules": modules, "connections": page, "total": len(conns),
                "offset": max(offset, 0), "more": max(offset, 0) + len(page) < len(conns),
                "board_errors": got["board_errors"]}

    @mcp.tool()
    async def proj_multiboard_audit(project_path: str = "", limit: int = 50) -> dict[str, Any]:
        """Check how the boards of a multi-board design meet.

        Each board's nets are read from its own project and set against
        the mating in the multi-board schematic. Errors: power_to_ground (a
        rail meets ground), voltage_mismatch (rails whose names state
        different voltages meet), signals_joined (two signal nets of one
        board joined through another), unmated (a connector with no
        connection), board_unknown (a module whose board project could not
        be told). Notes: one_side_unused (a pin on a net meets a pin on
        none), rails_named_differently, rails_joined (one rail feeds several
        rails of another board). Rail and ground are told by their names
        (GND, VCC, 3V3 ...). Signal names that differ across a mating are
        normal and not reported.

        Args:
            project_path: An open .PrjMbd; default the focused project.
            limit: Most entries listed per check; ``errors`` and
                ``notes`` count them all.

        Returns:
            ``errors`` and ``notes`` (counts per check), ``findings`` (one
            entry per pair of board nets, with up to 20 of its pins and
            ``pin_count``), ``truncated``, ``connections`` (how many were
            checked), ``modules`` (module, board) and ``board_errors``.
        """
        got = await _read(project_path, True)
        result = mb.audit(got["raw"], got["boards"], got["connections"], limit=limit)
        result.update({
            "project": got["raw"].get("project", ""),
            "connections": len(got["connections"]),
            "modules": [{"module": m, "board": b.get("board", "")}
                        for m, b in got["boards"].items()],
            "board_errors": got["board_errors"]})
        return result

    @mcp.tool()
    async def proj_export_multiboard_step(
        output_path: str,
        assembly_path: str = "",
        project_path: str = "",
        format: str = "step",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export a multi-board assembly (.MbaDoc) to STEP or Parasolid.

        Altium's own exporter, as Export > STEP in the assembly editor; no
        dialog is shown. A large assembly takes minutes (the Mini PC
        example, three boards: about four minutes, 95 MB).

        Args:
            output_path: Full path for the file.
            assembly_path: The .MbaDoc; default the one the multi-board
                project lists.
            project_path: An open .PrjMbd, to find the assembly in.
            format: "step" or "xt" (Parasolid).
            overwrite: Replace an existing file. Off by default.

        Returns:
            ``generated`` (a new file is at output_path), ``output_path``,
            ``size_bytes``, ``assembly`` and ``seconds``.
        """
        import os
        import time as _time

        from ..atomicfile import replace_with_retry

        fmt = (format or "").strip().lower()
        if fmt not in ("step", "xt"):
            return {"ok": False, "reason": "format is step or xt"}
        if not output_path or not os.path.isabs(output_path):
            return {"ok": False, "reason": "output_path must be a full path"}
        existed = os.path.exists(output_path)
        if existed and not overwrite:
            return {"ok": False, "output_path": output_path, "reason": (
                "a file is already there. Pass overwrite=True to replace it")}
        bridge = get_bridge()
        if not assembly_path:
            docs = await bridge.send_command_async(
                "project.get_documents",
                {"project_path": project_path} if project_path else {})
            if isinstance(docs, dict):
                docs = docs.get("documents", [])
            found = [d.get("file_path", "") for d in docs or []
                     if isinstance(d, dict)
                     and str(d.get("file_path", "")).lower().endswith(".mbadoc")]
            if len(found) != 1:
                return {"ok": False, "assemblies": found, "reason": (
                    "the project lists no assembly" if not found else
                    "the project lists several assemblies; name one with assembly_path")}
            assembly_path = found[0]
        params = {"file_path": assembly_path}
        if project_path:
            params["project_path"] = project_path
        await bridge.send_command_async("application.set_active_document", params)
        try:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
        except OSError as e:
            return {"ok": False, "output_path": output_path,
                    "reason": f"the output folder could not be made: {e}"}
        aside = ""
        if existed:
            aside = output_path + ".previous"
            try:
                replace_with_retry(output_path, aside)
            except OSError as e:
                return {"ok": False, "output_path": output_path, "reason": (
                    f"the existing file could not be moved aside: {e}")}
        started = _time.time()
        reply = await bridge.send_command_async(
            "project.export_multiboard",
            {"output_path": output_path, "format": fmt}, timeout=1800.0)
        made = (os.path.exists(output_path)
                and os.path.getmtime(output_path) >= started - 1
                and os.path.getsize(output_path) > 0)
        if aside:
            try:
                if made:
                    os.remove(aside)
                else:
                    replace_with_retry(aside, output_path)
            except OSError:
                pass
        out = {"ok": made, "generated": made, "output_path": output_path,
               "assembly": (reply or {}).get("document", assembly_path),
               "format": fmt, "seconds": round(_time.time() - started, 1)}
        if made:
            out["size_bytes"] = os.path.getsize(output_path)
        else:
            out["reason"] = "Altium wrote no new file"
        return out
