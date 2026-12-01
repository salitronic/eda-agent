# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""AnnotationMatrix: a project's designators as one table, written back by
sheet + place.

The bridge does not annotate. ``proj_annotation_matrix_get_state`` reads
every placed part of a project (one row per sub-part): an open sheet from
the sheet itself, one that is not open from the compiled model, without
opening it;
``proj_annotation_matrix_set_state`` writes designators, part ids and locks
back in one call, each row keyed by its sheet and its place. Every rule --
numbering order, a range per sheet, packing sub-parts, resets, duplicates,
locks by pattern -- is applied by the caller on the table. Nothing in
Altium is run: no annotation process, no dialog, no confirmation.

WAS-IS and UNDO: every written row comes back with ``was``, its values
before the write; sending those back undoes the call.

Rows travel through the rows engine (doc ``project``, kind ``part``,
AnnotationMatrix.pas; docs/ROWS_CONTRACT.md): the same checks, the same
table file, the same reply.
"""

from __future__ import annotations

from typing import Any

from ..bridge import get_bridge
from .rows import (PER_MIL, _table_file, decode_reply, encode_where, join_rows,
                   kind_entry, rows_as_dicts, types_of, wire_rows)
from .rows_rules import check_rows

#: The bridge's command family (AnnotationMatrix.pas,
#: HandleAnnotationMatrixCommand): get_settings, get_state, set_state.
FAMILY = "annotation_matrix"

#: The fields a set_state row may write.
WRITABLE = ("designator", "locked", "part", "part_locked")

#: What the parts are named by when a row gives no id.
_PLACE = ("sheet", "x", "y")


def part_id(sheet: str, x: Any, y: Any) -> str:
    """The id of the part at (x, y) mils on a sheet: the sheet's full path,
    an @ and the place in Altium's units (1/10000 mil), as get_state gives
    it. Raises ValueError for a place that is not a number."""
    try:
        cx, cy = round(float(x) * PER_MIL), round(float(y) * PER_MIL)
    except (TypeError, ValueError):
        raise ValueError(f"x and y take numbers (mils), not {x!r}, {y!r}") from None
    return f"{str(sheet).strip()}@{cx},{cy}"


def command(action: str) -> str:
    """The bridge command of one AnnotationMatrix action."""
    return f"{FAMILY}.{action}"


def keyed_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """set_state rows as rows rows: each named by ``id``, or by ``sheet`` +
    ``x`` + ``y`` (mils) turned into the id. Guards (``?field``) and the
    fields to write are kept as given. Raises ValueError for a row with
    neither, or with both and they disagree."""
    out = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"row {i}: takes a dict, not {row!r}")
        r = dict(row)
        given = str(r.pop("id", "") or "").strip()
        place = [r.pop(k, None) for k in _PLACE]
        if all(v is not None and str(v).strip() != "" for v in place):
            made = part_id(*place)
            if given and given != made:
                raise ValueError(f"row {i}: id {given!r} is not the place {made!r}")
            given = made
        elif not given:
            raise ValueError(f"row {i}: name the part by id, or by sheet, x and y")
        out.append({"id": given, **r})
    return out


def register_annotation_matrix_tools(mcp) -> None:
    """Register the AnnotationMatrix tools."""

    @mcp.tool()
    async def proj_annotation_matrix_get_settings(project_path: str = "") -> dict[str, Any]:
        """What Altium's Annotate dialog keeps for a project, read only.

        Args:
            project_path: An open .PrjPcb; default the focused project.

        Returns:
            ``sheets``: per sheet ``enabled``, ``scope``, ``order``,
            ``index_control``, ``start``, ``suffix`` (Altium's own
            numbers); ``options``: ``sort_order``, ``process_location``,
            ``complete_packages``, ``replace_subparts``,
            ``match_parameter_count`` (the names do not come back
            through Altium's API).
        """
        params = {"project_path": project_path} if project_path else {}
        return await get_bridge().send_command_async(command("get_settings"), params)

    @mcp.tool()
    async def proj_annotation_matrix_get_state(
        project_path: str = "",
        sheet: str = "",
        where: str | list[str] = "",
        compile_first: bool = True,
        offset: int = 0,
        limit: int = 0,
    ) -> dict[str, Any]:
        """Every placed part of a project as one table, one row per sub-part.

        An open sheet is read from the sheet, one that is not open from
        the compiled model, without opening it. Change the rows, then send
        the changed ones to proj_annotation_matrix_set_state.

        Args:
            project_path: An open .PrjPcb; default the focused project.
            sheet: Only sheets whose file name or path matches (* ?).
            where: Conditions, as in rows_read: ["designator~U*",
                "locked=false"]; lengths in mils.
            compile_first: Compile first (default). False reads the
                closed sheets as last compiled.
            offset: Skip this many parts (paging).
            limit: At most this many parts; 0 = all.

        Returns:
            ``parts``: ``id`` (the key), ``sheet``, ``x``, ``y`` (the
            part's place), ``designator``, ``locked``, ``part``,
            ``part_locked``, ``part_count``, ``designator_x``,
            ``designator_y``, ``unique_id``, ``lib_ref``, ``comment``;
            ``count``, ``more``, ``project``.
        """
        bridge = get_bridge()
        types = types_of(await kind_entry(bridge, "project", "part"))
        try:
            params: dict[str, Any] = {
                "where": encode_where(where, types, "mil"),
                "offset": str(int(offset)), "limit": str(int(limit)),
                "compile": "true" if compile_first else "false"}
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if project_path:
            params["project_path"] = project_path
        if sheet:
            params["sheet"] = sheet
        reply = await bridge.send_command_async(command("get_state"), params)
        decoded = decode_reply(reply, types, "mil")
        data = decoded.get("data", decoded) if isinstance(decoded, dict) else decoded
        if not isinstance(data, dict) or "rows" not in data:
            if isinstance(decoded, dict):
                return decoded
            return {"success": False, "error": "BAD_REPLY: the bridge answered without "
                    "rows", "reply": decoded}
        out = {k: v for k, v in data.items() if k not in ("fields", "rows", "units")}
        out["parts"] = rows_as_dicts(data)
        return out

    @mcp.tool()
    async def proj_annotation_matrix_set_state(
        rows: list[dict[str, Any]],
        ignore_locks: bool = False,
    ) -> dict[str, Any]:
        """Write designators, part ids and locks back by sheet + place.

        One call for any number of parts. Each row names its part by
        ``id`` from get_state, or by ``sheet`` + ``x`` + ``y``, and gives
        what to set: ``designator``, ``locked``, ``part``, ``part_locked``.
        Guards (``"?lib_ref"``, ``"?unique_id"``, ...) must still match.
        Leave unchanged rows out; a row already as asked is skipped. All
        or nothing: a row whose part is gone, not alone at its place, off
        its guard, or locked refuses the call. Swaps need no temporary
        names. Nothing is saved: save the ``sheets`` it lists.

        Args:
            rows: One dict per part, e.g. {"id": "...", "designator":
                "U12", "locked": true}.
            ignore_locks: Change a locked designator or part id without
                writing the lock in the same row.

        Returns:
            ``written``, ``unchanged``, ``failed``, ``results`` (each
            row read back, with ``was`` = its values before: send those
            back to undo), ``sheets``.
        """
        if not rows:
            return {"success": False, "error": "rows is empty"}
        bridge = get_bridge()
        entry = await kind_entry(bridge, "project", "part")
        if not entry:
            return {"success": False, "error": "BAD_KIND: the running scripts have no "
                    "project/part rows kind; deploy them"}
        types = types_of(entry)
        try:
            wired = wire_rows(keyed_rows(rows), types, "mil")
        except ValueError as exc:
            return {"success": False, "error": f"BAD_ROWS: {exc}; nothing was changed"}
        code, problem = check_rows("project", "part", wired, entry)
        if code:
            return {"success": False, "error": f"{code}: {problem}"}
        params: dict[str, Any] = {}
        if ignore_locks:
            params["ignore_locks"] = "true"
        try:
            path = _table_file(bridge, wired)
        except ValueError as exc:
            return {"success": False, "error": f"BAD_ROWS: {exc}; nothing was changed"}
        if path is None:
            params["rows"] = join_rows(wired)
            reply = await bridge.send_command_async(command("set_state"), params)
            return decode_reply(reply, types, "mil")
        params["table_file"] = path.name
        try:
            reply = await bridge.send_command_async(command("set_state"), params)
        finally:
            path.unlink(missing_ok=True)
        return decode_reply(reply, types, "mil")
