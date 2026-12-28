# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Library management tools for Altium Designer MCP Server."""

import asyncio
import os
import json
import math
import re
from pathlib import Path
from typing import Any, Optional, Union
from ..bridge import get_bridge
from ..preferences import if_the_user_insists
from ..bridge.path_spelling import same_file
from ..bridge.payload import payload_safe
from .. import footprint_export
from ..libimport import extract_cse_zip, inspect_cse_zip
from ..library_db import (
    dblib_path_refusal, is_dblib_path, redact_connection_text, redact_reply,
    search_hit_as_result,
)
from .bulk import bulk_items_by
from .bulk_hints import BulkHintTracker
from .datasheet_hints import tag_response
from ..config import get_config
from ..units import MILS_PER_MM, format_length, length_in, normalise_units
from ..via_structures import via_structure_number
from ..atomicfile import replace_with_retry


_PCBLIB_CHECKS = (
    "duplicate_pads", "duplicate_primitives", "missing_pad_names",
    "mirrored_component", "offset_reference", "shorted_copper",
    "unconnected_copper", "duplicate_footprints",
)

_SUPPLIER_LINK_FIELDS = ("manufacturer", "mpn", "supplier",
                         "supplier_part_number")

_SCHLIB_CHECKS = (
    "duplicate_pins", "duplicate_component", "missing_pin_number",
    "missing_default_designator", "missing_footprint", "missing_description",
    "missing_pin_name", "missing_pins_in_sequence",
)


def _extracted_sources(result: dict) -> dict:
    """An extract_intlib reply that found no source is a failure.

    The script lists the extract folder itself (sch_libs / pcb_libs); this
    only turns "nothing appeared" into ok false with the reason.
    """
    if not (result.get("sch_lib_found") or result.get("pcb_lib_found")):
        result["ok"] = False
        result["reason"] = (
            "nothing was extracted into " + str(result.get("extract_dir") or "")
            + (": " + result["problem"] if result.get("problem") else ""))
    return result


def _file_locked(path: str) -> Optional[bool]:
    """Whether another process holds ``path`` against writing.

    A handle probe only: the file is opened for update and closed with
    nothing read or written. None when the file is missing.
    """
    p = Path(path)
    if not p.is_file():
        return None
    try:
        with open(p, "r+b"):
            pass
    except PermissionError:
        return True
    except OSError:
        return None
    return False


def _file_stamps(folder: Path) -> dict:
    """Each file directly in ``folder`` and its modified time."""
    stamps = {}
    try:
        for entry in folder.iterdir():
            if entry.is_file():
                stamps[str(entry)] = entry.stat().st_mtime
    except OSError:
        pass
    return stamps


def _schlib_check_report(library: Path, since: float):
    """Altium's component rule check report for ``library``: the
    ``<library>.ERR`` written beside it since ``since``. Returns the path
    (None when no fresh report is there) and one entry per symbol with
    the problems Altium named, e.g. ``["No Footprint"]``."""
    report = library.with_suffix(".ERR")
    try:
        if not report.is_file() or report.stat().st_mtime < since:
            return None, []
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, []
    problems = []
    rows = False
    for line in text.splitlines():
        if line.startswith("-----"):
            rows = True
            continue
        if not rows or not line.strip():
            continue
        name = line.split("(", 1)[0].strip()
        found = re.findall(r"\(([^)]*)\)", line)
        if name and found:
            problems.append({"symbol": name, "problems": found})
    return report, problems


def _encode_layer_ops(layers) -> "str | dict":
    """Layer dicts to the batch string, or a refusal dict.

    Shared by ``lib_set_mech_layers`` and ``lib_run_across``. It lived
    inside the first of those, so a sweep passing the same list through
    the second sent a JSON array where the handler expected the encoded
    string. The handler parsed no operations from it, changed nothing,
    and reported success, which across twenty two libraries read as
    twenty two successes and no work done.
    """
    if not isinstance(layers, (list, tuple)):
        return {"success": False,
                "error": (f"layers must be a list of dicts, got "
                          f"{type(layers).__name__}")}
    ops: list[str] = []
    for entry in layers:
        if not isinstance(entry, dict):
            return {"success": False,
                    "error": f"each layer must be a dict, got {entry!r}"}
        name = str(entry.get("layer") or "").strip()
        if not name:
            return {"success": False,
                    "error": "every layer entry needs a 'layer' key"}
        fields = [f"layer={name}"]
        if entry.get("name") is not None:
            fields.append(f"name={entry['name']}")
        if entry.get("enabled") is not None:
            fields.append(
                f"enabled={'true' if entry['enabled'] else 'false'}")
        if entry.get("kind") is not None:
            fields.append(f"kind={entry['kind']}")
        joined = ";".join(str(f) for f in fields)
        # ';' separates fields and '~~' separates operations, so a value
        # carrying either would silently split into something else.
        if "~~" in joined:
            return {"success": False,
                    "error": (f"a value contains the '~~' separator and "
                              f"cannot be encoded: {joined}")}
        ops.append(joined)

    if not ops:
        return {"success": False,
                "error": ("layers is empty, so nothing would change. An "
                          "empty request that reports success is how a "
                          "library gets skipped unnoticed")}
    return "~~".join(ops)


# Schematic symbol grid is 100 mils. Every pin Location and every
# rectangle/line corner authored via the lib_add_* tools is rounded to
# this grid before the bridge call. Off-grid pins break wire routing
# in placed instances; off-grid rectangle corners produce blurry-looking
# bodies and prevent the Altium snap mechanism from aligning them.
# This is a hard invariant, not a hint -- every coord goes through here.
_SCHEMATIC_GRID_MILS = 100

# Footprint-policy sweep: footprints per bulk-geometry page, and the per-page
# timeout. The first page also opens the PcbLib, which on a large library is
# seconds; the default command timeout is far too short for it.
_GEOMETRY_PAGE = 250
_GEOMETRY_TIMEOUT = 120.0

# A repaired designator further than this from its pads did not land on the
# part. The biggest footprints here span a couple of thousand mils; a designator
# dropped at the board origin is ~50000 away.
_STRAY_MILS = 5000

# Apply/reload passes before giving up. Each pass fixes what the previous one's
# geometry change revealed (a resized text has a new bounding box). Convergence
# is fast -- ~90% in the first pass -- so this is a runaway guard, not a budget.
_MAX_PASSES = 6


def _batch_encoding() -> str:
    """The encoding the Pascal batch reader actually decodes.

    The batch handlers read with classic AssignFile/ReadLn, which hands
    Altium bytes in the SYSTEM ANSI codepage; Python's name for that is
    "mbcs" (Windows only). The previous latin-1 choice was wrong twice
    on a CP1252 machine: 0x80-0x9F characters (trademark sign, curly
    quotes, en/em dashes) crashed the tool with UnicodeEncodeError, and
    any latin-1/ANSI divergence would have reached Altium as the wrong
    character. Off Windows there is no "active ANSI codepage", so fall
    back to cp1252, the codepage of the Windows machine the workspace
    is shared with in every real deployment.
    """
    try:
        "".encode("mbcs")
        return "mbcs"
    except LookupError:
        return "cp1252"


def _first_unencodable(value: str, encoding: str) -> str:
    """The first character of ``value`` the codepage cannot represent.

    Not taken from UnicodeEncodeError.start/end: the native mbcs codec
    reports those in UTF-16 code units, so slicing the code-point
    string with them lands past an astral character and names ''.
    """
    for ch in value:
        try:
            ch.encode(encoding)
        except UnicodeEncodeError:
            return ch
    return ""


def _edit_line(act: dict) -> str:
    """One tab-separated edit row: name, layer_id, x, y, height, create.

    An empty field tells the script to leave that property alone.
    """
    def _f(key):
        v = act.get(key)
        return "" if v is None else str(v)

    return "\t".join((
        str(act["footprint"]), _f("layer_id"), _f("x"), _f("y"), _f("height"),
        "1" if act.get("create") else "0",
    ))


def write_designator_edits(workspace_dir, actions) -> tuple:
    """Write the edit file the bulk script reads. Returns (path, written,
    rejected).

    A footprint whose name contains a tab or newline cannot be expressed in
    this format; it is rejected rather than silently corrupting the row that
    follows it. Written atomically (temp + replace) so the script can never
    observe a half-written file.
    """
    import os
    import tempfile
    from pathlib import Path

    written, rejected = [], []
    for act in actions:
        name = str(act.get("footprint", ""))
        if not name or "\t" in name or "\n" in name or "\r" in name:
            rejected.append({"footprint": name,
                             "reason": "name contains a tab or newline"})
            continue
        written.append(act)

    path = Path(workspace_dir) / "designator_edits.tsv"
    body = "".join(_edit_line(a) + "\n" for a in written)
    fd, tmp = tempfile.mkstemp(dir=str(workspace_dir), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path, written, rejected


def _same_plan(a, b) -> bool:
    """Two plans that ask for exactly the same edits. If a pass applied and the
    next plan is identical, nothing landed and repeating will not help."""
    def key(acts):
        return sorted((x["footprint"], x.get("x"), x.get("y"),
                       x.get("layer_id"), x.get("height"), x.get("create"))
                      for x in acts)
    return bool(a) and key(a) == key(b)


def _step_solid_count(path: str) -> Optional[int]:
    """Solids in a STEP file, or None when it cannot be read."""
    try:
        text = Path(path).read_text(encoding="latin-1", errors="ignore")
    except OSError:
        return None
    return (text.count("MANIFOLD_SOLID_BREP(")
            + text.count("BREP_WITH_VOIDS("))


async def _remove_old_bodies(bridge, footprint: str) -> dict:
    """Take a footprint's 3D bodies off before a new model is linked.

    Linking adds a body; it never replaced one. A follow-up take rebuilt
    every footprint's model and each kept its old plain box beside the
    new one, removed afterwards by hand.
    """
    if not footprint.strip():
        return {"skipped": "no footprint name, so the current one's bodies "
                           "were left as they are"}
    try:
        out = await bridge.send_command_async(
            "library.delete_footprint_primitives",
            {"footprint_name": footprint, "object_type": "component_body",
             "confirm": "true"})
    except Exception as exc:                    # noqa: BLE001
        return {"error": str(exc)}
    if isinstance(out, dict):
        return {"removed": out.get("removed", 0), "leftover": out.get("leftover", 0)}
    return {"removed": 0}


async def _save_library(bridge, library_path) -> tuple[bool, str]:
    """Write ONE library to disk: (saved, reason).

    These passes used application.save_all, which writes every open
    document, so fixing one library's designators rewrote sheets and
    boards in other projects (issue #94). save_document measures the save
    by the file getting newer, and file times tick every two seconds, so
    a save right after the previous one is tried once more.
    """
    params = {"file_path": library_path} if library_path else {}
    reply: dict = {}
    for attempt in range(2):
        reply = await bridge.send_command_async(
            "application.save_document", params, timeout=_GEOMETRY_TIMEOUT)
        reply = reply if isinstance(reply, dict) else {}
        if reply.get("saved"):
            return True, ""
        if attempt == 0:
            await asyncio.sleep(2.1)
    return False, str(reply.get("reason") or "the library did not get newer on disk")


async def _open_document(bridge, path: str) -> str:
    """Make sure Altium has ``path`` open as a document; '' or the problem.

    Focused when it is open already; opened (WorkspaceManager:OpenObject)
    and focused when it is not.
    """
    from ..bridge.exceptions import AltiumError

    async def focus() -> str:
        try:
            await bridge.send_command_async(
                "application.set_active_document", {"file_path": path})
            return ""
        except AltiumError as exc:
            return str(exc)

    problem = await focus()
    if problem and "not loaded" in problem.lower():
        try:
            await bridge.send_command_async("application.run_process", {
                "process_name": "WorkspaceManager:OpenObject",
                "parameters": f"ObjectKind=Document|FileName={path}"})
        except AltiumError as exc:
            return f"could not open {path}: {exc}"
        problem = await focus()
    return f"could not open {path}: {problem}" if problem else ""


async def _reload_library(bridge, library_path) -> bool:
    """Close and reopen the PcbLib so Altium rebuilds its caches from disk.

    ``IPCB_Text.BoundingRectangle`` is populated at load and is NOT refreshed by
    assigning XLocation or Size. Without a reload, everything read after a write
    reports the text's OLD extent, and a centring pass computed from that moves
    the text by a wrong delta. Save before calling this.
    """
    if not library_path:
        return False
    try:
        res = await bridge.send_command_async(
            "library.reload_library", {"library_path": library_path},
            timeout=_GEOMETRY_TIMEOUT)
        return bool(isinstance(res, dict) and res.get("reloaded"))
    except Exception:  # False is the answer; each caller reports it
        return False


async def _apply_edits(bridge, actions, resolved_path, failed):
    """Write one batch of designator edits. Returns (applied, created)."""
    edits_path, written, rejected = write_designator_edits(
        bridge.config.workspace_dir, actions)
    failed.extend(rejected)
    if not written:
        return 0, 0

    params = {"edits_path": str(edits_path)}
    if resolved_path:
        params["library_path"] = resolved_path
    try:
        res = await bridge.send_command_async(
            "library.set_designators", params, timeout=_GEOMETRY_TIMEOUT)
        res = res if isinstance(res, dict) else {}
    except Exception as e:
        failed.append({"footprint": "*", "error": str(e)})
        return 0, 0

    if res.get("failed"):
        failed.append({"footprint": "*",
                       "error": f"{res['failed']} edits failed"})
    if res.get("refused"):
        # The script refused to create a designator on a footprint that already
        # had one. Never silent: that guard firing means reader and writer
        # disagree about what exists.
        failed.append({"footprint": "*",
                       "error": f"{res['refused']} creates refused "
                                f"(footprint already had a .Designator)"})
    for name in res.get("missing", []):
        failed.append({"footprint": name, "error": "not found in library"})
    for name in res.get("immovable", []):
        # The script assigned XLocation, read it back, and it had not changed.
        # Silently counting these as applied hid failed repairs behind a
        # success total for an entire session.
        failed.append({"footprint": name,
                       "error": "designator did not move (XLocation refused "
                                "the assignment)"})
    return res.get("applied", 0), res.get("created", 0)


async def _read_library_geometry(bridge, library_path):
    """Page the whole library's policy geometry. Returns (footprints, path)."""
    base: dict[str, Any] = {}
    if library_path:
        base["library_path"] = library_path
    footprints: list[dict[str, Any]] = []
    resolved: Optional[str] = None
    offset, total = 0, None
    while total is None or offset < total:
        page = await bridge.send_command_async(
            "library.get_library_geometry",
            dict(base, offset=offset, limit=_GEOMETRY_PAGE),
            timeout=_GEOMETRY_TIMEOUT,
        )
        if not isinstance(page, dict):
            break
        resolved = resolved or page.get("library_path")
        total = page.get("total") or 0
        batch = page.get("footprints") or []
        footprints.extend(batch)
        if not batch:  # never spin if the script reports a short page
            break
        offset += len(batch)
    return footprints, (resolved or library_path)


def _snap(value: int) -> int:
    """Round a mil coordinate to the schematic 100-mil grid.

    Banker's-style: nearest-50 rounds away from zero. The placement
    pipelines all snap downward (// 100 * 100), but the symbol author
    tools accept user-supplied coords that may be off by a few mils
    (e.g., a hand-typed 503) -- rounding is more forgiving than
    truncating in that case.
    """
    if value >= 0:
        return ((value + _SCHEMATIC_GRID_MILS // 2)
                // _SCHEMATIC_GRID_MILS) * _SCHEMATIC_GRID_MILS
    return -(((-value + _SCHEMATIC_GRID_MILS // 2)
              // _SCHEMATIC_GRID_MILS) * _SCHEMATIC_GRID_MILS)


def _snap_grid(value: int, grid: int) -> int:
    """Round a mil coordinate to an arbitrary grid (<=1 disables snapping).

    For glyph primitives (lines / arcs / polygons), which -- unlike pins
    and rectangle corners (discipline rule 15) -- do NOT need the 100-mil
    grid, so finer detail (cap plates, diode triangles, resistor zigzags)
    can be drawn.
    """
    value = int(value)
    if grid <= 1:
        return value
    if value >= 0:
        return ((value + grid // 2) // grid) * grid
    return -(((-value + grid // 2) // grid) * grid)



#: Only two sequences actually delimit the batch payload, confirmed
#: against the Pascal parser (Main.pas GetBatchField):
#:   Pos(';', ...)  -> fields split on the FIRST ";"
#:   Pos('=', ...)  -> key/value split on the FIRST "=", so a value may
#:                     contain further "=" safely
#: and ops are separated by "~~". A single "~" is NOT a delimiter, and
#: must survive: it is standard overbar notation in pin names (~RESET).
_MULTI_TILDE = re.compile(r"~{2,}")


def _payload_safe(value: object) -> str:
    """Delegates to the shared sanitiser; see bridge/payload.py.

    Kept as a module-local name because a lot of call sites use it,
    but the RULES live in one place now: generic.py had a near-copy
    that collapsed tildes differently, so identical input produced
    different output depending on which tool sent it.
    """
    return payload_safe(value)


#: What ``lib_set_pad_properties`` passes on when it names its pad by
#: id: the id, its position guard and every field the id writer takes.
_PAD_CALL_FIELDS = (
    "footprint_name", "library_path", "units", "id", "x_mm", "y_mm",
    "x_size", "y_size", "bottom_x_size", "bottom_y_size", "shape", "bottom_shape",
    "corner_radius_pct", "stack_mode", "rotation", "hole_type", "hole_size",
    "hole_width", "hole_rotation", "plated", "paste_expansion",
    "paste_manual", "mask_expansion", "mask_bottom_expansion",
    "mask_separate", "mask_manual", "mask_from_hole_edge",
    "paste_top_enabled", "mask_shape", "paste_shape", "x", "y", "new_name",
    "clear_name")


def _units_refusal(units: str) -> dict[str, Any] | None:
    """The reply for a unit the authoring tools do not take, or None."""
    if normalise_units(units) is None:
        return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
    return None


def _with_units(params: dict[str, Any], units: str) -> dict[str, Any]:
    """Name millimetres on the wire; mils, the default, are left implicit
    so a call that never mentions units sends what it always sent."""
    if normalise_units(units) == "mm":
        params["units"] = "mm"
    return params


def corner_pct_from_radius(radius: float, x_size: float, y_size: float) -> int:
    """Altium's roundrect percentage for an absolute corner radius.

    Altium has no setter for the absolute radius: it stores a percentage
    (0..100) of half the pad's shortest side, so a pad resized later keeps
    the percentage and its radius changes with it."""
    half = min(float(x_size), float(y_size)) / 2.0
    if half <= 0:
        return 0
    return max(0, min(100, round(100.0 * float(radius) / half)))


def _pad_corner_pct(p: dict[str, Any], units: str) -> int:
    """A pad dict's corner percentage; corner_radius_length wins when given."""
    if p.get("corner_radius_length") is not None:
        return corner_pct_from_radius(
            p["corner_radius_length"], p.get("x_size", length_in(units, 60)),
            p.get("y_size", length_in(units, 60)))
    return round(p.get("corner_radius", 25))


def _grouped_designators(items: list[dict[str, Any]]) -> list[str]:
    """Designators that name several pins or pads at once ("A4,A6,B1").

    Written as one pin or pad they make one object that matches none of
    its pins on the other side.
    """
    out = []
    for item in items:
        des = str(item.get("designator", "")).strip()
        if des and any(ch in des for ch in ",;\t\n\r"):
            out.append(des)
    return out


#: The symbol lib_create_symbol made last, while it is the current one: pins
#: added to it are a symbol built pin by pin, and are checked against the
#: datasheet pin table as lib_create_ic_symbol checks its pins.
_NEW_SYMBOL: list[str] = []

#: Footprints made empty by lib_create_footprint in this server, lower
#: case, until their lands are checked; and the last one made, which is
#: the current footprint a pad call without a name writes into.
_NEW_FOOTPRINTS: set[str] = set()
_LAST_NEW: list[str] = []


def _unchecked_lands(footprint_name: str, count: int,
                     compared: str) -> Optional[dict[str, Any]]:
    """Refuses lands placed one by one into a new, empty footprint unless
    they were compared with the datasheet figure: a footprint drawn pad by
    pad passes none of the checks the package route makes."""
    from ..design.landpattern.compare_figure import ISSUED
    from ..preferences import check_on

    name = (footprint_name or (_LAST_NEW[-1] if _LAST_NEW else "")).lower()
    if name not in _NEW_FOOTPRINTS or not check_on("footprint_drawing"):
        return None
    if compared and ISSUED.get(compared, 0) >= count:
        _NEW_FOOTPRINTS.discard(name)
        return None
    return {"ok": False, "added": 0, "check": "footprint_drawing", "if_the_user_insists": if_the_user_insists("footprint_drawing"),
            "reason": (
        f"{footprint_name or name} is a new footprint without lands: build "
        "them with lib_create_footprint_from_package, which checks them "
        "against the datasheet, or give compared, the id "
        "footprint_compare_drawing returned for these lands"
        + (" (that id is not one it returned, or covers fewer lands)"
           if compared else "")
        + ". If the comparison cannot run, stop and report why; do not "
          "build the lands another way.")}


async def _footprint_pads(bridge, footprint_name: str, near: str = "",
                          docs: Any = None) -> tuple[Optional[list[dict[str, Any]]], str]:
    """The pads of ``footprint_name`` from the first open .PcbLib that
    holds it, and that library. When none does, ``None`` and why each open
    library that could not be read was not ("" when all were). Libraries
    in the folder of ``near`` (the symbol's SchLib) are tried first, so
    other open libraries are only read when the footprint is not there.
    ``docs`` is the open-document list when the caller has read it."""
    from ..bridge.exceptions import AltiumError

    if docs is None:
        try:
            docs = await bridge.send_command_async("application.get_open_documents", {})
        except AltiumError:
            return None, ""
    docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
    folder = os.path.dirname(near).lower() if near else ""
    libs = sorted({str(d.get("file_path") or "") for d in docs
                   if isinstance(d, dict)
                   and str(d.get("file_path") or "").lower().endswith(".pcblib")},
                  key=lambda f: (os.path.dirname(f).lower() != folder, f.lower()))
    unread = []
    for lib in libs:
        try:
            got = await bridge.send_command_async(
                "library.get_pad_geometry",
                {"footprint_name": footprint_name, "library_path": lib})
        except AltiumError as exc:
            if getattr(exc, "code", "") != "NO_FOOTPRINT":
                unread.append(f"{lib} ({exc})")
            continue
        if isinstance(got, dict) and isinstance(got.get("pads"), list) and (
                str(got.get("name") or footprint_name).lower() == footprint_name.lower()):
            return got["pads"], lib
    return None, "; ".join(unread)


async def _write_pin_map(bridge, component_name: str,
                         pin_map: dict[str, Any]) -> dict[str, Any]:
    """Put ``pin_map`` on the symbol's footprint model and read it back."""
    from ..bridge.exceptions import AltiumError
    from ..core.eco_verify import parse_pin_map
    from ..design.pin_pad_parity import mapped_pads
    text = ",".join(f"({pin}:{', '.join(pads)})"
                    for pin, pads in mapped_pads(pin_map).items())
    where = {"object_type": "eSchComponent", "filter": "",
             "scope": f"lib_component:{component_name}"}
    try:
        await bridge.send_command_async(
            "generic.modify_objects", {**where, "set": f"FootprintPinMap={text}"})
        got = await bridge.send_command_async(
            "generic.query_objects", {**where, "properties": "FootprintPinMap"})
    except AltiumError as exc:
        return {"applied": False, "wanted": text, "reason": str(exc)}
    held = ""
    for row in (got or {}).get("objects") or [] if isinstance(got, dict) else []:
        held = str(row.get("FootprintPinMap") or "") or held
    has = parse_pin_map(held)
    return {"applied": all(has.get(pin) == pads
                           for pin, pads in parse_pin_map(text).items()),
            "wanted": text, "read_back": held}


async def _link_footprint(component_name: str, footprint_name: str, replace: bool,
                          pads_of: Optional[dict[str, tuple]] = None,
                          pin_map: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """lib_link_footprint for one symbol. ``pads_of`` holds footprints'
    pads already read (``_footprint_pads`` answers by name), so a list of
    links reads each footprint once instead of a trip to its PcbLib per
    link."""
    from ..preferences import check_on, check_skipped
    if pin_map and not str(component_name).strip():
        return {"success": False, "reason": "pin_map needs component_name"}
    bridge = get_bridge()
    checking = check_on("pins_pads")
    parity = None
    if checking:
        if pads_of is not None and footprint_name in pads_of:
            pads, where = pads_of[footprint_name]
        else:
            # Pads first: reading them brings their PcbLib forward, so the
            # SchLib in front is put back afterwards.
            schlib = await _front_schlib(bridge)
            pads, where = await _footprint_pads(bridge, footprint_name, schlib)
            if schlib:
                await _focus_document(bridge, schlib)
        if pads is None:
            return {"success": False, "check": "pins_pads",
                "if_the_user_insists": if_the_user_insists("pins_pads"), "reason": (
                f"no open .PcbLib holds {footprint_name!r}, so its pads "
                "cannot be compared with the symbol's pins: open the "
                "library that holds it and link again"
                + (f". Not read: {where}" if where else ""))}
        await _bring_schlib_forward(bridge)
        pins = await bridge.send_command_async(
            "library.get_pin_list",
            {"component_name": component_name} if str(component_name).strip() else {})
        from ..design.pin_pad_parity import parity_reason, pin_pad_parity
        parity = pin_pad_parity(
            (pins or {}).get("pins") or [] if isinstance(pins, dict) else [], pads,
            pin_map)
        parity["footprint_library"] = where
        if not parity["ok"]:
            return {"success": False, "check": "pins_pads",
                "if_the_user_insists": if_the_user_insists("pins_pads"),
                    "pin_pad_parity": parity,
                    "reason": parity_reason(parity, footprint_name)}
    await _bring_schlib_forward(bridge)
    result = await bridge.send_command_async(
        "library.link_footprint",
        {
            "component_name": component_name,
            "footprint_name": footprint_name,
            # footprint_library is deliberately NOT sent: nothing on
            # the Pascal side reads it, and the only place it could
            # go is the datafile link location, which wedges AD26.
            "replace": "true" if replace else "false",
        },
    )
    if pin_map and isinstance(result, dict) and result.get("success"):
        written = await _write_pin_map(bridge, component_name, pin_map)
        result = {**result, "pin_map": written}
        if not written["applied"]:
            result.update(success=False, reason=(
                "the footprint is linked, but its pin map did not take: the "
                "pins are not on their pads yet"))
    if component_name and isinstance(result, dict) and "footprint" in result:
        from ..bridge.exceptions import AltiumError
        try:
            details = await bridge.send_command_async(
                "library.get_component_details",
                {"component_name": component_name})
        except AltiumError:
            details = None
        models = (details or {}).get("models") if isinstance(details, dict) else None
        if isinstance(models, list):
            result = {**result, "footprints": [
                m.get("model_name") for m in models
                if isinstance(m, dict)
                and str(m.get("model_type", "")).upper() == "PCBLIB"]}
    if isinstance(result, dict):
        if parity is not None:
            result = {**result, "pin_pad_parity": parity}
        elif not checking:
            result = {**result, "unchecked": check_skipped("pins_pads")}
    return result


async def _front_schlib(bridge) -> str:
    """The .SchLib in front, or '' when something else is."""
    from ..bridge.exceptions import AltiumError
    try:
        front = await bridge.send_command_async("application.get_active_document", {}) or {}
    except AltiumError:
        front = {}
    schlib = str(front.get("file_path") or "") if isinstance(front, dict) else ""
    return schlib if schlib.lower().endswith(".schlib") else ""


async def _links_together(items: list, shared: dict) -> Optional[dict[str, Any]]:
    """lib_link_footprint for a list: every footprint's pads read in one
    visit to the PcbLibs, then the links one after another in order."""
    from ..preferences import check_on
    calls = [{**shared, **i} for i in items if isinstance(i, dict)]
    if len(calls) != len(items) or any(not str(c.get("footprint_name") or "").strip()
                                       for c in calls):
        return None
    bridge = get_bridge()
    pads_of: dict[str, tuple] = {}
    if check_on("pins_pads"):
        from ..bridge.exceptions import AltiumError
        schlib = await _front_schlib(bridge)
        try:
            docs = await bridge.send_command_async("application.get_open_documents", {})
        except AltiumError:
            return None
        for name in dict.fromkeys(str(c["footprint_name"]) for c in calls):
            pads_of[name] = await _footprint_pads(bridge, name, schlib, docs)
        if schlib:
            await _focus_document(bridge, schlib)
    out = []
    for c in calls:
        try:
            out.append(await _link_footprint(str(c.get("component_name") or ""),
                                             str(c["footprint_name"]),
                                             bool(c.get("replace", True)), pads_of,
                                             c.get("pin_map")))
        except Exception as exc:  # noqa: BLE001 - reported per item
            out.append({"success": False, "error": str(exc) or type(exc).__name__})
    failed = sum(1 for r in out if not (isinstance(r, dict) and r.get("success")))
    return {"bulk": True, "count": len(out), "succeeded": len(out) - failed,
            "failed": failed, "items": out}


def _lands_skipped(footprint_name: str) -> Optional[dict[str, str]]:
    """The note a result carries when lands go into a new footprint with
    the drawing check switched off on the Config tab."""
    from ..preferences import check_on, check_skipped

    name = (footprint_name or (_LAST_NEW[-1] if _LAST_NEW else "")).lower()
    if name in _NEW_FOOTPRINTS and not check_on("footprint_drawing"):
        return check_skipped("footprint_drawing")
    return None


def _pads_payload(pads: list[dict[str, Any]],
                  units: str = "mil") -> tuple[str, int]:
    """Build the ``pads`` batch payload, and count what was dropped.

    Sibling of :func:`_pins_payload`, extracted for the same reason: the
    exact string Pascal parses can be produced without a bridge, so the
    cross-validation suite runs it through the real ``GetBatchField``
    compiled by FPC. Land patterns are where a payload mistake becomes a
    board that cannot be assembled, so this is the payload most worth
    checking against the real parser rather than a reading of it.

    Returns ``(payload, skipped_invalid)``. A pad with a blank
    designator is dropped, as a designator left out by mistake, and
    counted so the loss is reported instead of silently absorbed; an
    unplated hole, or a pad marked ``unnumbered`` (a fiducial), keeps it
    blank.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for p in pads:
        # Free-text fields are neutralised for the same reason as pins: a
        # designator or layer carrying ";", "=" or "~~" reshapes the
        # payload and lands the pad somewhere else.
        desig = _payload_safe(str(p.get("designator", "")).strip())
        # A non-plated mounting hole carries no designator in a land pattern.
        if not desig and not p.get("unnumbered") and not (
                p.get("hole_size") and _unplated(p.get("plated"))):
            skipped_invalid += 1
            continue
        fields = [
            f"designator={desig}",
            # Lengths unrounded, in ``units``: round() here quantised every
            # millimetre land pattern to whole mils before it left Python.
            f"x={format_length(p.get('x', 0))}",
            f"y={format_length(p.get('y', 0))}",
            f"x_size={format_length(p.get('x_size', length_in(units, 60)))}",
            f"y_size={format_length(p.get('y_size', length_in(units, 60)))}",
            f"hole_size={format_length(p.get('hole_size', 0))}",
            f"shape={_payload_safe(p.get('shape', 'rectangular'))}",
            f"corner_radius={_pad_corner_pct(p, units)}",
            f"rotation={_payload_safe(p.get('rotation', 0))}",
            f"layer={_payload_safe(p.get('layer', 'TopLayer'))}",
        ]
        # Optional, and only sent when the pad carries them, so every
        # payload without them is byte-identical to what it always was.
        for key in _OPTIONAL_PAD_LENGTHS:
            if p.get(key) is not None:
                fields.append(f"{key}={format_length(p[key])}")
        turn = _slot_rotation(p, units)
        if turn is not None:
            fields.append(f"hole_rotation={format_length(turn)}")
        if p.get("plated") is not None:
            fields.append(f"plated={'false' if _unplated(p['plated']) else 'true'}")
        op_strs.append(";".join(fields))
    return "~~".join(op_strs), skipped_invalid


def _unplated(plated: Any) -> bool:
    if plated is None:
        return False
    if isinstance(plated, str):
        return plated.strip().lower() in ("false", "0", "no")
    return not plated


def _slot_rotation(p: dict[str, Any], units: str) -> Optional[float]:
    """The slot's turn from the pad's X axis, or None for no slot.

    Altium runs a slot along the pad's X. A slot given without
    ``hole_rotation`` runs along the pad's longer side, so a pad taller
    than it is wide has its slot turned 90 degrees. A USB-C receptacle's
    shell pads (1.1 x 1.9 mm with a 1.4 mm slot, 1.1 x 1.6 mm with a
    1.1 mm one) came out with their slots across the pads.
    """
    try:
        hole = float(p.get("hole_size") or 0)
        slot = float(p.get("hole_length") or 0)
    except (TypeError, ValueError):
        return None
    if not (hole > 0 and slot > hole):
        return None
    if p.get("hole_rotation") is not None:
        return float(p["hole_rotation"])
    xs = float(p.get("x_size", length_in(units, 60)))
    ys = float(p.get("y_size", length_in(units, 60)))
    return 90.0 if ys > xs else 0.0


def _tracks_payload(tracks: list[dict[str, Any]], units: str = "mil",
                    problems: list[str] | None = None) -> tuple[str, int]:
    """The ``tracks`` batch payload, and how many entries were dropped.

    Shared by lib_add_footprint_tracks and the package footprint tool so
    the two cannot format a track differently. A track missing an
    endpoint is dropped and counted. A track whose keepout cannot be
    meant (see _keepout_restrictions) is dropped, counted, and its
    reason added to ``problems`` when a list is given.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for i, t in enumerate(tracks):
        if not all(k in t for k in ("x1", "y1", "x2", "y2")):
            skipped_invalid += 1
            continue
        keep = _keepout_op(t)
        if keep.startswith("!"):
            skipped_invalid += 1
            if problems is not None:
                problems.append(f"track {i}: {keep[1:]}")
            continue
        fields = [
            f"x1={format_length(t.get('x1', 0))}",
            f"y1={format_length(t.get('y1', 0))}",
            f"x2={format_length(t.get('x2', 0))}",
            f"y2={format_length(t.get('y2', 0))}",
            f"width={format_length(t.get('width', length_in(units, 10)))}",
            f"layer={_payload_safe(t.get('layer', 'TopOverlay'))}",
        ]
        op_strs.append(";".join(fields) + keep)
    return "~~".join(op_strs), skipped_invalid


def _pad_geometry_problem(reply: Any) -> str:
    """Why a library.get_pad_geometry reply is not a footprint, or ''.

    A footprint with no pads reads as an empty list and is a real
    answer; a refusal or a reply with no list at all is not.
    """
    if not isinstance(reply, dict):
        return f"the read returned {type(reply).__name__}, not a footprint"
    if reply.get("success") is False or (
            reply.get("error") and not isinstance(reply.get("pads"), list)):
        err = reply.get("error")
        if isinstance(err, dict):
            err = err.get("message") or err.get("code")
        return f"the read was refused: {err or 'no reason given'}"
    if not isinstance(reply.get("pads"), list):
        return "the read carried no pad list"
    return ""


def _unread_footprint(name: str, reason: str, code: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "reason": (f"could not read footprint {name!r}: {reason}. Nothing "
                   "was audited; check the name with lib_get_footprints"),
        "findings": [],
    }
    if code:
        out["error_code"] = code
    return out


#: Pad fields the batch handler writes only when present, all lengths in
#: the call's units: a slot length (above hole_size it makes a slotted
#: hole), and manual paste and solder mask expansions.
_OPTIONAL_PAD_LENGTHS = ("hole_length", "paste_expansion", "mask_expansion")


def _outline_fields(pts: Any) -> tuple[str, str]:
    """``points=...`` and, with arc edges, ``;arcs=...`` for one outline of
    ``[x, y]`` / ``[x, y, sweep]`` points, as the bridge reads a region;
    or ``("", problem)``. A closing point equal to the first is dropped."""
    try:
        verts = [(float(p[0]), float(p[1]),
                  float(p[2]) if len(p) > 2 else 0.0) for p in pts]
    except (TypeError, ValueError, IndexError, KeyError):
        return "", "points must be [x, y] or [x, y, sweep] numbers"
    if len(verts) > 3 and verts[0][:2] == verts[-1][:2]:
        verts = verts[:-1]
    if len(verts) < 3:
        return "", "needs at least three points"
    arcs: list[str] = []
    for k, (x, y, sweep) in enumerate(verts):
        if not sweep:
            continue
        nx, ny, _ = verts[(k + 1) % len(verts)]
        arc = _edge_arc(x, y, nx, ny, sweep)
        if isinstance(arc, str):
            return "", f"point {k}: {arc}"
        cx, cy, r, a1, a2 = arc
        arcs.append(f"{k + 1},{format_length(cx)},{format_length(cy)},"
                    f"{format_length(r)},{_angle_text(a1)},{_angle_text(a2)}")
    fields = "points=" + "/".join(f"{format_length(x)},{format_length(y)}"
                                  for x, y, _ in verts)
    if arcs:
        fields += ";arcs=" + "/".join(arcs)
    return fields, ""


def _outline_polygon(pts: list) -> list[tuple[float, float]]:
    """The outline as a polygon: arc edges ([x, y, sweep]) walked in
    short steps, so a point can be tested against the copper they bound."""
    verts = [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)
             for p in pts]
    if len(verts) > 3 and verts[0][:2] == verts[-1][:2]:
        verts = verts[:-1]
    poly: list[tuple[float, float]] = []
    for k, (x, y, sweep) in enumerate(verts):
        poly.append((x, y))
        if not sweep:
            continue
        nx, ny, _ = verts[(k + 1) % len(verts)]
        arc = _edge_arc(x, y, nx, ny, sweep)
        if isinstance(arc, str):
            continue
        cx, cy = arc[0], arc[1]
        steps = max(2, int(abs(sweep) // 10))
        for s in range(1, steps):
            a = math.radians(sweep * s / steps)
            dx, dy = x - cx, y - cy
            poly.append((cx + dx * math.cos(a) - dy * math.sin(a),
                         cy + dx * math.sin(a) + dy * math.cos(a)))
    return poly


def _inside(poly: list[tuple[float, float]], x: float, y: float) -> bool:
    """Whether (x, y) lies inside the polygon (even-odd rule)."""
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _edge_distance(poly: list[tuple[float, float]], x: float, y: float) -> float:
    """Distance from (x, y) to the nearest edge of the polygon."""
    best = math.inf
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        dx, dy = x2 - x1, y2 - y1
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy)
                                                 / (dx * dx + dy * dy)))
        best = min(best, math.hypot(x - x1 - t * dx, y - y1 - t * dy))
    return best


def _depth(poly: list[tuple[float, float]], x: float, y: float) -> float:
    """How deep (x, y) lies in the copper: its distance to the outline,
    negative outside it."""
    d = _edge_distance(poly, x, y)
    return d if _inside(poly, x, y) else -d


def _deepest_point(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """The point of the polygon farthest from its outline (the pole of
    inaccessibility), by a grid search narrowed round the best cell."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    best = ((x0 + x1) / 2, (y0 + y1) / 2)
    best_d = _depth(poly, *best)
    for _ in range(12):
        for i in range(25):
            for j in range(25):
                x = x0 + (x1 - x0) * (i + 0.5) / 25
                y = y0 + (y1 - y0) * (j + 0.5) / 25
                d = _depth(poly, x, y)
                if d > best_d:
                    best, best_d = (x, y), d
        wx, wy = (x1 - x0) / 5, (y1 - y0) / 5
        x0, x1, y0, y1 = best[0] - wx, best[0] + wx, best[1] - wy, best[1] + wy
    return best


def _area_centroid(poly: list[tuple[float, float]]) -> Optional[tuple[float, float]]:
    area = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        cross = x1 * y2 - x2 * y1
        area += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(area) < 1e-12:
        return None
    return cx / (3 * area), cy / (3 * area)


def _custom_anchor(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """Where a custom pad's anchor goes when none is given: inside the
    copper, since a track is routed to it. The middle of the outline's
    box when it is well inside, else the area centroid when that is,
    else the point deepest in the copper: a U, C or L has its box middle
    in the notch."""
    deepest = _deepest_point(poly)
    enough = 0.5 * _depth(poly, *deepest)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    for point in (((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2),
                  _area_centroid(poly)):
        if point is not None and _depth(poly, *point) >= enough:
            return point
    return deepest


def round_outline(pts: Any, corner_radius: float = 0.0,
                  inside_radius: float = 0.0) -> tuple[list, str]:
    """An outline of plain corners with every convex corner rounded to
    ``corner_radius`` and every concave one to ``inside_radius``.

    A corner becomes the two points where the fillet meets its edges, the
    first carrying the fillet's sweep: the turn at that corner, positive
    for a left turn. Convex and concave are judged against the outline's
    own direction, either way round. Returns ``(points, problem)``; an
    edge too short for the fillets at its two ends is refused, naming the
    edge and the largest radii of each kind that fit there.
    """
    try:
        verts = [(float(p[0]), float(p[1])) for p in pts]
        if any(len(p) > 2 and float(p[2]) for p in pts):
            return [], "corner rounding takes an outline of plain corners, no sweeps"
    except (TypeError, ValueError, IndexError, KeyError):
        return [], "points must be [x, y] numbers"
    if len(verts) > 3 and verts[0] == verts[-1]:
        verts = verts[:-1]
    n = len(verts)
    if n < 3:
        return [], "needs at least three points"
    if corner_radius < 0 or inside_radius < 0:
        return [], "corner_radius and inside_radius are 0 or more"
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(verts, verts[1:] + verts[:1]))
    if abs(area) < 1e-12:
        return [], "the outline encloses no area"
    corners = []          # per vertex: (tangent distance, sweep, kind, radius)
    for k, (x, y) in enumerate(verts):
        px, py = verts[k - 1]
        nx, ny = verts[(k + 1) % n]
        ax, ay, bx, by = px - x, py - y, nx - x, ny - y
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        if la == 0 or lb == 0:
            return [], f"point {k} repeats its neighbour"
        cross = (x - px) * (ny - y) - (y - py) * (nx - x)
        cos_t = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
        theta = math.acos(cos_t)                      # angle inside the corner
        convex = cross * area > 0
        r = corner_radius if convex else inside_radius
        if abs(cross) < 1e-12 or r == 0:
            corners.append((0.0, 0.0, "convex" if convex else "concave", r))
            continue
        turn = 180.0 - math.degrees(theta)
        corners.append((r / math.tan(theta / 2), math.copysign(turn, cross),
                        "convex" if convex else "concave", r))
    for k in range(n):
        x1, y1 = verts[k]
        x2, y2 = verts[(k + 1) % n]
        length = math.hypot(x2 - x1, y2 - y1)
        need = corners[k][0] + corners[(k + 1) % n][0]
        if need > length + 1e-9:
            f = length / need
            kinds = {corners[k][2], corners[(k + 1) % n][2]}
            parts = []
            if "convex" in kinds and corner_radius:
                parts.append(f"corner_radius {format_length(corner_radius * f)}")
            if "concave" in kinds and inside_radius:
                parts.append(f"inside_radius {format_length(inside_radius * f)}")
            fit = " and ".join(parts)
            return [], (f"edge {k} (point {k} to point {(k + 1) % n}) is "
                        f"{format_length(length)} long, too short for the fillets "
                        f"at its ends; it takes {fit} at most")
    out: list = []
    for k, (x, y) in enumerate(verts):
        t, sweep = corners[k][0], corners[k][1]
        if t == 0:
            out.append([x, y])
            continue
        px, py = verts[k - 1]
        nx, ny = verts[(k + 1) % n]
        la, lb = math.hypot(px - x, py - y), math.hypot(nx - x, ny - y)
        out.append([x + (px - x) / la * t, y + (py - y) / la * t, sweep])
        out.append([x + (nx - x) / lb * t, y + (ny - y) / lb * t])
    return out, ""


def _custom_pads_payload(pads: list[dict[str, Any]],
                         board: bool = False) -> tuple[str, list[str]]:
    """The ``pads`` payload for library.add_footprint_custom_pads, or with
    ``board`` for pcb.place_custom_pads: each pad's designator, layer,
    anchor x, y (default: inside the copper, see _custom_anchor) and
    outline, and on a board its net. A footprint pad needs a designator; a
    board pad may have none. Returns ``(payload, problems)``."""
    ops: list[str] = []
    problems: list[str] = []
    for i, pad in enumerate(pads):
        if not isinstance(pad, dict):
            problems.append(f"custom pad {i} is not an object")
            continue
        given_name = str(pad.get("designator") or pad.get("name") or "").strip()
        if not given_name and not board:
            problems.append(f"custom pad {i} has no designator")
            continue
        name = given_name or str(i)
        outline = pad.get("outline")
        if pad.get("corner_radius_length") or pad.get("inside_radius"):
            try:
                radii = (float(pad.get("corner_radius_length") or 0),
                         float(pad.get("inside_radius") or 0))
            except (TypeError, ValueError):
                problems.append(f"custom pad {name}: corner_radius_length and "
                                "inside_radius are numbers")
                continue
            outline, problem = round_outline(outline, *radii)
            if problem:
                problems.append(f"custom pad {name}: {problem}")
                continue
        fields, problem = _outline_fields(outline)
        if problem:
            problems.append(f"custom pad {name}: outline {problem}")
            continue
        poly = _outline_polygon(outline)
        try:
            given = pad.get("x") is not None or pad.get("y") is not None
            if given:
                x, y = float(pad["x"]), float(pad["y"])
            else:
                x, y = _custom_anchor(poly)
        except (TypeError, ValueError, KeyError):
            problems.append(f"custom pad {name}: x and y are numbers, both given")
            continue
        if given and not _inside(poly, x, y):
            problems.append(f"custom pad {name}: the anchor ({format_length(x)}, "
                            f"{format_length(y)}) is outside the outline; a track "
                            "is routed to it, so it goes inside the copper (leave "
                            "x and y out to have it put there)")
            continue
        hole = ""
        if pad.get("hole_size"):
            try:
                size = float(pad["hole_size"])
            except (TypeError, ValueError):
                problems.append(f"custom pad {name}: hole_size is a number")
                continue
            if size <= 0 or _depth(poly, x, y) < size / 2:
                problems.append(f"custom pad {name}: the hole ({format_length(size)} "
                                "across at the anchor) does not lie inside the copper")
                continue
            hole = f";hole_size={format_length(size)}"
        layer = str(pad.get("layer") or "TopLayer").strip()
        net = ""
        if board and str(pad.get("net") or "").strip():
            net = f";net={_payload_safe(str(pad['net']).strip())}"
        ops.append(f"designator={_payload_safe(given_name)};layer={_payload_safe(layer)};"
                   f"x={format_length(x)};y={format_length(y)}{hole}{net};{fields}")
    return "~~".join(ops), problems


def _regions_payload(regions: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``regions`` batch payload for library.add_footprint_regions.

    Each region is ``{"layer": ..., "points": [[x, y], ...]}``; points go
    out as ``x,y`` pairs joined by ``/``, unrounded. A point given as
    ``[x, y, sweep]`` makes the edge from it to the next point a true arc
    of ``sweep`` degrees, counterclockwise when positive; those edges go
    out in an ``arcs`` field as ``index,cx,cy,radius,angle1,angle2``, the
    index 1-based and the angles Altium's, which always run
    counterclockwise from angle1 to angle2. Returns ``(payload,
    problems)``: a region with no layer, fewer than three numeric points
    or an arc that cannot be drawn is named in ``problems`` and left out,
    never sent with a guessed layer or a point read as zero.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, region in enumerate(regions or []):
        if not isinstance(region, dict):
            problems.append(f"region {i} is not an object")
            continue
        layer = str(region.get("layer") or "").strip()
        if not layer:
            problems.append(f"region {i} has no layer")
            continue
        fields, problem = _outline_fields(region.get("points"))
        if problem:
            problems.append(f"region {i} {problem}")
            continue
        op = f"layer={_payload_safe(layer)};{fields}"
        keep = _keepout_op(region)
        if keep.startswith("!"):
            problems.append(f"region {i}: {keep[1:]}")
            continue
        ops.append(op + keep)
    return "~~".join(ops), problems


#: What a keepout track, arc, fill or region can keep out, in the words the
#: lib_add_footprint_* tools take and lib_get_footprint_primitives reports:
#: Altium's Keepout Restrictions (Copper, Track, Via, SMD Pad, TH Pad).
KEEPOUT_RESTRICTIONS = ("copper", "track", "via", "smd_pad", "th_pad")


def _keepout_restrictions(item: dict[str, Any]) -> list[str] | str:
    """An item's keepout restrictions to send, ``[]`` for a plain one.

    For a track, arc, fill or region. ``keepout`` true makes it a
    keepout; ``keepout_for`` lists what
    it keeps out, all five restrictions when it is left out. Restrictions
    without ``keepout`` true, an unknown or empty restriction list, or a
    ``keepout`` that is not a boolean are refused with the reason, never
    sent as a plain region.
    """
    keep = item.get("keepout", False)
    wanted = item.get("keepout_for")
    if not isinstance(keep, bool):
        return "keepout must be true or false"
    if not keep:
        if wanted:
            return "keepout_for needs keepout true"
        return []
    if wanted is None:
        return list(KEEPOUT_RESTRICTIONS)
    if isinstance(wanted, str) or not isinstance(wanted, (list, tuple)):
        return "keepout_for must be a list"
    words = [str(w).strip().lower() for w in wanted]
    unknown = [w for w in words if w not in KEEPOUT_RESTRICTIONS]
    if unknown or not words:
        return ("keepout_for must name one or more of "
                + ", ".join(KEEPOUT_RESTRICTIONS))
    # Altium's order, each once.
    return [w for w in KEEPOUT_RESTRICTIONS if w in words]


def _keepout_op(item: dict[str, Any]) -> str:
    """The batch fields that make ``item`` a keepout: ``""`` for a plain
    item, ``";keepout=1;keepout_for=..."`` for a keepout, or the reason
    it is refused prefixed with ``"!"``."""
    keep = _keepout_restrictions(item)
    if isinstance(keep, str):
        return "!" + keep
    return f";keepout=1;keepout_for={','.join(keep)}" if keep else ""


def _edge_arc(x1: float, y1: float, x2: float, y2: float,
              sweep: float) -> tuple[float, float, float, float, float] | str:
    """The circle of an edge drawn as an arc from (x1, y1) to (x2, y2)
    that sweeps ``sweep`` degrees, counterclockwise when positive.

    Returns ``(cx, cy, radius, angle1, angle2)`` with the angles in
    Altium's sense, counterclockwise from angle1 to angle2 and each in
    [0, 360), so a clockwise edge has its start at angle2. Returns the
    reason as a string when there is no such arc.
    """
    if not math.isfinite(sweep) or abs(sweep) >= 360:
        return f"sweep {sweep:g} must be between -360 and 360 degrees"
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord == 0:
        return "an arc needs its end point apart from its start"
    half = math.radians(abs(sweep)) / 2
    radius = chord / (2 * math.sin(half))
    # The centre sits on the chord's perpendicular bisector, on the left
    # of the travel for a counterclockwise arc under 180 degrees and on
    # the right past it; cos(half) changes sign at 180 and does both.
    offset = radius * math.cos(half) * (1 if sweep > 0 else -1)
    cx = (x1 + x2) / 2 - dy / chord * offset
    cy = (y1 + y2) / 2 + dx / chord * offset
    start = math.degrees(math.atan2(y1 - cy, x1 - cx)) % 360
    end = math.degrees(math.atan2(y2 - cy, x2 - cx)) % 360
    if sweep > 0:
        return cx, cy, radius, start, end
    return cx, cy, radius, end, start


def _mils(value: Any) -> str:
    """A length in mils for the wire: whole numbers as integers, the rest
    to 1e-4 mil, which is one Altium internal unit."""
    v = float(value)
    if v.is_integer():
        return str(int(v))
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _angle_text(deg: float) -> str:
    """An angle for the wire: ten decimals, trailing zeros dropped, and a
    value that rounds to 360 sent as 0."""
    text = f"{round(deg, 10) % 360:.10f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _fills_payload(fills: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``fills`` batch payload for library.add_footprint_fills.

    Each fill is ``{"layer": ..., "x1": .., "y1": .., "x2": .., "y2": ..}``
    with an optional ``rotation`` in degrees, corners unrounded. Returns
    ``(payload, problems)``: a fill with no layer, a corner that is not a
    number, or no area is named in ``problems`` and left out, never sent
    with a guessed layer or a corner read as zero.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, fill in enumerate(fills or []):
        if not isinstance(fill, dict):
            problems.append(f"fill {i} is not an object")
            continue
        layer = str(fill.get("layer") or "").strip()
        if not layer:
            problems.append(f"fill {i} has no layer")
            continue
        try:
            x1, y1, x2, y2 = (float(fill[k]) for k in ("x1", "y1", "x2", "y2"))
            rotation = float(fill.get("rotation") or 0)
        except (TypeError, ValueError, KeyError):
            problems.append(f"fill {i} needs numeric x1, y1, x2, y2")
            continue
        if x1 == x2 or y1 == y2:
            problems.append(f"fill {i} has no area")
            continue
        op = (f"layer={_payload_safe(layer)};x1={format_length(x1)};"
              f"y1={format_length(y1)};x2={format_length(x2)};"
              f"y2={format_length(y2)}")
        if rotation:
            op += f";rotation={format_length(rotation)}"
        keep = _keepout_op(fill)
        if keep.startswith("!"):
            problems.append(f"fill {i}: {keep[1:]}")
            continue
        ops.append(op + keep)
    return "~~".join(ops), problems


# Optional solder mask fields a via may be created with.
_VIA_MASK_FLAGS = ("tenting_top", "tenting_bottom", "mask_from_hole_edge",
                   "mask_separate")
_VIA_MASK_LENGTHS = ("mask_expansion", "mask_bottom_expansion")


def _via_mask_fields(via: dict[str, Any]) -> str | None:
    """The ``;key=value`` tail of a via's optional mask fields and its
    IPC-4761 ``structure_type`` (sent as its number), or None when one of
    them is not what it may hold (a flag must be a bool, an expansion a
    number, the type 0 to 12 or a type name)."""
    tail = ""
    for key in _VIA_MASK_FLAGS:
        if key in via:
            if not isinstance(via[key], bool):
                return None
            tail += f";{key}={'true' if via[key] else 'false'}"
    for key in _VIA_MASK_LENGTHS:
        if key in via:
            try:
                tail += f";{key}={format_length(float(via[key]))}"
            except (TypeError, ValueError):
                return None
    if "structure_type" in via:
        try:
            tail += f";structure_type={via_structure_number(via['structure_type'])}"
        except ValueError:
            return None
    return tail


def _vias_payload(vias: list[dict[str, Any]], size: float,
                  hole_size: float) -> tuple[str, list[str]]:
    """The ``vias`` batch payload for library.add_footprint_vias.

    Each via is ``{"x": .., "y": ..}`` with an optional ``size`` and
    ``hole_size`` (the call's defaults otherwise) and the optional mask
    fields of _via_mask_fields. A via that is not numeric, whose hole is
    not inside its diameter, or with a bad mask field is named in the
    problems and left out.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, via in enumerate(vias or []):
        if not isinstance(via, dict):
            problems.append(f"via {i} is not an object")
            continue
        try:
            x, y = float(via["x"]), float(via["y"])
            d = float(via.get("size", size))
            h = float(via.get("hole_size", hole_size))
        except (TypeError, ValueError, KeyError):
            problems.append(f"via {i} needs numeric x and y")
            continue
        if not 0 < h < d:
            problems.append(f"via {i} needs 0 < hole_size < size")
            continue
        mask = _via_mask_fields(via)
        if mask is None:
            problems.append(f"via {i}: tenting_* / mask_from_hole_edge / "
                            "mask_separate take true or false, the "
                            "expansions a number, structure_type 0 to 12 "
                            "or a type name")
            continue
        ops.append(f"x={format_length(x)};y={format_length(y)};"
                   f"size={format_length(d)};hole_size={format_length(h)}"
                   + mask)
    return "~~".join(ops), problems


def _bodies_payload(bodies: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The ``bodies`` batch payload for library.add_footprint_bodies.

    Each body is ``{"points": [[x, y], ...], "overall_height": ..}`` with
    optional ``standoff_height``, ``layer``, ``identifier``, ``color``
    (an Altium TColor integer) and ``opacity`` (0 to 1). A body with
    fewer than three numeric points, or heights that do not satisfy
    0 <= standoff < overall, is named in the problems and left out.
    """
    ops: list[str] = []
    problems: list[str] = []
    for i, body in enumerate(bodies or []):
        if not isinstance(body, dict):
            problems.append(f"body {i} is not an object")
            continue
        try:
            pts = [(float(p["x"]), float(p["y"])) if isinstance(p, dict)
                   else (float(p[0]), float(p[1]))
                   for p in body.get("points") or []]
            overall = float(body["overall_height"])
            standoff = float(body.get("standoff_height") or 0)
        except (TypeError, ValueError, KeyError, IndexError):
            problems.append(f"body {i} needs numeric points and overall_height")
            continue
        if len(pts) < 3:
            problems.append(f"body {i} needs three or more points")
            continue
        if not 0 <= standoff < overall:
            problems.append(f"body {i} needs 0 <= standoff_height < overall_height")
            continue
        op = ("points=" + "/".join(f"{format_length(x)},{format_length(y)}"
                                   for x, y in pts)
              + f";overall_height={format_length(overall)}"
              + f";standoff_height={format_length(standoff)}")
        for key in ("layer", "identifier"):
            if body.get(key):
                op += f";{key}={_payload_safe(str(body[key]))}"
        if body.get("color") is not None:
            op += f";color={int(body['color'])}"
        if body.get("opacity") is not None:
            op += f";opacity={min(max(float(body['opacity']), 0.0), 1.0)}"
        ops.append(op)
    return "~~".join(ops), problems


#: What lib_add_pins reads off a pin.
_PIN_KEYS = frozenset({
    "designator", "name", "x", "y", "length", "rotation", "electrical_type",
    "hidden", "owner_part_id", "symbol_outer_edge", "symbol_inner_edge",
    "show_name", "show_designator", "display_mode"})


def _unread_pin_keys(pins: list[Any]) -> str:
    """Why a list of pins is refused for a key nothing reads, or ''.

    A dropped key gives a pin that is not what was asked for and a reply
    that says added: five pins given ``orientation`` 90 and 270 all landed
    pointing right. That word gets its own line, since lib_get_pin_list
    and obj_query both use it, counted 0 to 3.
    """
    for i, pin in enumerate(pins):
        unread = sorted(str(k) for k in pin if k not in _PIN_KEYS) \
            if isinstance(pin, dict) else []
        if not unread:
            continue
        hint = ("; a pin is turned with rotation, in degrees: 0 right, 90 up, "
                "180 left, 270 down" if "orientation" in unread else "")
        return (f"pins[{i}] ({pin.get('designator', '?')}) has no key "
                f"{', '.join(unread)}{hint}. It takes "
                f"{', '.join(sorted(_PIN_KEYS))}. Nothing was added")
    return ""


def _pins_payload(pins: list[dict[str, Any]],
                  pins_on_part: Optional[int] = None,
                  grid: int = _SCHEMATIC_GRID_MILS) -> tuple[str, int]:
    """Build the ``pins`` batch payload, and count what was dropped.

    Extracted so the exact string Pascal will parse can be produced
    without a bridge. The grammar is unforgiving -- operations split on
    "~~", fields on ";", key and value on the FIRST "=" -- and the
    cross-validation suite now runs this output through the real
    ``GetBatchField`` compiled by FPC, which is the only way to know the
    sanitiser and the parser agree rather than merely look like they do.

    Returns ``(payload, skipped_invalid)``. lib_add_footprint_pads drops
    blank designators the same way, so the count is reported, never
    silently absorbed.
    """
    op_strs: list[str] = []
    skipped_invalid = 0
    for p in pins:
        desig = _payload_safe(str(p.get("designator", "")).strip())
        name = _payload_safe(str(p.get("name", "")).strip())
        if not desig:
            skipped_invalid += 1
            continue
        fields = [
            f"designator={desig}",
            f"name={name}",
            f"x={_snap_grid(round(p.get('x', 0)), grid)}",
            f"y={_snap_grid(round(p.get('y', 0)), grid)}",
            f"length={_snap_grid(round(p.get('length', 200)), grid)}",
            f"rotation={round(p.get('rotation', 0))}",
            f"electrical_type="
            f"{_payload_safe(p.get('electrical_type', 'passive'))}",
            f"hidden={'true' if p.get('hidden') else 'false'}",
        ]
        part_no = p["owner_part_id"] if p.get("owner_part_id") is not None else pins_on_part
        if part_no is not None:
            fields.append("owner_part_id=" + str(int(part_no)))
        if p.get("display_mode") is not None:
            fields.append("display_mode=" + str(int(p["display_mode"])))
        # IEEE edge decorations. Omitted entirely when unset, because a
        # fresh pin already carries eNoSymbol and the Pascal only writes
        # the property when the field is present, which keeps every
        # existing caller's payload byte-identical.
        for key in ("symbol_outer_edge", "symbol_inner_edge"):
            value = p.get(key)
            if value not in (None, ""):
                fields.append(f"{key}={_payload_safe(value)}")
        # Label visibility is tri-state on the wire: absent leaves
        # Altium's default alone, so False has to survive as the string
        # "false" rather than being folded into "not set".
        for key in ("show_name", "show_designator"):
            if p.get(key) is not None:
                fields.append(f"{key}={'true' if p[key] else 'false'}")
        op_strs.append(";".join(fields))
    return "~~".join(op_strs), skipped_invalid


def _safe_filename(name: str, fallback: str = "part") -> str:
    """Thin alias for the shared importer helper.

    Kept as a name so existing call sites and their tests do not move;
    the implementation lives in libimport._names so the providers and the
    EasyEDA importer cannot drift apart on which characters are illegal.
    """
    from ..libimport._names import safe_filename

    return safe_filename(name, fallback)


#: Symbols asked for in one pin-list request. An IC runs to hundreds of
#: pins, so a whole library in one reply would grow without bound.
PIN_LIST_CHUNK = 25


async def read_pin_lists(bridge, names: list[str]) -> dict[str, dict]:
    """The pins of several symbols of the library in front, in one request
    per PIN_LIST_CHUNK of them.

    Each name maps to what a single read answers ({"count", "component",
    "pins"}) or to {"success": False, "error": ...}. A name holding the
    list's separator, and every name when Altium's scripts predate the
    list read, is read on its own.
    """
    from ..bridge.exceptions import AltiumError

    async def one(name: str) -> dict:
        try:
            reply = await bridge.send_command_async(
                "library.get_pin_list", {"component_name": name})
        except AltiumError as exc:
            return {"success": False, "error": str(exc)}
        return reply if isinstance(reply, dict) else {
            "success": False, "error": f"unexpected reply: {reply!r}"}

    wanted = list(dict.fromkeys(n for n in names if n))
    out: dict[str, dict] = {}
    listed = [n for n in wanted if "|" not in n]
    for start in range(0, len(listed), PIN_LIST_CHUNK):
        chunk = listed[start:start + PIN_LIST_CHUNK]
        if len(chunk) == 1:
            out[chunk[0]] = await one(chunk[0])
            continue
        try:
            reply = await bridge.send_command_async(
                "library.get_pin_list", {"component_names": "|".join(chunk)})
        except AltiumError as exc:
            for n in chunk:
                out[n] = {"success": False, "error": str(exc)}
            continue
        entries = reply.get("components") if isinstance(reply, dict) else None
        if not isinstance(entries, list) or len(entries) != len(chunk):
            for n in chunk:                      # scripts without the list read
                out[n] = await one(n)
            continue
        for n, entry in zip(chunk, entries):
            if not isinstance(entry, dict) or entry.get("error"):
                err = entry.get("error") if isinstance(entry, dict) else entry
                out[n] = {"success": False, "error": str(err)}
            else:
                out[n] = entry
    for n in wanted:
        if n not in out:
            out[n] = await one(n)
    return out


def _pin_list_reply(result: Any, output_path: str, inline_limit: int) -> Any:
    """A pin-list read as lib_get_pin_list answers it: spilled to a file
    when long, and tagged with the datasheet reminder."""
    if not isinstance(result, dict) or result.get("success") is False:
        return result
    comp = str(result.get("component") or "").strip()
    pins = result.get("pins")
    if isinstance(pins, list) and (
            output_path or (inline_limit and len(pins) > inline_limit)):
        result = _spill_pin_list(result, pins, comp, output_path)
    explicit = ([{"manufacturer": "", "part_number": comp, "designators": ""}]
                if comp else [])
    return tag_response(result, explicit_parts=explicit,
                        context="lib_get_pin_list")


def _spill_pin_list(result, pins, comp, output_path):
    """Write the full pin array to JSON and summarise what is left.

    A pin list that overflows the conversation is not merely awkward: the
    client decides what survives, so the answer becomes environment
    dependent. Writing the whole thing and returning a summary makes the
    outcome the same everywhere, and the file is the more useful artefact
    for the job people actually do with it, which is a field-by-field
    comparison against the datasheet pin table.

    The summary carries the two distributions worth eyeballing: pins per
    part, and electrical type. Both are the checks that catch a symbol
    built from a mis-transcribed table.
    """
    import json
    from collections import Counter
    from pathlib import Path

    per_part = Counter()
    per_type = Counter()
    for pin in pins:
        if not isinstance(pin, dict):
            continue
        per_part[str(pin.get("owner_part_id", ""))] += 1
        per_type[str(pin.get("electrical_type", ""))] += 1

    if output_path:
        target = Path(output_path)
    else:
        safe = "".join(c if c.isalnum() or c in "-_." else "_"
                       for c in (comp or "symbol"))
        target = Path(get_bridge().config.workspace_dir) / f"pins_{safe}.json"

    written = ""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(pins, indent=1), encoding="utf-8")
        written = str(target)
    except OSError as exc:
        # Never lose the data because the file could not be written.
        # Returning it inline is worse than a file and better than
        # nothing, and the reason has to travel with it.
        out = dict(result)
        out["spill_error"] = f"could not write {target}: {exc}"
        return out

    out = {k: v for k, v in result.items() if k != "pins"}
    out["pins_path"] = written
    out["summary"] = {
        "pins": len(pins),
        "per_part": dict(sorted(per_part.items())),
        "per_electrical_type": dict(sorted(per_type.items())),
    }
    out["note"] = (
        f"{len(pins)} pins written to {written}. Read or diff that file "
        f"directly; it is not summarised further here."
    )
    return out


#: What lib_get_footprint_primitives reads, as its ``kinds`` names them.
_PRIMITIVE_KINDS = ("track", "arc", "region", "fill", "text", "via", "body")


def _primitive_kinds(kinds: str) -> tuple[str, list[str]]:
    """``kinds`` as the script reads it (``a|b``), and the words it would
    not know. The script matches whole singular words between ``|``; any
    other word matched nothing, so ``"regions,texts"`` read no region and
    no text and the reply looked like a footprint that has none."""
    words = [w.strip().lower() for w in
             str(kinds or "").replace(",", "|").replace(";", "|").split("|")]
    known, unknown = [], []
    for w in (w for w in words if w):
        one = {"bodies": "body"}.get(w, w[:-1] if w.endswith("s") else w)
        if w in _PRIMITIVE_KINDS:
            one = w
        if one in _PRIMITIVE_KINDS:
            if one not in known:
                known.append(one)
        else:
            unknown.append(w)
    return "|".join(known), unknown


#: Installed library kinds lib_search cannot read, and why, as
#: library.get_installed_libraries names them.
_UNSEARCHED_KINDS = {
    "database": "a database library (DbLib) keeps its parts as rows in a "
                "database; lib_search reads it only with include_dblibs on, "
                "and lib_dblib_search reads it directly",
    "query": "a query library (SVN DbLib) keeps its parts as rows in a "
             "database, which this search does not read",
    "integrated": "an integrated library (IntLib) is a compiled package; this "
                  "search reads only open .SchLib files",
    "design_items": "workspace components are not in a file this search reads",
}


async def _search_coverage(bridge, library_path) -> dict[str, Any]:
    """What a lib_search looked through, and what it could not.

    An empty search used to read as "no such part" whatever was installed:
    a user with a database library got 0 hits and no hint that the DbLib
    was never opened. The search walks the open .SchLib documents, which
    the open-documents list names exactly; the installed list names the
    rest. Either read failing leaves its field None rather than failing
    the search.
    """
    if library_path:
        return {"libraries_searched": [library_path], "libraries_searched_count": 1}
    out: dict[str, Any] = {}
    searched: list[str] = []
    try:
        docs = await bridge.send_command_async("application.get_open_documents")
        rows = docs if isinstance(docs, list) else (
            (docs or {}).get("result") or (docs or {}).get("documents") or [])
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            path = str(row.get("file_path") or "")
            kind = str(row.get("document_kind") or "").upper()
            if (kind == "SCHLIB" or path.upper().endswith(".SCHLIB")) and path.lower() not in seen:
                seen.add(path.lower())
                searched.append(path)
        out["libraries_searched"] = searched
        out["libraries_searched_count"] = len(searched)
    except Exception:  # noqa: BLE001 - coverage is a report, never a failure
        out["libraries_searched"] = None
    try:
        inst = await bridge.send_command_async(
            "library.get_installed_libraries", {"with_counts": "false"})
        libs = (inst.get("libraries") or []) if isinstance(inst, dict) else []
        open_paths = {p.lower() for p in searched}
        skipped = []
        for lib in libs:
            if not isinstance(lib, dict):
                continue
            path = str(lib.get("library_path") or "")
            kind = str(lib.get("library_type") or "unknown")
            if kind == "unknown" and is_dblib_path(path):
                # Installed but missing from the available list, which is
                # how the type gets lost; the file is still a DbLib.
                kind = "database"
            reason = _UNSEARCHED_KINDS.get(kind)
            if reason is None and path.upper().endswith(".SCHLIB") and path.lower() not in open_paths:
                reason = ("an installed .SchLib that is not open; open it, or pass "
                          "library_path, to search it")
            if reason:
                skipped.append({"library_path": path, "library_type": kind, "reason": reason})
        out["not_searched"] = skipped
        out["not_searched_count"] = len(skipped)
        note = _coverage_note(len(searched), 0, skipped)
        if note:
            out["coverage_note"] = note
    except Exception:  # noqa: BLE001
        out["not_searched"] = None
    return out


def _coverage_note(schlib_count: int, dblib_count: int, skipped: list) -> "str | None":
    """The sentence that stops an empty search reading as "no such part"."""
    if not skipped:
        return None
    kinds = sorted({str(s.get("library_type")) for s in skipped})
    what = f"{schlib_count} open .SchLib file(s)"
    if dblib_count:
        what += (f" and {dblib_count} database "
                 f"librar{'y' if dblib_count == 1 else 'ies'}")
    else:
        what += " only"
    n = len(skipped)
    return (f"Searched {what}. {n} installed librar{'y' if n == 1 else 'ies'} "
            f"({', '.join(kinds)}) were not searched, so an empty result is not "
            "evidence that a part is absent from them.")


#: One DbLib search reads table rows over ADO. A network database or a
#: large table takes far longer than the file reads the other tools wait
#: on, so it gets its own, longer, bound.
_DBLIB_TIMEOUT = 120.0


async def _query_one_dblib(bridge, library_path: str, query: str,
                           limit: int) -> dict[str, Any]:
    """One database library searched by library.query_dblib, redacted."""
    reply = await bridge.send_command_async(
        "library.query_dblib",
        {"library_path": library_path, "query": query, "limit": str(limit)},
        timeout=_DBLIB_TIMEOUT)
    return redact_reply(reply) if isinstance(reply, dict) else {}


def _dblib_summary(path: str, reply: dict[str, Any]) -> dict[str, Any]:
    """What one DbLib search covered, for ``dblib_searches``."""
    libs = reply.get("libraries") or []
    lib = libs[0] if libs and isinstance(libs[0], dict) else {}
    return {
        "library_path": path,
        "searched": bool(lib.get("searched")),
        "error": lib.get("error"),
        "count": reply.get("count", 0),
        "truncated": bool(reply.get("truncated")),
        "rows_scanned": reply.get("rows_scanned"),
        "scan_capped": bool(reply.get("scan_capped")),
        "tables_searched": lib.get("tables_searched") or [],
        "tables_failed": lib.get("tables_failed") or [],
    }


async def _search_dblibs(bridge, result: dict[str, Any], query: str,
                         limit: int, include_dblibs: bool) -> None:
    """Fold the installed database libraries into a lib_search reply.

    Each DbLib that _search_coverage listed under ``not_searched`` is
    searched in turn with what is left of ``limit``. Its rows join
    ``results`` marked ``source: "dblib"`` and its path moves to
    ``libraries_searched``. A DbLib that is switched off, crowded out by
    the limit, or that fails stays under ``not_searched`` with that
    reason: a DbLib never fails the search, and an unread one is never
    reported as read.
    """
    skipped = result.get("not_searched")
    if not isinstance(skipped, list):
        return
    results = result.setdefault("results", [])
    searched = result.get("libraries_searched")
    schlib_count = len(searched) if isinstance(searched, list) else 0
    truncated = bool(result.get("truncated"))
    remaining: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    dblibs_read = 0
    for entry in skipped:
        if not isinstance(entry, dict) or entry.get("library_type") != "database":
            remaining.append(entry)
            continue
        path = str(entry.get("library_path") or "")
        if not include_dblibs:
            remaining.append({**entry, "reason": (
                "a database library (DbLib), skipped because include_dblibs "
                "is off; turn it on, or use lib_dblib_search")})
            continue
        room = limit - len(results)
        if room <= 0:
            truncated = True
            remaining.append({**entry, "reason": (
                "a database library (DbLib) left unsearched because the result "
                "limit was reached first; raise limit or use lib_dblib_search")})
            continue
        try:
            reply = await _query_one_dblib(bridge, path, query, room)
        except Exception as exc:  # noqa: BLE001 - one DbLib never fails the search
            remaining.append({**entry, "reason": (
                "a database library (DbLib) whose search failed: "
                + redact_connection_text(str(exc))[:300])})
            continue
        summary = _dblib_summary(path, reply)
        summaries.append(summary)
        if not summary["searched"]:
            remaining.append({**entry, "reason": (
                "a database library (DbLib) that could not be searched ("
                + str(summary["error"] or "no reply") + "); lib_dblib_info "
                "reports its connection and tables")})
            continue
        hits = [search_hit_as_result(h) for h in (reply.get("results") or [])
                if isinstance(h, dict)]
        results.extend(hits[:room])
        if summary["truncated"] or summary["scan_capped"] or len(hits) > room:
            truncated = True
        if isinstance(searched, list):
            searched.append(path)
        dblibs_read += 1
    result["not_searched"] = remaining
    result["not_searched_count"] = len(remaining)
    if isinstance(searched, list):
        result["libraries_searched_count"] = len(searched)
    if summaries:
        result["dblib_searches"] = summaries
    note = _coverage_note(schlib_count, dblibs_read, remaining)
    if note:
        result["coverage_note"] = note
    else:
        result.pop("coverage_note", None)
    result["count"] = len(results)
    result["truncated"] = truncated or len(results) >= limit


async def _search_named_dblib(bridge, library_path: str, query: str,
                              search_type: str, limit: int) -> dict[str, Any]:
    """lib_search with library_path naming a DbLib: that DbLib alone, in
    lib_search's own reply shape."""
    out: dict[str, Any] = {"query": query, "search_type": search_type,
                           "limit": limit, "results": []}
    try:
        reply = await _query_one_dblib(bridge, library_path, query, limit)
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": redact_connection_text(str(exc))}
    summary = _dblib_summary(library_path, reply)
    out["results"] = [search_hit_as_result(h) for h in (reply.get("results") or [])
                      if isinstance(h, dict)]
    out["count"] = len(out["results"])
    out["truncated"] = summary["truncated"] or summary["scan_capped"]
    out["dblib_searches"] = [summary]
    if summary["searched"]:
        out["libraries_searched"] = [library_path]
        out["libraries_searched_count"] = 1
    else:
        out["libraries_searched"] = []
        out["libraries_searched_count"] = 0
        out["not_searched"] = [{
            "library_path": library_path, "library_type": "database",
            "reason": ("a database library (DbLib) that could not be searched ("
                       + str(summary["error"] or "no reply") + ")")}]
        out["not_searched_count"] = 1
    return out


def _standard_symbol_warnings(components: list[dict]) -> list[dict]:
    """Amplifiers whose body is a rectangle with no triangle (polygon)."""
    from eda_agent.design.symbol_gen import classify_amplifier_pins

    out = []
    for comp in components:
        body = comp.get("body") or {}
        if not body or body.get("polygons", 0) or not body.get("rectangles", 0):
            continue
        groups = classify_amplifier_pins(comp.get("pins") or [])
        if groups is None:
            continue
        out.append({
            "name": comp.get("name"),
            "description": comp.get("description", ""),
            "units": len(groups["units"]),
            "reason": "the pins form an amplifier (IN+, IN-, OUT) but the "
                      "body is a rectangle; the standard symbol is a "
                      "triangle",
        })
    return out


async def _emit_amplifier_symbol(name: str, amp: Any, prefix: str,
                                 description: str) -> dict[str, Any]:
    """Create a triangle amplifier symbol from AmplifierSymbol geometry.

    Per part: the body (triangle or block) FIRST, then the pins, then the
    +/- marks, because Altium draws in insertion order and a solid body
    added later paints over the pins (see lib_create_ic_symbol)."""
    bridge = get_bridge()
    created = await bridge.send_command_async(
        "library.create_symbol",
        {"name": name, "designator_prefix": prefix,
         "description": description, "part_count": str(amp.part_count)},
    )
    steps: list[dict[str, Any]] = []
    total_pins = 0
    for part in amp.parts:
        res: dict[str, Any] = {"part": part["part"]}
        for poly in part["polygons"]:
            verts = ",".join(str(v) for pt in poly["points"] for v in pt)
            res["triangle"] = await bridge.send_command_async(
                "library.add_symbol_polygon",
                {"vertices": verts, "fill_color": poly["fill_color"],
                 "owner_part_id": poly["owner_part_id"]})
        for r in part["rectangles"]:
            res["block"] = await bridge.send_command_async(
                "library.add_symbol_rectangle",
                {"x1": r["x1"], "y1": r["y1"], "x2": r["x2"], "y2": r["y2"],
                 "fill_color": r["fill_color"], "border_color": 0,
                 "owner_part_id": r["owner_part_id"]})
        payload, _ = _pins_payload(part["pins"])
        res["pins"] = await bridge.send_command_async(
            "library.add_pins", {"pins": payload})
        total_pins += len(part["pins"])
        if part["texts"]:
            ops = [";".join([f"text={t['text']}", f"x={t['x']}",
                             f"y={t['y']}", f"font_size={t['font_size']}",
                             f"owner_part_id={t['owner_part_id']}"])
                   for t in part["texts"]]
            res["marks"] = await bridge.send_command_async(
                "library.add_symbol_text", {"texts": "~~".join(ops)})
        steps.append(res)
    check = await _pin_check(
        bridge, name, [p for part in amp.parts for p in part["pins"]])
    return {"symbol": name, "body": "amplifier", "parts": amp.part_count,
            "pins": total_pins, "create": created, "steps": steps, **check}


#: Line-size code for symbol glyph lines: Altium's TSize, 0 smallest,
#: 1 small (its default), 2 medium, 3 large. Not mils.
SYMBOL_LINE_WIDTH = 1

#: Outline colour of a discrete glyph's body (resistor, fuse, crystal), as
#: Altium's BGR integer: the same blue its symbol lines default to, so a
#: resistor box does not come out black beside blue capacitor plates.
SYMBOL_LINE_COLOR = 0xFF0000


#: Every key lib_set_label_formats encodes into an op.
_LABEL_OP_KEYS = frozenset({
    "target", "font_id", "color", "is_hidden", "orientation",
    "justification", "x", "y", "text",
})


async def _footprint_3d_body(bridge: Any, step: Any, spec: Any, model: Any,
                             fp_name: str, mode: str,
                             lib_path: str = "", source_model: Any = None,
                             angle: int = 0) -> dict[str, Any]:
    """The 3D body of a footprint built from a package drawing.

    First choice a STEP model designed from the same drawing
    (design.models3d), linked to the footprint; the fallback an extruded
    body of the package outline from its standoff to its height. Returns
    ``{kind, note, ...}`` where kind is step, extruded or none.
    """
    from ..design import models3d

    if mode == "none":
        return {"kind": "none", "note": "3D body: none, as asked"}
    why_not_step = ""
    if mode in ("auto", "step"):
        import logging
        import time as _time
        log = logging.getLogger(__name__)
        t0 = _time.monotonic()
        plan = models3d.plan_model(spec, source_model or model)
        if plan is None:
            why_not_step = (f"the {spec.family} family is not modelled yet "
                            f"(modelled: {', '.join(models3d.MODELLED_FAMILIES)})"
                            if spec.family not in models3d.MODELLED_FAMILIES
                            else "the package gives too few dimensions for its shape")
        else:
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "_"
                           for ch in fp_name)
            # Beside the library, as lib_create_3d_model writes them.
            folder = (Path(lib_path).parent / "3D"
                      if lib_path and Path(lib_path).is_absolute()
                      else get_config().workspace_dir / "models")
            path = folder / f"{safe}.step"
            t1 = _time.monotonic()
            wrote = models3d.write_step(plan, path, name=fp_name)
            # The first model in a server once took 146 s here and none
            # outside it could be made slow; the log says which step.
            log.info("3D model %s: plan %.1f s, write %.1f s (%s)", fp_name,
                     t1 - t0, _time.monotonic() - t1, wrote.get("writer") or "none")
            if wrote["ok"]:
                linked = await step("model_3d", bridge.send_command_async(
                    "library.link_3d_model",
                    {"component_name": fp_name, "model_path": wrote["path"],
                     "offset_x": 0, "offset_y": 0, "offset_z": 0,
                     "rotation_x": 0, "rotation_y": 0, "rotation_z": angle}))
                if linked is not None and angle and (
                        not isinstance(linked, dict) or not isinstance(linked.get("applied"), dict)
                        or linked["applied"].get("rotation") is not True):
                    return {"kind": "step", "rotation_failed": True,
                            "note": "Altium did not confirm the STEP rotation. "
                                    "Inspect the body before saving."}
                if linked is not None:
                    note = (f"3D body: STEP model from the drawing, written with "
                            f"{wrote['writer']} to {wrote['path']} and linked")
                    if plan.assumed:
                        note += "; not in the drawing, so assumed: " + "; ".join(plan.assumed)
                    return {"kind": "step", "path": wrote["path"],
                            "writer": wrote["writer"], "assumed": plan.assumed,
                            "sources": plan.sources, "note": note}
                why_not_step = "the STEP model was written but Altium did not link it"
            else:
                why_not_step = wrote.get("reason") or "no STEP writer worked"
        if mode == "step":
            return {"kind": "none", "note": f"3D body: none, {why_not_step}"}

    from ..preferences import basic_3d_models_allowed
    if not basic_3d_models_allowed():
        reason = f" because {why_not_step}" if why_not_step else ""
        return {"kind": "none",
                "note": ("3D body: none. No STEP model was built" + reason
                         + ", and the extruded box this would fall back to is "
                         "a basic 3D model, which the Config tab does not "
                         "allow. Tell the user and ask: build the model from "
                         "the datasheet drawing with lib_create_3d_model, or, "
                         "if they want a basic model, they set \"Basic 3D "
                         "models\" to Allowed on the Config tab and this is "
                         "run again with model_3d \"extruded\".")}

    b = model.body
    if b.z1 <= b.z0 or b.x1 <= b.x0 or b.y1 <= b.y0:
        return {"kind": "none", "note": "3D body: none, the package gives no "
                "body size and height" + (f" ({why_not_step})" if why_not_step else "")}
    payload = (f"points={b.x0},{b.y0}/{b.x1},{b.y0}/{b.x1},{b.y1}/{b.x0},{b.y1}"
               f";overall_height={b.z1};standoff_height={max(b.z0, 0.0)}"
               f";identifier={payload_safe(fp_name)}")
    reply = await step("model_3d", bridge.send_command_async(
        "library.add_footprint_bodies", _with_units(
            {"bodies": payload, "footprint_name": fp_name}, "mm")))
    ok = isinstance(reply, dict) and int(reply.get("added") or 0) == 1
    reason = f" because {why_not_step}" if why_not_step else ""
    if not ok:
        return {"kind": "none", "note": "3D body: none, the extruded fallback "
                f"was not added{reason}"}
    return {"kind": "extruded", "note": "3D body: an extruded box of the package "
            f"outline and height, the fallback{reason}; lib_create_3d_model "
            "replaces it with a STEP model built from the drawing"}


def _stacked_pins(pins: list[Any]) -> list[list[str]]:
    """Pins given at the same point, same rotation and same part: each
    group's designators, in order. Empty when every pin has its own place."""
    at: dict[tuple, list[str]] = {}
    for p in pins or []:
        if not isinstance(p, dict) or "x" not in p or "y" not in p:
            continue
        key = (round(float(p["x"]), 3), round(float(p["y"]), 3),
               int(p.get("rotation", 0) or 0) % 360,
               p.get("owner_part_id", p.get("part")))
        at.setdefault(key, []).append(str(p.get("designator", "")))
    return [names for names in at.values() if len(names) > 1]


async def _footprint_lands(bridge: Any, footprint: str, library: str = "") -> list[dict]:
    """The footprint's lands as ``{name, x, y, w, h, shape, rotation}`` in
    mm, read from the library; empty when they cannot be read."""
    if not footprint.strip():
        return []
    params: dict[str, Any] = {"footprint_name": footprint}
    if library:
        params["library_path"] = library
    try:
        reply = await bridge.send_command_async("library.get_pad_geometry", params,
                                                timeout=60.0)
    except Exception:  # no lands to check against; the model is still built
        return []
    reply = reply.get("result", reply) if isinstance(reply, dict) else {}
    out = []
    for p in (reply or {}).get("pads") or []:
        try:
            out.append({"name": str(p.get("name", "")),
                        "x": float(p["x_mm"]), "y": float(p["y_mm"]),
                        "w": float(p["w_mm"]), "h": float(p["h_mm"]),
                        "shape": str(p.get("shape", "")),
                        "rotation": float(p.get("rotation") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def _only_open_pcblib(bridge: Any) -> str:
    """The open .PcbLib to write when another document has focus: its path
    when exactly one is open and the focused document is not a PcbLib,
    else empty (the focused library is used, or the call says none is)."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".pcblib"):
            return ""
        docs = await bridge.send_command_async("application.get_open_documents", {})
        docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
        libs = sorted({str(d.get("file_path") or "") for d in docs
                       if str(d.get("file_path") or "").lower().endswith(".pcblib")})
        return libs[0] if len(libs) == 1 else ""
    except Exception:  # fall back to the focused library, as before
        return ""


#: Above this many pads the footprint reply summarises them.
_PAD_LIST_LIMIT = 64


def _pad_summary(pads: Any) -> dict:
    """Counts by size and shape, the centre extents and the first and last
    names; lib_get_pad_geometry lists every pad."""
    from collections import Counter
    sizes = Counter((round(p.width, 4), round(p.height, 4), p.shape) for p in pads)
    xs = [p.x for p in pads]
    ys = [p.y for p in pads]
    return {"count": len(pads),
            "sizes": [{"width": w, "height": h, "shape": sh, "count": n}
                      for (w, h, sh), n in sorted(sizes.items())],
            "x_range": [round(min(xs), 4), round(max(xs), 4)],
            "y_range": [round(min(ys), 4), round(max(ys), 4)],
            "first": pads[0].number, "last": pads[-1].number,
            "listed_by": "lib_get_pad_geometry"}


async def _unfocused_schlib(bridge: Any) -> str:
    """The only open .SchLib when another document has focus, else empty
    (a focused SchLib, or two open, are left to the caller)."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".schlib"):
            return ""
        docs = await bridge.send_command_async("application.get_open_documents", {})
        docs = docs if isinstance(docs, list) else (docs or {}).get("documents") or []
        libs = sorted({str(d.get("file_path") or "") for d in docs
                       if str(d.get("file_path") or "").lower().endswith(".schlib")})
        return libs[0] if len(libs) == 1 else ""
    except Exception:  # the focused document stays; the tool reports what it finds there
        return ""


async def _bring_schlib_forward(bridge: Any) -> None:
    """Focus the only open .SchLib when another document has focus."""
    path = await _unfocused_schlib(bridge)
    if path:
        await _focus_document(bridge, path)


async def _pin_table_gate(datasheet: Any, pins: list[dict[str, Any]]
                          ) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """``(refusal, note)`` for a symbol's pins against the datasheet pin
    table: the refusal when they differ or cannot be checked, else the
    note the result carries (the check, or why it did not run)."""
    from ..design.pin_table import check_pin_table, numbered_only
    from ..preferences import check_on, check_skipped

    if not check_on("symbol_pins"):
        return None, {"unchecked": check_skipped("symbol_pins")}
    if not pins or numbered_only(pins):
        return None, {"pin_table": {"ok": True, "note": (
            "pins named by number only: nothing to compare")}}
    from ..design.pin_table import IMPORTED
    imported = str((datasheet or {}).get("imported", "")) if isinstance(
        datasheet, dict) else ""
    if imported and IMPORTED.get(imported, 0) >= len(pins):
        return None, {"pin_table": {"ok": True, "note": (
            "pins read from the library being imported")}}
    table = await asyncio.to_thread(check_pin_table, datasheet, pins)
    if not table["ok"]:
        return {"ok": False, "check": "symbol_pins",
                    "if_the_user_insists": if_the_user_insists("symbol_pins"), "pin_table": table,
                "reason": table["reason"]}, {}
    return None, {"pin_table": {k: table[k] for k in ("ok", "pages", "found")}}


async def _create_symbol(bridge: Any, params: dict[str, Any]) -> Any:
    """create_symbol, made in the only open SchLib while it is still behind
    and that library then brought forward on it: focused first, it showed
    its last symbol until the new one existed."""
    path = await _unfocused_schlib(bridge)
    if not path:
        return await bridge.send_command_async("library.create_symbol", params)
    created = await bridge.send_command_async(
        "library.create_symbol", {**params, "library_path": path})
    await _focus_document(bridge, path)
    return created


async def _pin_check(bridge: Any, name: str,
                     pins: list[dict[str, Any]]) -> dict[str, Any]:
    """Read the named symbol's pins back and compare their designators
    with the ones sent, so a reply says the pins are on THIS symbol, not
    only that the symbol exists (#263)."""
    want = sorted(str(p.get("designator", "")) for p in pins if p)
    try:
        reply = await bridge.send_command_async(
            "library.get_pin_list", {"component_name": name})
    except Exception as exc:  # the check reports, it never fails the tool
        return {"pins_verified": None, "pins_check": f"not read: {exc}"}
    listed = reply.get("pins") if isinstance(reply, dict) else None
    if not isinstance(listed, list):
        return {"pins_verified": None, "pins_check": "no pin list came back"}
    got = sorted(str(p.get("designator", "")) for p in listed
                 if isinstance(p, dict))
    out: dict[str, Any] = {"pins_expected": len(want), "pins_found": len(got),
                           "pins_verified": got == want}
    if got != want:
        missing, extra = list(want), []
        for d in got:
            if d in missing:
                missing.remove(d)
            else:
                extra.append(d)
        out.update(ok=False, missing_pins=missing, extra_pins=extra)
    return out


async def _show_new_symbol(bridge: Any) -> str:
    """Fit the symbol just drawn in view, clear of the editor's toolbar
    (obj_zoom's fit, which steps out once in a SchLib); never fatal."""
    try:
        await bridge.send_command_async("generic.zoom", {"action": "fit"})
        await bridge.send_command_async(
            "generic.run_process", {"process": "Sch:Zoom", "params": "Action=ZoomOut"})
        return "fitted"
    except Exception as e:  # the symbol stands; only the view is left as it was
        return f"not fitted: {e}"


async def _fit_footprint_2d(bridge: Any, fp_name: str) -> dict:
    """Frame ``fp_name`` in 2D; a report, never fatal."""
    from ..bridge.exceptions import AltiumError
    try:
        await bridge.send_command_async(
            "generic.switch_view",
            {"mode": "2d", "footprint_name": fp_name, "fit": "true"})
        return {"ok": True}
    except AltiumError as exc:  # the footprint is built either way; only the view is missed
        return {"ok": False, "reason": str(exc)}


async def _unfocused_pcblib(bridge: Any, library_path: str) -> str:
    """The PcbLib a footprint goes to when it is open but NOT in front:
    ``library_path``, else the only open one. Empty when it already has
    focus or none resolves."""
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower().endswith(".pcblib") and (
                not library_path or same_file(focused, library_path)):
            return ""
        if library_path:
            return library_path
        return await _only_open_pcblib(bridge)
    except Exception:  # the focused library is used, as before
        return ""


async def _focus_document(bridge: Any, path: str) -> None:
    """Focus ``path`` unless it already has focus; never fatal."""
    if not path:
        return
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if focused.lower() != path.lower():
            await bridge.send_command_async(
                "application.set_active_document", {"file_path": path})
    except Exception:  # the write that follows reports the focus it finds
        return


async def _show_new_footprint(bridge: Any, lib_path: str, fp_name: str) -> dict:
    """Bring ``lib_path`` forward on ``fp_name`` in 2D; a report, never fatal."""
    from ..bridge.exceptions import AltiumError
    try:
        active = await bridge.send_command_async(
            "application.get_active_document", {})
        focused = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        if lib_path and focused.lower() != lib_path.lower():
            await bridge.send_command_async(
                "application.set_active_document", {"file_path": lib_path})
        await bridge.send_command_async(
            "generic.switch_view", {"mode": "2d", "footprint_name": fp_name})
        return {"ok": True}
    except AltiumError as exc:  # the footprint is built either way; only the view is missed
        return {"ok": False, "reason": str(exc)}


async def _show_one_part(bridge: Any, name: str) -> Optional[int]:
    """Make the editor draw ONE part of a multi-part symbol just built.

    Pins and bodies added to the symbol on screen are drawn on the part on
    screen until the editor rebuilds its view, so every part showed on top
    of the others (the data is right; only the drawing overlaps). Selecting
    another symbol and then this one rebuilds the view on part 1. A library
    holding only this symbol has nothing to switch to, so the view steps to
    part 2 instead, which also rebuilds it. Returns the part shown, or None
    when neither could be done.
    """
    others: list[str] = []
    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        path = str(active.get("file_path") or "") if isinstance(active, dict) else ""
        listed = await bridge.send_command_async(
            "library.get_components", {"library_path": path} if path else {})
        others = [str(c.get("name") or c.get("lib_reference") or "")
                  for c in (listed.get("components") or [])
                  if isinstance(listed, dict)]
        others = [o for o in others if o and o != name]
    except Exception:  # the view is cosmetic; the symbol is already built
        others = []
    try:
        if others:
            await bridge.send_command_async("library.set_current_component", {"name": others[0]})
            await bridge.send_command_async("library.set_current_component", {"name": name})
            return 1
        await bridge.send_command_async(
            "generic.run_process", {"process": "SCH:NextComponentPart", "params": ""})
        return 2
    except Exception:  # the symbol is built; only the view stays unrefreshed
        return None


async def _courtyard_layer(bridge) -> tuple[str, str]:
    """The focused library's courtyard layer, by kind or name, and a note
    when there is none and Mechanical1 is used."""
    from ..design.landpattern.emit import LayerRoleError, resolve_altium_layers
    try:
        mech = await bridge.send_command_async("library.get_mech_layers", {})
        # Only the courtyard is wanted here; the assembly role is named so
        # its lookup cannot refuse the call.
        layers = resolve_altium_layers((mech or {}).get("layers") or [],
                                       assembly_layer="-")
        return str(layers["courtyard"]["layer"]), ""
    except LayerRoleError as e:
        return "", (f"{e} The courtyard went on Mechanical1; pass "
                    "courtyard_layer to choose.")
    except Exception as e:  # noqa: BLE001 - the footprint is still made
        return "", (f"the library's mechanical layers could not be read "
                    f"({e}); the courtyard went on Mechanical1")


def register_library_tools(mcp):
    """Register library tools with the MCP server."""

    # =========================================================================
    # Symbol Creation
    # =========================================================================

    @mcp.tool()
    async def lib_create_symbol(
        name: str,
        designator_prefix: str = "U",
        description: str = "",
        part_count: int = 1,
    ) -> dict[str, Any]:
        """Create a new schematic symbol in the open symbol library.

        It becomes the symbol lib_add_pins and lib_add_symbol_* write into,
        so add its pins before creating the next one. ``verified`` in the
        reply means the symbol exists, not that it has pins. A name another
        symbol of the library has, case ignored, is NAME_EXISTS.

        Args:
            name: Component name
            designator_prefix: Default designator prefix (e.g., "U", "R", "C")
            description: Component description
            part_count: For multi-part components (quad op-amp, dual gate,
                etc), the number of sub-parts. Pins added via lib_add_pins
                with ``owner_part_id`` set to 1..part_count are assigned
                to that sub-part; ``owner_part_id=0`` shares the pin
                across all sub-parts (the usual power-pin pattern on a
                quad op-amp).

        Returns:
            Dictionary with created symbol information
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.create_symbol",
            {
                "name": name,
                "designator_prefix": designator_prefix,
                "description": description,
                "part_count": str(max(1, int(part_count))),
            },
        )
        _NEW_SYMBOL[:] = [name] if not (
            isinstance(result, dict) and result.get("success") is False) else []
        return result

    @mcp.tool()
    async def lib_create_ic_symbol(
        name: str,
        left_pins: list[Optional[dict[str, Any]]],
        right_pins: list[Optional[dict[str, Any]]],
        designator_prefix: str = "U",
        description: str = "",
        body: str = "auto",
        invert_on_top: bool = False,
        datasheet: Optional[dict[str, Any]] = None,
        pin_length: int = 200,
        fill_color: int = 8454143,
        border_color: int = 0,
    ) -> dict[str, Any]:
        """Create a complete IC symbol (body plus every pin) in one call.
        It brings the open SchLib forward itself and fits the new symbol.

        Amplifiers get the standard triangle: with ``body="auto"`` it is
        chosen when the pin names form IN+/IN-/OUT units (+INA/-INA/OUTA
        and IN1+/IN1-/OUT1 count), and a dual or quad becomes one
        triangle per part plus a power part. Copying a standard part
        from the user's library with lib_copy_component is an
        alternative.

        Otherwise a rectangle: you group the pins (inputs, power and
        control LEFT; outputs and status RIGHT, discipline rule 18) and
        this lays them on grid with the top-left pin's wire end at the
        origin (rule 14).

        Args:
            name: Component name.
            left_pins: Pins on the LEFT side, top-to-bottom. Each a dict
                with `designator`, `name`, and optional `electrical_type`
                (input/output/power/passive/...); null for an empty row,
                which spaces one pin group from the next.
            right_pins: Pins on the RIGHT side, top-to-bottom, same shape.
                For an amplifier the sides are ignored: the triangle puts
                every pin where the convention does.
            designator_prefix: e.g. "U".
            description: Component description.
            body: "auto" (triangle for amplifiers, else rectangle),
                "amplifier" or "rectangle".
            invert_on_top: triangle only; put IN- above IN+.
            datasheet: ``{path, page}`` of the pin table. Every pin's
                number and name must be printed together in it, or the
                symbol is not built; pins named only by number skip it.
                A table with a pin-number column per package also takes
                ``package_column``, the package as the table heads its
                column ("LQFP48"): only that column's numbers are read.
            pin_length: rectangle only; pin length in the session's
                unit, a multiple of 100 mil (2.54 mm; default 200 mil).
                Give the length the library's own ICs use, so the new
                symbol matches them.
            fill_color, border_color: rectangle only; the body's fill
                and outline as Altium colour numbers (blue*65536 +
                green*256 + red). The defaults are Altium's pale yellow
                with a black outline; read a symbol already in the
                library (obj_query on eRectangle: AreaColor, Color) and
                give its values to keep the house style.

        Returns:
            Dict with the symbol name, pin count, ``body`` drawn, body
            extent, ``pin_table``, and the per-step bridge results.
        """
        from eda_agent.design.symbol_gen import (
            generate_amplifier_symbol, generate_ic_symbol,
            looks_like_amplifier)

        wanted = (body or "auto").strip().lower()
        if wanted not in ("auto", "amplifier", "rectangle"):
            return {"ok": False, "reason":
                    "body must be 'auto', 'amplifier' or 'rectangle'"}
        all_pins = [p for p in (*left_pins, *right_pins) if p is not None]
        refusal, table = await _pin_table_gate(datasheet, all_pins)
        if refusal:
            return refusal
        if wanted == "amplifier" or (
                wanted == "auto" and looks_like_amplifier(all_pins,
                                                          description)):
            try:
                amp = generate_amplifier_symbol(all_pins,
                                                invert_on_top=invert_on_top)
            except ValueError as e:
                if wanted == "amplifier":
                    return {"ok": False, "reason": str(e)}
                amp = None
            if amp is not None:
                made = await _emit_amplifier_symbol(
                    name, amp, designator_prefix, description)
                return {**made, **table} if isinstance(made, dict) else made

        # The generator is a pure function and raises on bad geometry;
        # at the tool boundary that becomes a refusal, not a stack trace.
        for label, colour in (("fill_color", fill_color),
                              ("border_color", border_color)):
            if not 0 <= int(colour) <= 0xFFFFFF:
                return {"ok": False, "reason":
                        f"{label} must be an Altium colour number, 0 to 16777215"}
        try:
            geom = generate_ic_symbol(left_pins, right_pins,
                                      pin_length=int(pin_length))
        except ValueError as e:
            return {"ok": False, "reason": str(e)}

        bridge = get_bridge()
        created = await _create_symbol(bridge, {
            "name": name,
            "designator_prefix": designator_prefix,
            "description": description,
            "part_count": "1",
        })

        # Built by the shared payload helper rather than inline. The
        # inline copy interpolated designator, name and electrical_type
        # straight into the string, so any of them carrying ";" or "~~"
        # reshaped the payload -- a pin name lifted from a datasheet
        # table is enough to do it by accident.
        # BODY FIRST, THEN PINS, AND THE ORDER IS NOT COSMETIC.
        # Altium exposes no z-order on schematic primitives: drawing order
        # IS insertion order, and there is no send-to-back to undo it. This
        # rectangle is solid (fill_color sets IsSolid), so adding it after
        # the pins paints it straight over the pin names, and the only
        # remedy is rebuilding the whole symbol. Reported from the field
        # 2026-09-21 after exactly that rebuild.
        body = geom.body
        rect_res = await bridge.send_command_async(
            "library.add_symbol_rectangle",
            {
                "x1": body["x1"], "y1": body["y1"],
                "x2": body["x2"], "y2": body["y2"],
                "fill_color": int(fill_color),
                "border_color": int(border_color),
            },
        )

        pins_payload, _ = _pins_payload(geom.pins)
        pins_res = await bridge.send_command_async(
            "library.add_pins", {"pins": pins_payload})
        check = await _pin_check(bridge, name, geom.pins)

        shown = await _show_new_symbol(bridge)
        return {
            **check,
            "symbol": name,
            "shown": shown,
            "pins": len(geom.pins),
            "left": sum(1 for p in left_pins if p is not None),
            "right": sum(1 for p in right_pins if p is not None),
            "width_mils": geom.width_mils,
            "height_mils": geom.height_mils,
            "create": created,
            "pins_result": pins_res,
            "rectangle_result": rect_res,
            **table,
        }

    @mcp.tool()
    async def lib_create_symbol_in_parts(
        name: str,
        parts: list[dict[str, Any]],
        designator_prefix: str = "U",
        description: str = "",
        pin_length: int = 200,
        pin_pitch: int = 100,
        shared_pins: Optional[dict[str, Any]] = None,
        datasheet: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Create a multi-part IC symbol, each part with its own body, in ONE call.
        It brings the open SchLib forward itself and fits the new symbol.

        A quad op-amp as four parts and a power part, an MCU as its ports,
        a relay as coil and contacts. Each part is laid out as
        lib_create_ic_symbol lays out one (pins left and right, origin at
        the top-left pin's wire end, 100-mil grid), gets its own body
        rectangle and its own pins. Put supply pins on a part of their
        own, or in ``shared_pins``.

        Args:
            name: Component name in the active SchLib.
            parts: In order, each ``{"left_pins": [...], "right_pins":
                [...]}`` with pin dicts as lib_create_ic_symbol takes
                (``designator``, ``name``, ``electrical_type``, ``hidden``);
                ``None`` in a list leaves a gap row between pin groups.
            designator_prefix: e.g. "U".
            description: Component description.
            pin_length, pin_pitch: mils, multiples of 100.
            shared_pins: ``{"left_pins": [...], "right_pins": [...]}`` on
                Part Zero, which Altium draws on every part: the supply
                pins of a quad op-amp. They sit below every part's own
                pins, at the same place on each, and every body is made
                as wide and tall as needed to hold them.
            datasheet: ``{path, page}`` of the pin table, checked as
                lib_create_ic_symbol checks it (``package_column`` too).

        Returns:
            ``symbol``, ``part_count``, ``parts`` (pins and body per part),
            ``shared`` (Part Zero pins), and the Altium replies; ``ok``
            false with ``stage`` when a step did not take.
        """
        from ..design.symbol_gen import generate_ic_symbol

        if not isinstance(parts, list) or len(parts) < 2:
            return {"ok": False, "reason": "give two parts or more; one part is "
                    "lib_create_ic_symbol"}
        if shared_pins is not None and not isinstance(shared_pins, dict):
            return {"ok": False, "reason": "shared_pins is an object with "
                    "left_pins and right_pins"}
        shared_left = list((shared_pins or {}).get("left_pins") or [])
        shared_right = list((shared_pins or {}).get("right_pins") or [])
        shared_ids = [str(p.get("designator", "")).strip().upper()
                      for p in (*shared_left, *shared_right) if isinstance(p, dict)]
        twice = sorted({d for d in shared_ids if shared_ids.count(d) > 1})
        if twice:
            return {"ok": False, "reason": "shared pin given twice: " + ", ".join(twice)}
        from ..design.pin_table import pins_from
        refusal, table = await _pin_table_gate(datasheet, pins_from(
            [shared_left, shared_right]
            + [part.get(side) for part in parts if isinstance(part, dict)
               for side in ("left_pins", "right_pins")]))
        if refusal:
            return refusal

        def lay_out(min_inner: Optional[int]) -> list:
            # Shared rows go under the tallest part's pins on every part,
            # so each Part Zero pin has one place whatever part is shown.
            rows = max(max(len(s.get("left_pins") or []), len(s.get("right_pins") or []))
                       for s in parts)
            out = []
            for number, spec in enumerate(parts, 1):
                try:
                    if not isinstance(spec, dict):
                        raise ValueError("not an object with left_pins and right_pins")
                    left = list(spec.get("left_pins") or [])
                    right = list(spec.get("right_pins") or [])
                    for pin in (*left, *right):
                        if isinstance(pin, dict) and str(pin.get(
                                "designator", "")).strip().upper() in shared_ids:
                            raise ValueError(f"pin {pin['designator']} is also shared")
                    if shared_ids:
                        left += [None] * (rows - len(left)) + [None] + shared_left
                        right += [None] * (rows - len(right)) + [None] + shared_right
                    extra = {} if min_inner is None else {"min_inner_width": min_inner}
                    out.append(generate_ic_symbol(left, right, pin_length=pin_length,
                                                  pin_pitch=pin_pitch, **extra))
                except ValueError as exc:
                    return [f"part {number}: {exc}"]
            return out

        geoms = lay_out(None)
        if geoms and isinstance(geoms[0], str):
            return {"ok": False, "reason": geoms[0]}
        if shared_ids:
            # One width for every part, so a right-hand shared pin lines up too.
            geoms = lay_out(max(g.width_mils - 2 * pin_length for g in geoms))
        shared = [p for p in geoms[0].pins if p["designator"].upper() in shared_ids]
        geom_pins = [[p for p in g.pins if p["designator"].upper() not in shared_ids]
                     for g in geoms]
        where: dict[str, int] = {}
        for number, pins in enumerate(geom_pins, 1):
            for pin in pins:
                first = where.setdefault(pin["designator"].upper(), number)
                if first != number:
                    return {"ok": False, "reason": f"pin {pin['designator']} is on "
                            f"parts {first} and {number}"}
        grouped = _grouped_designators([p for g in geoms for p in g.pins])
        if grouped:
            return {"ok": False, "reason": "one pin per designator; split these: "
                    + ", ".join(grouped)}
        bridge = get_bridge()
        created = await _create_symbol(bridge, {
            "name": name, "designator_prefix": designator_prefix,
            "description": description, "part_count": str(len(parts))})
        if not isinstance(created, dict) or created.get("success") is False:
            return {"ok": False, "stage": "create", "create": created}
        # Every body goes down before any pin: a filled rectangle drawn over
        # the pins hides their names, and nothing sends it back.
        bodies = [await bridge.send_command_async("library.add_symbol_rectangle", {
            **{corner: geom.body[corner] for corner in ("x1", "y1", "x2", "y2")},
            "fill_color": 8454143, "border_color": 0, "owner_part_id": str(number)})
            for number, geom in enumerate(geoms, 1)]
        placed = [{**pin, "owner_part_id": number}
                  for number, pins in enumerate(geom_pins, 1) for pin in pins]
        placed += [{**pin, "owner_part_id": 0} for pin in shared]
        pins_reply = await bridge.send_command_async(
            "library.add_pins", {"pins": _pins_payload(placed)[0]})
        done = isinstance(pins_reply, dict) and pins_reply.get("added") == len(placed)
        check = await _pin_check(bridge, name, placed)
        done = done and check.get("pins_verified") is not False
        result = {**check, "ok": done, "symbol": name, "part_count": len(parts),
                  "parts": [{"part": number, "pins": len(pins), "body": geom.body,
                             "width_mils": geom.width_mils, "height_mils": geom.height_mils}
                            for number, (geom, pins) in enumerate(zip(geoms, geom_pins), 1)],
                  "shared": [p["designator"] for p in shared],
                  "create": created, "bodies": bodies, "pins_result": pins_reply}
        if done:
            result["shown_part"] = await _show_one_part(bridge, name)
        result = {**result, "shown": await _show_new_symbol(bridge)}
        result = {**result, **table}
        return result if done else {**result, "stage": "add_pins"}

    @mcp.tool()
    async def lib_create_passive_symbol(
        name: str,
        kind: str,
        designator_prefix: str = "",
        description: str = "",
        pin_map: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """Create a standard DISCRETE symbol (the conventional glyph) in ONE call.
        It brings the open SchLib forward itself and fits the new symbol.

        Use this, not a rectangle, for any discrete part. Draws resistor,
        capacitor, polarized_capacitor, inductor (arcs), diode, led,
        crystal, fuse, zener, schottky, tvs, tvs_bidirectional, switch,
        push_button, and the three-pin nmos, pmos, npn and pnp. Two-pin
        parts have pin 1 on the left and pin 2 on the right; a transistor
        has its gate/base on the left and the other two leaving the top
        and bottom. Pins stay on the 100-mil grid.

        Args:
            name: Component name (e.g. "R_0402").
            kind: one of the kinds above (aliases such as r/c/cp/l/d/xtal/
                f/z/sd/tvs_bi/sw/button/nfet/pfet/bjt_npn are accepted).
            designator_prefix: default by kind (R/C/L/D/Y/F/S/Q) if omitted.
            description: Component description.
            pin_map: transistors only, role -> pin number, e.g.
                {"G": "1", "S": "2", "D": "3"}. Defaults are the common
                SOT-23 assignment (MOSFET 1=G 2=S 3=D, BJT 1=B 2=E 3=C);
                check the datasheet.

        Returns:
            Dict with the symbol name and per-step bridge results.
        """
        from eda_agent.design.symbol_gen import (
            TRANSISTOR_DEFAULT_PINS, generate_passive_symbol,
            generate_transistor_symbol)

        try:
            if kind.strip().lower() in ("nmos", "pmos", "npn", "pnp",
                                        "nfet", "pfet", "n_mosfet",
                                        "p_mosfet", "mosfet_n", "mosfet_p",
                                        "bjt_npn", "bjt_pnp"):
                geom = generate_transistor_symbol(kind, pin_map)
            elif pin_map:
                return {"ok": False, "reason":
                        "pin_map applies to transistors only "
                        f"({sorted(TRANSISTOR_DEFAULT_PINS)})"}
            else:
                geom = generate_passive_symbol(kind)
        except ValueError as e:
            return {"ok": False, "reason": str(e)}
        prefix = designator_prefix or {
            "resistor": "R", "r": "R", "res": "R",
            "capacitor": "C", "c": "C", "cap": "C",
            "polarized_capacitor": "C", "cap_pol": "C",
            "electrolytic": "C", "cp": "C",
            "inductor": "L", "l": "L", "ind": "L",
            "diode": "D", "d": "D",
            "led": "D", "diode_led": "D",
            "crystal": "Y", "xtal": "Y", "y": "Y",
            "fuse": "F", "f": "F",
            "zener": "D", "z": "D", "schottky": "D", "sd": "D",
            "tvs": "D", "tvs_uni": "D", "tvs_bidirectional": "D",
            "tvs_bi": "D", "bidirectional_tvs": "D",
            "switch": "S", "spst": "S", "sw": "S", "push_button": "S",
            "pushbutton": "S", "button": "S", "tactile": "S",
            "nmos": "Q", "pmos": "Q", "npn": "Q", "pnp": "Q", "nfet": "Q",
            "pfet": "Q", "n_mosfet": "Q", "p_mosfet": "Q", "mosfet_n": "Q",
            "mosfet_p": "Q", "bjt_npn": "Q", "bjt_pnp": "Q",
        }.get(kind.strip().lower(), "U")

        bridge = get_bridge()
        created = await _create_symbol(bridge, {
            "name": name, "designator_prefix": prefix,
            "description": description, "part_count": "1"})

        # Third copy of this format, now the last: all three built the
        # payload inline and interpolated designator, name and
        # electrical_type raw, so a value carrying ";" or "~~" reshaped
        # it. One builder means one place to get the grammar right.
        pins_payload, _ = _pins_payload(geom.pins)
        pins_res = await bridge.send_command_async(
            "library.add_pins", {"pins": pins_payload})

        steps: dict[str, Any] = {}
        for i, r in enumerate(geom.rectangles):
            steps[f"rect{i}"] = await bridge.send_command_async(
                "library.add_symbol_rectangle",
                {"x1": r["x1"], "y1": r["y1"], "x2": r["x2"], "y2": r["y2"],
                 "fill_color": -1, "border_color": SYMBOL_LINE_COLOR})
        if geom.lines:
            # width is Altium's line-size code (0 smallest .. 3 large), not
            # mils: 10 drew every plate and lead as a fat bar, so a
            # capacitor read as a blue blob.
            line_ops = [
                ";".join([f"x1={l['x1']}", f"y1={l['y1']}",
                          f"x2={l['x2']}", f"y2={l['y2']}",
                          f"width={SYMBOL_LINE_WIDTH}"])
                for l in geom.lines
            ]
            steps["lines"] = await bridge.send_command_async(
                "library.add_symbol_lines", {"lines": "~~".join(line_ops)})
        for i, poly in enumerate(geom.polygons):
            verts = ",".join(
                str(v) for pt in poly["points"] for v in pt)
            steps[f"poly{i}"] = await bridge.send_command_async(
                "library.add_symbol_polygon", {"vertices": verts})
        for i, arc in enumerate(geom.arcs):
            steps[f"arc{i}"] = await bridge.send_command_async(
                "library.add_symbol_arc",
                {"x_center": arc["x"], "y_center": arc["y"],
                 "radius": arc["radius"], "start_angle": arc["start"],
                 "end_angle": arc["end"], "width": 1})

        check = await _pin_check(bridge, name, geom.pins)
        shown = await _show_new_symbol(bridge)
        return {
            **check,
            "symbol": name, "kind": kind, "designator_prefix": prefix,
            "shown": shown,
            "pins": len(geom.pins), "create": created,
            "pins_result": pins_res, "glyph": steps,
        }

    @mcp.tool()
    async def lib_set_current_component(
        component_name: str,
        part: Optional[int] = None,
    ) -> dict[str, Any]:
        """Make a named component the editor's current selection in the
        active SchLib.

        Call it before ``obj_modify`` (one filter or ``items``) with scope
        "active_doc" on a symbol's pins, rectangles or parameters: those
        act on the current component, which reading one with
        ``lib_get_component_details`` does not change. (Scope
        "lib_component:NAME" selects the symbol for you.) It is also
        the symbol ``lib_add_pins`` and the ``lib_add_symbol_*`` tools
        then write into.

        Args:
            component_name: Component name (LibRef) in the active SchLib.
            part: The part to display, from 1, moved by the editor's own
                command and read back. The library editor's "current
                part" commands (Tools > Remove Part and the like) then act
                on it. Part 1 is reached by reselecting the symbol from
                another one, so the saved library needs a second symbol.

        Returns:
            Dict with ``success`` + ``name`` (and ``part``,
            ``part_count`` when a part was given), or an error if no
            SchLib is active, the name isn't in it, or the part was not
            reached (``PART_NOT_REACHED``).
        """
        bridge = get_bridge()
        if _NEW_SYMBOL and _NEW_SYMBOL[0].lower() != str(component_name).lower():
            _NEW_SYMBOL.clear()
        params: dict[str, Any] = {"name": component_name}
        if part is not None:
            if part < 1:
                return {"ok": False, "reason": "part starts at 1"}
            params["part"] = str(part)
        return await bridge.send_command_async(
            "library.set_current_component", params)

    @mcp.tool()
    async def lib_set_current_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Make a named footprint the current one in a PCB library.

        The PcbLib twin of ``lib_set_current_component``: the footprint the
        editor shows, and the one ``obj_modify`` with scope "active_doc"
        and the authoring tools given no footprint name act on. Nothing is
        written to the library.

        Args:
            footprint_name: The footprint, as ``lib_get_footprints`` names it.
            library_path: The .PcbLib; empty takes the one in front.

        Returns:
            ``success``, ``name``, ``was`` (the footprint current before)
            and ``library``.
        """
        params = {"name": footprint_name}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        return await get_bridge().send_command_async("library.set_current_footprint", params)

    @mcp.tool()
    async def lib_add_pins(
        pins: list[dict[str, Any]],
        pins_on_part: Optional[int] = None,
        datasheet: Optional[dict[str, Any]] = None,
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add MANY pins to the current symbol in ONE call (there is no
        single-pin variant).

        The current symbol is the one created, copied, renamed or made
        current LAST in this library this session (lib_set_current_component,
        or any "lib_component:NAME" scope, a read-only obj_query
        included), else the one on screen; ``lib_get_pin_list()`` with no
        name reads it. Make a symbol and add its pins before making the
        next: a batch of lib_create_symbol followed by lib_add_pins puts
        every pin on the last symbol. To add pins to an existing symbol,
        lib_set_current_component first. lib_create_ic_symbol makes the
        symbol and its pins together.

        Args:
            pins: List of pin dicts, each with:
                - designator, name (required)
                - x, y: where the pin meets the BODY (Altium's
                  Location), mils. The wire connects at the other end,
                  ``length`` away in the rotation's direction.
                - length: mils (default 200)
                - rotation: the way the pin points out of the body:
                  0 right, 90 up, 180 left, 270 down (default 0). A
                  left-side pin at the body edge x=0 is rotation 180 and
                  connects at x=-length; a top pin at y=0 is 90.
                - electrical_type: input, output, bidirectional, passive
                  (default), open_collector, open_emitter, power, hiz, io
                - hidden: hide the pin (default False)
                - owner_part_id: sub-part of a multi-part symbol; 0 shares
                  the pin across all parts (power pins).
                - display_mode: the display mode the pin is drawn in: 0
                  the normal one, 1 the first alternate; a mode the
                  symbol lacks fails the pin (``display_mode_refused``).
                - symbol_outer_edge / symbol_inner_edge: IEEE decoration,
                  e.g. "dot" (active low) outside, "clock" inside, or any
                  TIeeeSymbol name.
                - show_name / show_designator: draw the pin's name or
                  number (a resistor shows neither).
            pins_on_part: The part a pin without its own owner_part_id
                goes on (0 puts it on every part). Left out, such pins
                go on the symbol's current part.
            datasheet: ``{path, page}`` of the pin table. Needed for pins
                going into a symbol lib_create_symbol has just made: they
                are checked as lib_create_ic_symbol checks its pins
                (``package_column`` too).
            grid: the grid the pins' x, y and length snap to (default
                100 mils); 0 keeps them exactly as given.

        Returns:
            Dict with added, failed, total counts.
        """
        if pins_on_part is not None and (type(pins_on_part) is not int or pins_on_part < 0):
            return {"ok": False, "reason": "pins_on_part is a part number, 0 or more",
                    "added": 0, "total": len(pins)}
        unread = _unread_pin_keys(pins)
        if unread:
            return {"ok": False, "reason": unread, "added": 0, "total": len(pins)}
        for pin in pins:
            mode = pin.get("display_mode") if isinstance(pin, dict) else None
            if mode is not None and (type(mode) is not int or mode < 0):
                return {"ok": False, "reason": "display_mode is a whole number: 0 the "
                        "normal mode, 1 the first alternate", "added": 0,
                        "total": len(pins)}
        grouped = _grouped_designators(pins)
        if grouped:
            return {"ok": False, "reason": "one pin per designator; split these: "
                    + ", ".join(grouped), "added": 0, "total": len(pins)}
        table: dict[str, Any] = {}
        if _NEW_SYMBOL:
            refusal, table = await _pin_table_gate(datasheet, list(pins))
            if refusal:
                return {**refusal, "added": 0, "total": len(pins),
                        "symbol": _NEW_SYMBOL[0]}
        payload, skipped_invalid = _pins_payload(pins, pins_on_part, grid)

        if not payload:
            return {
                "error": "No valid pins (every entry was missing a designator)",
                "added": 0,
                "total": len(pins),
                "skipped_invalid": skipped_invalid,
            }

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_pins",
            {"pins": payload},
        )
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        stacked = _stacked_pins(pins)
        if isinstance(result, dict) and stacked:
            # Altium allows it, but stacked pins hide how many share the net
            # and print their numbers over one another.
            result["stacked"] = stacked
        if isinstance(result, dict) and table:
            result.update(table)
        return result

    @mcp.tool()
    async def lib_add_symbol_rectangle(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        fill_color: int = -1,
        border_color: int = 0,
        line_width: Optional[int] = None,
        is_solid: Optional[bool] = None,
        owner_part_id: Optional[int] = None,
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add a rectangle to the current symbol body.

        Add the body before the pins: drawing order is insertion order,
        and a filled rectangle added after the pins paints over their
        names (the only fix is rebuilding the symbol).

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            fill_color: Fill color index (-1 = no fill)
            border_color: Border color index
            line_width: Border width, 0 (smallest) to 3 (large); omit
                for Altium's default.
            is_solid: Fill (True) or outline only (False); omit and a
                fill colour makes it solid.
            owner_part_id: the part of a multi-part symbol it belongs to;
                omit for the current part.
            grid: the grid the corners snap to (default 100 mils); 0
                keeps them exactly as given.

        Returns:
            Dictionary confirming rectangle addition, with the style it
            now holds read back: ``color``, ``area_color``,
            ``line_width``, ``is_solid``.
        """
        if line_width is not None and line_width not in (0, 1, 2, 3):
            return {"success": False, "error": "line_width is 0 to 3"}
        params: dict[str, Any] = {
            "x1": _snap_grid(round(x1), grid),
            "y1": _snap_grid(round(y1), grid),
            "x2": _snap_grid(round(x2), grid),
            "y2": _snap_grid(round(y2), grid),
            "fill_color": fill_color,
            "border_color": border_color,
        }
        if line_width is not None:
            params["line_width"] = int(line_width)
        if is_solid is not None:
            params["is_solid"] = "true" if is_solid else "false"
        if owner_part_id is not None:
            params["owner_part_id"] = str(int(owner_part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_symbol_rectangle", params)
        return result

    @mcp.tool()
    async def lib_add_symbol_text(
        texts: list[dict[str, Any]],
        grid: int = _SCHEMATIC_GRID_MILS,
    ) -> dict[str, Any]:
        """Add MANY body-text items to the current symbol in ONE call.

        Free text such as polarity marks, pin-group headings and "NC".

        Args:
            texts: List of text dicts, each with:
                - text     (str, required; empty is refused)
                - x, y     (int, mils)
                - rotation (int, default 0), 0/90/180/270
                - font_size (int, default 10): Altium's font size, not
                  mils and not converted
                - font_name (str, default "Arial")
                - bold, italic (bool, default False)
                - owner_part_id (int, optional): as in ``lib_add_pins``,
                  1..part_count picks a sub-part, 0 shares it
            grid: the grid x and y snap to (default 100 mils); 0 keeps
                them.

        Returns:
            Dict with ``added``, ``failed``, ``total`` counts.
        """
        op_strs: list[str] = []
        for item in texts:
            content = _payload_safe(str(item.get("text", "")).strip())
            if not content:
                continue
            fields = [
                f"text={content}",
                f"x={_snap_grid(round(item.get('x', 0)), grid)}",
                f"y={_snap_grid(round(item.get('y', 0)), grid)}",
                f"rotation={round(item.get('rotation', 0))}",
                f"font_size={int(item.get('font_size', 10))}",
                f"font_name={_payload_safe(item.get('font_name', 'Arial'))}",
                f"bold={'true' if item.get('bold') else 'false'}",
                f"italic={'true' if item.get('italic') else 'false'}",
            ]
            if item.get("owner_part_id") is not None:
                fields.append(f"owner_part_id={int(item['owner_part_id'])}")
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No texts provided", "added": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.add_symbol_text",
            {"texts": "~~".join(op_strs)},
        )

    @mcp.tool()
    async def lib_add_symbol_lines(
        lines: list[dict[str, Any]],
        grid: int = 25,
    ) -> dict[str, Any]:
        """Add MANY lines to the current symbol body in ONE call.

        One Altium transaction for the whole list.

        Args:
            lines: list of dicts, each with keys ``x1``, ``y1``,
                ``x2``, ``y2`` (mils, int), ``width`` (int 0-3,
                default 1), an optional ``color`` (Altium colour
                integer) and ``owner_part_id`` (as in ``lib_add_pins``).
            grid: snap grid (mils) for the line endpoints. Glyph lines do
                NOT need the 100-mil pin grid (rule 15), so the default is
                a finer 25 mils for clean glyph detail; pass 100 mils for
                the coarse grid or 0 to disable snapping.

        Returns:
            Dict with ``added``, ``failed``, ``total`` counts.
        """
        op_strs: list[str] = []
        for line in lines:
            fields = [
                f"x1={_snap_grid(line.get('x1', 0), grid)}",
                f"y1={_snap_grid(line.get('y1', 0), grid)}",
                f"x2={_snap_grid(line.get('x2', 0), grid)}",
                f"y2={_snap_grid(line.get('y2', 0), grid)}",
                f"width={int(line.get('width', 1))}",
            ]
            if line.get("color") is not None:
                fields.append(f"color={int(line['color'])}")
            if line.get("owner_part_id") is not None:
                fields.append(f"owner_part_id={int(line['owner_part_id'])}")
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No lines provided", "added": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.add_symbol_lines",
            {"lines": "~~".join(op_strs)},
        )

    # =========================================================================
    # Footprint Creation
    # =========================================================================

    @mcp.tool()
    async def lib_create_footprint(
        name: str,
        description: str = "",
    ) -> dict[str, Any]:
        """Create a new PCB footprint in the active library.

        A name the library already has (ignoring case) is refused with
        NAME_EXISTS.

        Args:
            name: Footprint name
            description: Footprint description

        Returns:
            Dictionary with created footprint information
        """
        if not name.strip():
            return {"success": False, "error": "name is required"}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.create_footprint",
            {"name": name, "description": description},
        )
        if isinstance(result, dict) and result.get("success"):
            _NEW_FOOTPRINTS.add(name.strip().lower())
            _LAST_NEW.append(name.strip())
        return result

    @mcp.tool()
    async def lib_create_electrode(
        name: str,
        pattern: str = "interdigitated",
        fingers: int = 5,
        finger_width: Optional[float] = None,
        gap: Optional[float] = None,
        finger_length: Optional[float] = None,
        bus_width: Optional[float] = None,
        round_tips: bool = True,
        segments: Optional[int] = None,
        segment_width: Optional[float] = None,
        height: Optional[float] = None,
        teeth: int = 2,
        outer_diameter: Optional[float] = None,
        inner_diameter: Optional[float] = None,
        turns: int = 6,
        trace_width: Optional[float] = None,
        run_length: Optional[float] = None,
        pad_size: Optional[float] = None,
        layer: str = "TopLayer",
        dielectric_constant: float = 4.4,
        description: str = "",
        units: str = "",
    ) -> dict[str, Any]:
        """Make a sensor electrode footprint in the active PcbLib: each
        electrode is ONE custom-shaped pad, so it carries a net and DRC
        sees it as a pad. Paste is turned off on every pad.

        Patterns (lengths in ``units``, default the session's; any left out
        take the pattern's default, given here in mm):
        - "interdigitated": two combs, pads 1 and 2, ``fingers`` each
          interleaved; finger_width 0.2, gap 0.2, finger_length 4,
          bus_width 0.5, round_tips. Reply adds ``capacitance_pf``,
          estimated by conformal mapping for thin fingers on a substrate of
          ``dielectric_constant`` under air (no field solve).
        - "slider": ``segments`` (5) touch pads in a row, segment_width 8,
          height 8, gap 0.5, neighbours interleaved with ``teeth``.
        - "wheel": ``segments`` (3) sectors of a ring, outer_diameter 20,
          inner_diameter 8, gap 0.5.
        - "meander": a serpentine of ``turns`` runs between pads 1 and 2,
          trace_width 0.3, gap 0.3, run_length 10, pad_size 1.5. Reply adds
          ``squares`` (length / width of the trace).

        The outlines are checked before anything is written: an outline
        that crosses itself, or copper closer than ``gap``, is refused.
        Arc edges stay true arcs in the pad's shape.

        Returns:
            ``footprint``, ``pattern``, ``pads`` (designators),
            ``size`` [x, y], ``min_gap`` asked and ``measured_min_gap``,
            ``custom_pads`` (Altium's read-back) and the pattern's figures.
        """
        from ..design import electrode as electrode_geom
        from ..lengths import session_unit
        unit = normalise_units(units) if units else session_unit()
        refusal = _units_refusal(unit)
        if refusal:
            return refusal
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        scale = 1.0 if unit == "mm" else MILS_PER_MM
        given = {"fingers": fingers, "finger_width": finger_width, "gap": gap,
                 "finger_length": finger_length, "bus_width": bus_width,
                 "round_tips": round_tips, "segments": segments,
                 "segment_width": segment_width, "height": height, "teeth": teeth,
                 "outer_diameter": outer_diameter, "inner_diameter": inner_diameter,
                 "turns": turns, "trace_width": trace_width,
                 "run_length": run_length, "pad_size": pad_size}
        # Defaults are mm; a length given in mils is taken to mm here and
        # the geometry is built in mm, then sent in mm.
        counts = ("fingers", "segments", "teeth", "turns", "round_tips")
        params = {k: (v if k in counts else float(v) / scale)
                  for k, v in given.items() if v is not None}
        for k, v in params.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v <= 0:
                return {"ok": False, "reason": f"{k} is more than 0"}
        geom = electrode_geom.build(pattern, **params)
        if "error" in geom:
            return {"ok": False, "reason": geom["error"]}
        checked = electrode_geom.check(geom)
        if checked["self_crossing"]:
            return {"ok": False, "reason": "these outlines cross themselves with "
                    "these sizes: " + ", ".join(checked["self_crossing"])}
        measured = checked["measured_min_gap"]
        if geom["pattern"] != "meander" and measured is not None \
                and measured < geom["min_gap"] * 0.999:
            return {"ok": False, "reason": f"copper comes {measured} mm close, under "
                    f"the gap of {geom['min_gap']} mm; make the parts larger"}
        pads = [{"designator": e["designator"], "x": e["anchor"][0],
                 "y": e["anchor"][1], "layer": layer, "outline": e["outline"]}
                for e in geom["electrodes"]]
        payload, problems = _custom_pads_payload(pads)
        if problems:
            return {"ok": False, "reason": "; ".join(problems)}
        bridge = get_bridge()
        made = await bridge.send_command_async(
            "library.create_footprint", {"name": name.strip(),
                                         "description": description or
                                         f"{geom['pattern']} electrode"})
        if not (isinstance(made, dict) and made.get("success")):
            return {"ok": False, "stage": "create_footprint", "reply": made}
        custom = await bridge.send_command_async(
            "library.add_footprint_custom_pads",
            _with_units({"pads": payload, "footprint_name": name.strip()}, "mm"))
        tracks_reply = None
        if geom["tracks"]:
            tracks_payload, _ = _tracks_payload(
                [{**t, "layer": layer} for t in geom["tracks"]], "mm")
            tracks_reply = await bridge.send_command_async(
                "library.add_footprint_tracks", _with_units(
                    {"tracks": tracks_payload, "footprint_name": name.strip()}, "mm"))
        paste_off = 0
        for e in geom["electrodes"]:
            pad_params: dict[str, Any] = {"footprint_name": name.strip(),
                                          "pad_name": e["designator"]}
            pad_params["paste_top_enabled"] = "false"
            r = await bridge.send_command_async("library.set_pad_properties", pad_params)
            if isinstance(r, dict) and not r.get("error"):
                paste_off += 1
        out: dict[str, Any] = {
            "footprint": name.strip(), "pattern": geom["pattern"],
            "pads": [e["designator"] for e in geom["electrodes"]],
            "size": [round(v * scale, 4) for v in geom["size"]],
            "min_gap": round(geom["min_gap"] * scale, 4),
            "measured_min_gap": None if measured is None else round(measured * scale, 4),
            "custom_pads": custom, "paste_off": paste_off,
            "length_units": unit}
        if tracks_reply is not None:
            out["tracks"] = tracks_reply
        if geom["pattern"] == "interdigitated":
            out["capacitance_pf"] = round(electrode_geom.idc_capacitance(
                geom["gaps_between_fingers"] + 1, geom["overlap"] * 1e-3,
                params.get("finger_width", 0.2) * 1e-3, params.get("gap", 0.2) * 1e-3,
                dielectric_constant) * 1e12, 4)
        if "squares" in geom:
            out["squares"] = round(geom["squares"], 2)
        return out

    @mcp.tool()
    async def lib_create_standard_footprint(
        name: str,
        family: str,
        pin_count: int,
        pitch: float = 50.0,
        pad_w: float = 24.0,
        pad_h: float = 30.0,
        row_span: float = 0.0,
        shape: str = "roundrect",
        corner_radius: int = 25,
        silk: bool = True,
        courtyard: float = 10.0,
        body_w: float = 0.0,
        body_h: float = 0.0,
        hole: float = 0.0,
        rows: int = 0,
        cols: int = 0,
        exposed_pad: float = 0.0,
        skip: list[str] = None,
        tab_w: float = 0.0,
        tab_h: float = 0.0,
        description: str = "",
        courtyard_layer: str = "",
        assembly: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Create a COMPLETE standard footprint in ONE call from the land
        dimensions you give (pads, silk outline, courtyard). For a package
        drawing with tolerances prefer lib_create_footprint_from_package,
        which sizes lands by IPC-7351B.

        Args:
            assembly: {"role":"ic"} for pin 1 lower left, or
                {"role":"diode","pins":{"1":"K","2":"A"}} for cathode left.
            name: Footprint name (e.g. "SOIC-8_3.9x4.9").
            family: "chip" | "sip" | "dual" (SOIC/SOP/SON/SOT/DIP; SOT-23
                is dual with 3 pins) | "header" (2-row, odd/even) | "tab"
                (SOT-223, DPAK, TO-220; give tab_w, tab_h) | "quad"
                (QFP/QFN) | "bga" (give rows, cols). hole > 0 makes any
                family through-hole.
            pin_count: Total pads (2 chip, even header, signal pins for
                tab, multiple of 4 quad; ignored for bga).
            rows, cols: BGA grid.
            exposed_pad: QFN/QFP centre pad size, mils (0 = none); it is
                pin_count+1.
            tab_w, tab_h: Tab pad size, mils; it is pin_count+1.
            skip: BGA balls to leave out, e.g. ["A1"].
            pitch: Pad pitch within a row, mils.
            pad_w, pad_h: Pad size, mils. pad_w is the X size (across the
                row for chip and dual, along it for sip, header and tab);
                for quad it runs along each row.
            row_span: Centre-to-centre between rows (dual, quad), mils.
            shape: Pad shape (default "roundrect", corner_radius in %).
            silk: Draw the body outline on TopOverlay, cut clear of the
                pads, with a pin 1 mark where the part needs one.
            courtyard: Courtyard margin past pads, body and silk, mils
                (0 = none).
            courtyard_layer: Its layer; empty takes the library's
                Courtyard Top layer, else Mechanical1.
            body_w, body_h: Body size for the silk (default pad extent).
            hole: Drill, mils; > 0 gives through-hole pads, pin 1 square.
            description: Footprint description.

        Returns:
            Footprint name, pad and track counts, extent, step results.
        """
        from eda_agent.design.footprint_gen import generate_footprint

        from ..design import footprint_assembly

        report = None
        try:
            config = footprint_assembly.options(assembly)
            geom = generate_footprint(
                family, pin_count, pitch=pitch, pad_w=pad_w, pad_h=pad_h,
                row_span=row_span, shape=shape, silk=silk,
                courtyard=courtyard, body_w=body_w, body_h=body_h,
                hole=hole, rows=rows, cols=cols, exposed_pad=exposed_pad,
                skip=skip, tab_w=tab_w, tab_h=tab_h,
                mark_pin1=bool(config and config.get("role") in ("ic", "diode")))
            if config is not None:
                geom, report = footprint_assembly.standard(
                    geom, family.strip().lower(), config, exposed_pad)
        except ValueError as e:
            return {"ok": False, "reason": str(e)}

        bridge = get_bridge()
        cy_layer, cy_note = courtyard_layer, ""
        if courtyard > 0 and not cy_layer:
            cy_layer, cy_note = await _courtyard_layer(bridge)
        created = await bridge.send_command_async(
            "library.create_footprint",
            {"name": name, "description": description},
        )

        # Shared helper, same reasoning as the pins above: designator
        # and shape were interpolated raw here.
        pads_payload, _ = _pads_payload([
            {**pad, "shape": pad.get("shape", shape),
             "corner_radius": corner_radius, "rotation": 0,
             "layer": "TopLayer"}
            for pad in geom.pads
        ])
        # Named, not "the current footprint": in a batch every item's
        # create ran before any item's pads, which then all went to the
        # last footprint made (#263).
        pads_res = await bridge.send_command_async(
            "library.add_footprint_pads",
            {"pads": pads_payload, "footprint_name": name})

        tracks = list(geom.silk_tracks) + [
            {**t, "layer": cy_layer or t["layer"]} for t in geom.courtyard_tracks]
        tracks_res: dict[str, Any] = {}
        if tracks:
            # Unrounded, like the pads: round() moved every fractional mil,
            # so a 1 mm body (39.37 mil) came out 39 mil wide.
            track_ops = [
                ";".join([
                    f"x1={format_length(t['x1'])}", f"y1={format_length(t['y1'])}",
                    f"x2={format_length(t['x2'])}", f"y2={format_length(t['y2'])}",
                    f"width={format_length(t['width'])}",
                    f"layer={_payload_safe(t['layer'])}",
                ])
                for t in tracks
            ]
            tracks_res = await bridge.send_command_async(
                "library.add_footprint_tracks",
                {"tracks": "~~".join(track_ops), "footprint_name": name})

        return {
            "footprint": name,
            "family": family,
            **({"assembly": report} if report else {}),
            "pin_count": pin_count,
            "pads": len(geom.pads),
            "tracks": len(tracks),
            **({"courtyard_layer": cy_layer or "Mechanical1"}
               if geom.courtyard_tracks else {}),
            **({"courtyard_note": cy_note} if cy_note else {}),
            "width_mils": geom.width_mils,
            "height_mils": geom.height_mils,
            "create": created,
            "pads_result": pads_res,
            "tracks_result": tracks_res,
        }

    @mcp.tool()
    async def lib_create_footprint_from_package(
        package: Any,
        name: str = "",
        density: str = "",
        description: str = "",
        assembly_layer: str = "",
        courtyard_layer: str = "",
        drafting: Optional[dict[str, Any]] = None,
        set_height: bool = True,
        model_3d: str = "auto",
        library_path: str = "",
        assembly: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Create a COMPLETE footprint in the open PcbLib (brought forward,
        shown in 2D) from a package drawing.

        Give the drawing in mm. Uses recommended lands or IPC-7351B.
        Writes paste, silk, assembly, .Designator, courtyard and height.
        Reads pads back.

        Dimensions min/nom/max, cited in ``source``; nominal-only warns.

        Args:
            assembly: {"role":"ic"} for pin 1 lower left, or
                {"role":"diode","pins":{"1":"K","2":"A"}} for cathode left.
            package: the PackageSpec as an object (or its JSON text):
                ``family`` (chip, melf, molded, sod, sot23, sot89, sot223,
                dpak, soic, son, qfn, qfp, plcc, bga, lga, crystal2,
                crystal4, dip, header, radial, axial, to220, to92,
                connector, custom) and the dimensions it needs, each a
                number, ``[min, max]``, ``[min, nom, max]`` or
                ``{min, nom, max, cite}``; axes and field names: the
                library-part recipe (tool_guide). ``source``: {document, revision, page,
                ref, url, path}; with path (the PDF), a page without
                its land pattern is refused. bga/lga ``options``: letters "y"|"x", a1
                "top_left"|..., as the ball map's top view; bga/lga
                ``pins``: the printed ball count (required); bga
                ``depopulated``: ball names left empty; ``vendor``
                {land_diameter} builds the datasheet's land. ``custom_pads``
                (number, may repeat; x, y, width, height, shape "circle"
                for balls) need ``drawing_numbers``, every number printed
                on the land drawing, and ``drawing_dims`` placing each:
                {from, to, mm, axis, between centres|outer|gap, or
                from_edge/to_edge centre|near|far}, {pad, mm, axis} (a
                land's size); ORIGIN is the centre lines; ``outline``
                [[x, y], ...] for a land that is not a rectangle; and
                ``compared``, the id footprint_compare_drawing returns
                once the lands are set beside the figure.
            name: default the package's, else generated.
            density: L, N or M (default the package's, else N).
            description: Appended to the generated description.
            assembly_layer, courtyard_layer: Mechanical layers; empty
                picks them by kind or name, else it refuses and lists them.
            drafting: Overrides ({"silk_width": 0.15}).
            set_height: Write the height (A max).
            model_3d: "auto" (default): a STEP model from the same
                drawing, linked, else an extruded body (``notes`` says
                why). "step", "extruded" or "none".
            library_path: the .PcbLib; empty: the focused one, else the
                only one open.

        Returns:
            {ok, footprint, library_path, created, layers, readback, pads
            (a summary past 64), courtyard_mm, warnings, notes, ipc, steps}. ``ok`` only when
            every step succeeded and the readback matched; a later
            failure leaves the footprint created but incomplete.
        """
        from ..bridge.exceptions import AltiumError
        from ..design.landpattern.emit import (
            LayerRoleError,
            altium_plan,
            model_from_package,
            resolve_altium_layers,
            verify_altium_readback,
        )
        from ..design.landpattern.emit import package_spec
        from ..design.landpattern.spec import SpecError

        if model_3d not in ("auto", "step", "extruded", "none"):
            return {"ok": False, "created": False,
                    "reason": "model_3d is auto, step, extruded or none"}
        from ..design.landpattern.drawing_dims import (
            body_box, check_dims, drawing_refusal, outlines_of, pop_drawing,
            read_dims, read_not_built, read_numbers)
        if isinstance(package, str):
            try:
                package = json.loads(package)
            except ValueError as e:
                return {"ok": False, "created": False,
                        "reason": f"package is not valid JSON: {e}"}
        compared = package.get("compared") if isinstance(package, dict) else None
        package, raw_dims, raw_numbers = pop_drawing(package)
        try:
            model = model_from_package(package, density=density, name=name,
                                       description=description,
                                       drafting=drafting)
            spec = package_spec(package)
            dims = read_dims(raw_dims)
            numbers = read_numbers(raw_numbers)
            not_built = read_not_built(raw_numbers)
        except SpecError as e:
            return {"ok": False, "reason": str(e), "created": False}
        from ..preferences import check_on, check_skipped
        checking = check_on("footprint_drawing")
        from ..design.landpattern.land_source import check_land_source
        land = (await asyncio.to_thread(check_land_source, spec.source)
                if checking else None)
        if land and not land["ok"]:
            return {"ok": False, "created": False, "check": "footprint_drawing", "if_the_user_insists": if_the_user_insists("footprint_drawing"),
                    "reason": land["reason"],
                    "land_pattern_pages": land.get("land_pattern_pages")}
        why = drawing_refusal(bool(spec.custom_pads), dims, numbers) if checking else None
        if why:
            return {"ok": False, "created": False, "check": "footprint_drawing", "if_the_user_insists": if_the_user_insists("footprint_drawing"),
                    "reason": why}
        dim_rows = (check_dims(dims, model.pads, body_box(spec, model),
                               outlines_of(spec)) if dims else [])
        if checking and any(not r["ok"] for r in dim_rows):
            return {"ok": False, "created": False, "drawing_dims": dim_rows,
                    "check": "footprint_drawing", "if_the_user_insists": if_the_user_insists("footprint_drawing"),
                    "reason": "the pads do not match the drawing: " + "; ".join(
                        f"{r['from']}" + ("" if r["to"] == r["from"] else f" to {r['to']}")
                        + f": {r['why']}"
                        for r in dim_rows if not r["ok"])}
        if checking and spec.custom_pads:
            from ..design.landpattern.compare_figure import compared_id, land_outlines
            looked = {compared_id(model.pads, v, land_outlines(model))
                      for v in ("top", "bottom")}
            if compared not in looked:
                return {"ok": False, "created": False, "check": "footprint_drawing", "if_the_user_insists": if_the_user_insists("footprint_drawing"),
                    "reason": (
                    "custom_pads are drawn only after they are set beside the "
                    "datasheet figure: call footprint_compare_drawing with this "
                    "package, read the image, correct any land, gap, size or "
                    "shape that differs, and pass the compared id it returns"
                    + ("; these lands differ from the ones compared"
                       if compared else ""))}
        # Check the drawing and comparison token in their source frame.
        # Apply library zero before even the early create branch.
        from ..design import footprint_assembly
        source_model = model
        report = None
        try:
            config = footprint_assembly.options(assembly)
            if config is not None:
                model, report = footprint_assembly.package(model, config)
        except ValueError as exc:
            return {"ok": False, "created": False, "reason": str(exc)}
        angle = report["rotation_ccw"] if report else 0
        fp_name = model.name
        if any(ord(ch) < 32 for ch in fp_name) or not fp_name.strip():
            return {"ok": False, "created": False,
                    "reason": f"footprint name {fp_name!r} is empty or has a "
                              "control character"}

        bridge = get_bridge()
        steps: dict[str, Any] = {}

        async def step(label: str, call) -> Any:
            try:
                reply = await call
            except AltiumError as e:
                steps[label] = {"error": str(e), "code": e.code}
                return None
            steps[label] = reply
            return reply

        def failed(label: str, why: str, created: bool) -> dict[str, Any]:
            out: dict[str, Any] = {
                "ok": False, "footprint": fp_name, "created": created,
                "reason": f"{label}: {why}", "steps": steps,
                "warnings": model.warnings}
            if created:
                out["note"] = (f"footprint {fp_name!r} exists and is "
                               "incomplete; remove it with lib_delete_footprint "
                               "before trying again")
            return out

        # A PcbLib not in front gets the new footprint BEFORE anything brings
        # it forward: the reads below focus it, and a library focused first
        # shows its last footprint (often in 3D) until the new one exists.
        early = await _unfocused_pcblib(bridge, library_path)
        if early:
            pre = await step("create", bridge.send_command_async(
                "library.create_footprint",
                {"name": fp_name, "description": model.description,
                 "library_path": early}))
            if pre is None:
                return failed("create", "the footprint was not created", False)

        async def undo_early(label: str, why: str) -> dict[str, Any]:
            """A step before the pads failed: the empty footprint goes again."""
            gone = await step("removed", bridge.send_command_async(
                "library.delete_footprint",
                {"footprint_name": fp_name, "library_path": early}))
            return failed(label, why, gone is None)

        # The library the writes go to: GetCurrentPCBLibrary, the same one
        # create_footprint uses. Its path keeps the reads on that library.
        mech = await step("mech_layers", bridge.send_command_async(
            "library.get_mech_layers",
            {"library_path": library_path} if library_path else {}))
        if mech is None and not library_path:
            # The focused document is not a PcbLib: write to the only open one.
            only = await _only_open_pcblib(bridge)
            if only:
                steps.pop("mech_layers", None)
                mech = await step("mech_layers", bridge.send_command_async(
                    "library.get_mech_layers", {"library_path": only}))
        if mech is None and not (assembly_layer and courtyard_layer):
            why = ("could not read the library's mechanical layers; pass "
                   "assembly_layer and courtyard_layer")
            return (await undo_early("mech_layers", why) if early
                    else failed("mech_layers", why, False))
        lib_path = str((mech or {}).get("library_path") or "")
        try:
            layers = resolve_altium_layers(
                (mech or {}).get("layers") or [], assembly_layer=assembly_layer,
                courtyard_layer=courtyard_layer)
            plan = altium_plan(model, layers)
        except (LayerRoleError, SpecError) as e:
            if early:
                return await undo_early("layers", str(e))
            return {"ok": False, "created": False, "reason": str(e),
                    "steps": steps}

        if early:
            listing: Any = {"footprints": []}   # create refused a clash itself
        else:
            listing = await step("existing", bridge.send_command_async(
                "library.get_footprints", {"library_path": lib_path}))
        if listing is None:
            return failed("existing", "could not list the library, so a "
                          "footprint of the same name cannot be ruled out", False)
        rows = listing.get("footprints") if isinstance(listing, dict) else None
        if not isinstance(rows, list):
            return failed("existing", "the library listing carried no "
                          "footprint list", False)
        names = {str(f.get("name")).upper() for f in rows if isinstance(f, dict)}
        if fp_name.upper() in names:
            return failed("existing", f"a footprint named {fp_name!r} is "
                          "already in the library; pass another name", False)

        if not early:
            created = await step("create", bridge.send_command_async(
                "library.create_footprint",
                {"name": fp_name, "description": model.description}))
            if created is None:
                return failed("create", "the footprint was not created", False)
        # Show the new footprint as it is built, in 2D: bringing the library
        # forward before this point shows its last footprint instead.
        steps["shown"] = await _show_new_footprint(bridge, lib_path, fp_name)

        def batch_ok(reply: Any, want: int) -> str:
            if not isinstance(reply, dict):
                return "no reply"
            if int(reply.get("added") or 0) != want or int(
                    reply.get("failed") or 0):
                return (f"added {reply.get('added')} of {want}, failed "
                        f"{reply.get('failed')}, unknown layers "
                        f"{reply.get('unknown_layers')!r}")
            if int(reply.get("property_failures") or 0):
                return (f"Altium refused {reply.get('property_failures')} "
                        "pad property writes (slot, plating or expansion)")
            return ""

        pads_payload, _ = _pads_payload(plan["pads"], "mm")
        reply = await step("pads", bridge.send_command_async(
            "library.add_footprint_pads", _with_units(
                {"pads": pads_payload, "footprint_name": fp_name}, "mm")))
        problem = "the call failed" if reply is None else batch_ok(
            reply, len(plan["pads"]))
        if problem:
            return failed("pads", problem, True)

        tracks_payload, _ = _tracks_payload(plan["tracks"], "mm")
        if tracks_payload:
            reply = await step("tracks", bridge.send_command_async(
                "library.add_footprint_tracks", _with_units(
                    {"tracks": tracks_payload, "footprint_name": fp_name},
                    "mm")))
            problem = "the call failed" if reply is None else batch_ok(
                reply, len(plan["tracks"]))
            if problem:
                return failed("tracks", problem, True)

        if plan["regions"]:
            regions_payload, refused = _regions_payload(plan["regions"])
            if refused:
                return failed("regions", "; ".join(refused), True)
            reply = await step("regions", bridge.send_command_async(
                "library.add_footprint_regions", _with_units(
                    {"regions": regions_payload, "footprint_name": fp_name},
                    "mm")))
            problem = "the call failed" if reply is None else batch_ok(
                reply, len(plan["regions"]))
            if problem:
                return failed("regions", problem, True)

        for i, arc in enumerate(plan["arcs"]):
            reply = await step(f"arc_{i}", bridge.send_command_async(
                "library.add_footprint_arc", _with_units({
                    "x_center": format_length(arc["x_center"]),
                    "y_center": format_length(arc["y_center"]),
                    "radius": format_length(arc["radius"]),
                    "start_angle": arc["start_angle"],
                    "end_angle": arc["end_angle"],
                    "width": format_length(arc["width"]),
                    "layer": arc["layer"], "footprint_name": fp_name}, "mm")))
            if reply is None:
                return failed(f"arc_{i}", "the call failed", True)

        for i, text in enumerate(plan["texts"]):
            reply = await step(f"text_{i}", bridge.send_command_async(
                "library.add_footprint_text", _with_units({
                    "text": text["text"],
                    "x": format_length(text["x"]),
                    "y": format_length(text["y"]),
                    "size": format_length(text["size"]),
                    "width": format_length(text["width"]),
                    "rotation": 0, "layer": text["layer"],
                    "component_name": fp_name}, "mm")))
            if reply is None:
                return failed(f"text_{i}", "the call failed", True)

        height = float(plan["height_mm"] or 0.0)
        if set_height and height > 0:
            reply = await step("height", bridge.send_command_async(
                "library.set_footprint_height",
                {"footprint_name": fp_name,
                 "height_mm": format_length(height)}))
            if reply is None:
                return failed("height", "the call failed", True)

        readback = await step("readback", bridge.send_command_async(
            "library.get_pad_geometry",
            {"footprint_name": fp_name, "library_path": lib_path}))
        verdict = verify_altium_readback(plan, readback)
        notes = list(plan["notes"])
        if not (set_height and height > 0):
            notes.append("height: not written (set_height false, or the "
                         "package gives no height)")
        # Framed in 2D now that it is drawn: shown before its pads existed,
        # it stayed small while the next steps ran.
        steps["fitted"] = await _fit_footprint_2d(bridge, fp_name)
        body = await _footprint_3d_body(bridge, step, spec, model, fp_name,
                                        model_3d, lib_path=lib_path,
                                        source_model=source_model, angle=angle)
        if body.get("rotation_failed"):
            return failed("model_3d", body["note"], True)
        if report:
            notes.extend(report["review"])
        notes.append(body["note"])
        pads_out: Any = [{"number": p.number, "x": p.x, "y": p.y,
                          "width": p.width, "height": p.height, "shape": p.shape,
                          "rotation": p.rotation, "hole": p.hole,
                          "kind": p.kind} for p in model.pads]
        if len(model.pads) > _PAD_LIST_LIMIT:
            # A large array listed pad by pad outgrew what a caller can read
            # (165 balls); the counts, sizes and extents carry the check.
            pads_out = _pad_summary(model.pads)
            if isinstance(steps.get("readback"), dict):
                steps["readback"] = {"pads": len(model.pads),
                                     "listed_by": "lib_get_pad_geometry"}
        return {
            "ok": bool(verdict.get("ok")),
            "footprint": fp_name,
            "drawing_dims": dim_rows,
            **({"numbers_not_built": not_built} if not_built else {}),
            "library_path": lib_path,
            "family": model.family,
            **({"assembly": report} if report else {}),
            "density": model.density,
            "description": model.description,
            "created": {"pads": len(plan["pads"]),
                        "tracks": len(plan["tracks"]),
                        "regions": len(plan["regions"]),
                        "arcs": len(plan["arcs"]),
                        "texts": len(plan["texts"]),
                        "height_mm": height if set_height else 0.0},
            "layers": layers,
            "readback": verdict,
            "pads": pads_out,
            "courtyard_mm": list(model.courtyard_bbox()),
            "pin1": list(model.pin1),
            "warnings": model.warnings,
            "model_3d": body,
            "notes": notes,
            "ipc": model.ipc.get("calcs", {}),
            "steps": steps,
            **({} if checking else {"unchecked": check_skipped("footprint_drawing")}),
        }

    @mcp.tool()
    async def lib_add_footprint_pad(
        designator: str,
        x: float,
        y: float,
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        hole_size: float = 0,
        shape: str = "rectangular",
        layer: str = "TopLayer",
        rotation: int = 0,
        corner_radius: int = 25,
        footprint_name: str = "",
        units: str = "mil",
        corner_radius_length: Optional[float] = None,
        compared: str = "",
    ) -> dict[str, Any]:
        """Add a pad to a footprint: the named one, or the current one.

        A footprint new from lib_create_footprint takes lands only with
        ``compared``, the id footprint_compare_drawing returned for them.

        Args:
            designator: Pad designator (e.g., "1", "2")
            x, y: Pad position.
            x_size, y_size: Pad size (default 60 mil).
            hole_size: Drill size; 0 for SMD. A drilled pad is
                through-hole (MultiLayer); a hole-less one is SMD on
                ``layer``.
            shape: "round", "rectangular", "octagonal" or "roundrect".
                An oval is "round" with x_size != y_size. Another word
                (e.g. "rectangle") is refused and no pad is added.
            layer: SMD pad layer ("TopLayer"/"BottomLayer").
            rotation: Pad rotation in degrees
            corner_radius: roundrect corner radius, % (Altium's unit).
            corner_radius_length: or the radius as a length, converted to
                that % of half the shortest side (so resizing the pad
                later changes it).
            footprint_name: footprint to write into; empty uses the
                current one. A name is made current first, refusing if
                it cannot.
            units: "mil" (default) or "mm", for every length and
                coordinate here; mm values are kept exact.

        Returns:
            Dictionary confirming pad addition
        """
        if _grouped_designators([{"designator": designator}]):
            return {"ok": False, "reason": f"one pad per designator; split {designator!r}"}
        unchecked = _unchecked_lands(footprint_name, 1, compared)
        if unchecked:
            return unchecked
        skipped = _lands_skipped(footprint_name)
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        bridge = get_bridge()
        params_x = length_in(units, 60) if x_size is None else x_size
        params_y = length_in(units, 60) if y_size is None else y_size
        params: dict[str, Any] = {
            "designator": designator,
            "x": format_length(x),
            "y": format_length(y),
            "x_size": format_length(
                length_in(units, 60) if x_size is None else x_size),
            "y_size": format_length(
                length_in(units, 60) if y_size is None else y_size),
            "hole_size": format_length(hole_size),
            "shape": shape,
            "layer": layer,
            "rotation": rotation,
            "corner_radius": _pad_corner_pct(
                {"corner_radius": corner_radius,
                 "corner_radius_length": corner_radius_length,
                 "x_size": params_x, "y_size": params_y}, units),
        }
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_pad", _with_units(params, units))
        hint = BulkHintTracker.record_and_hint("lib_add_footprint_pad")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        if skipped and isinstance(result, dict):
            result["unchecked"] = skipped
        return result

    @mcp.tool()
    async def lib_add_footprint_via(
        x: float,
        y: float,
        size: float = 40,
        hole_size: float = 20,
        footprint_name: str = "",
        units: str = "mil",
        library_path: str = "",
    ) -> dict[str, Any]:
        """Add a through-stack via to a footprint: the named one, or the current one.

        The via spans top to bottom. Its position is relative to the
        footprint origin, like a pad's. It goes into the focused PCB
        library; give ``library_path`` to refuse when that is not the one
        you mean.

        Args:
            x, y: Via centre, relative to the footprint origin.
            size: Via diameter (default 40 mil).
            hole_size: Drill diameter (default 20 mil). Must be below size.
            footprint_name: footprint to write into; empty uses the
                current one.
            units: "mil" (default) or "mm", for every length here.
            library_path: Full path to the .PcbLib. When given, the call
                refuses unless that library is the focused one.

        Returns:
            Dictionary confirming the via was added
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x": format_length(x),
            "y": format_length(y),
            "size": format_length(size),
            "hole_size": format_length(hole_size),
        }
        if footprint_name:
            params["footprint_name"] = footprint_name
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.add_footprint_via", _with_units(params, units))
        return result

    @mcp.tool()
    async def lib_add_footprint_vias(
        vias: list[dict[str, Any]],
        size: float = 40,
        hole_size: float = 20,
        footprint_name: str = "",
        units: str = "mil",
        library_path: str = "",
    ) -> dict[str, Any]:
        """Add many through-stack vias to a footprint in ONE call.

        One call for a whole via grid; a list of one adds a single via.
        Positions are relative to the footprint origin; the via spans top
        to bottom.

        Args:
            vias: list of ``{"x": .., "y": ..}``, each with an optional
                ``size`` and ``hole_size`` overriding the defaults below,
                and optionally its solder mask, set as it is made:
                ``tenting_top`` / ``tenting_bottom`` /
                ``mask_from_hole_edge`` / ``mask_separate`` (bool),
                ``mask_expansion`` / ``mask_bottom_expansion`` (length;
                the bottom follows the top unless given). Any of them
                makes the mask manual. ``structure_type``: the IPC-4761
                type, as in lib_set_via_properties, written before the
                mask.
            size: Via diameter for vias that give none (default 40 mil).
            hole_size: Drill for vias that give none (default 20 mil).
            footprint_name: footprint to write into; empty uses the
                current one.
            units: "mil" (default) or "mm", for every length here.
            library_path: Full path to the .PcbLib. When given, the call
                refuses unless that library is the focused one.

        Returns:
            Dict with added, failed, bad_size (hole not inside the
            diameter), bad_number, masked (vias whose mask fields all
            read back), typed (vias that took their structure_type),
            property_failures, total; a via refused here
            before sending is listed in ``refused`` with the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _vias_payload(vias, size, hole_size)
        if not payload:
            return {"error": "No valid vias", "added": 0,
                    "total": len(vias or []), "refused": problems}
        params: dict[str, Any] = {"vias": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        if library_path:
            params["library_path"] = library_path
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_footprint_vias", _with_units(params, units),
            timeout=60.0)
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_create_3d_model(
        footprint_name: str,
        solids: list[dict[str, Any]],
        source: str,
        output_dir: str = "",
        replace_existing: bool = True,
        terminals: Optional[dict[str, Any]] = None,
        drawing: Optional[dict[str, Any]] = None,
        groups: Optional[dict[str, list[dict[str, Any]]]] = None,
        review: bool = True,
    ) -> dict[str, Any]:
        """Build a STEP model from the datasheet drawing and link it to a
        footprint in the open .PcbLib (brought forward itself).

        For a part no package family covers: read each feature off the
        mechanical drawing as a primitive. lib_create_footprint_from_package
        models the standard families. Written with CadQuery (FreeCAD when
        EDA_AGENT_STEP_WRITER is "freecad", plain shapes only).

        Terminals come from the footprint: ``terminals`` puts one on every
        land. A flat terminal box covering lands of two names is refused.

        Args:
            footprint_name: the footprint to link the model to.
            solids: primitives in the SESSION's unit (a drawing in mm:
                length_units to mm first), footprint origin, Z up from the
                board; each has ``kind`` and ``role`` (a colour, or
                ``cut``). box ``x0 y0 z0 x1 y1 z1``; extrude ``outline``
                [[x, y]...] ``z0 z1``; both take ``corner_r``, ``edge_r``
                (top edges), ``taper`` (deg); cylinder ``r cx cy z0 z1``
                (``axis`` "x": ``cy cz x0 x1``); sphere ``cx cy cz r``
                (``clip_z0 clip_z1``); prism ``profile`` [[u, z]...] over
                ``y0 y1`` (``axis`` "x": ``x0 x1``); text ``text size cx
                cy z1`` (``angle bold``), dot ``cx cy r z1``: marks cut
                flush into the top face at z1, inside its edges; instance
                ``group rot dx dy dz``. A cut is taken from what it
                overlaps, or from the ``cut_from`` names (``name``).
                Roles: body metal ceramic ceramic_ivory ball white lens
                gold pin1 nickel seal_ring silicon backside_coat
                substrate pcb_green tin lcp_white; marks ink, laser.
            source: the drawing (document, revision, page or figure).
                Required: a model is not built from guesses.
            output_dir: folder for the .step; empty: ``3D`` beside the
                library.
            replace_existing: remove the footprint's 3D bodies first.
            terminals: ``{"kind": "plate", "height"}`` shaped as each land
                (``chamfered`` {land: {size, corners}}), or ``{"kind":
                "ball", "height": A1, "diameter"}``, seated from the
                board to the package underside.
            groups: name -> solids that instance solids place.
            review: write a PNG from above and below.
            drawing: the outline drawing's totals, same unit, a number or
                [min, max]: ``body_x``, ``body_y``, ``height`` (max only:
                [0, max]), ``span_x`` / ``span_y`` where printed. The
                model is refused when its extents differ.

        Returns:
            ``ok``, ``path``, ``writer``, ``height_mm``, ``drawing_dims``,
            ``linked``, ``replaced_bodies``, ``terminals``, ``review``, or
            ``ok: false`` with ``problems`` or ``reason``.
        """
        from ..design import models3d

        plan, problems = models3d.plan_from_solids(
            solids, source, groups) if solids or not terminals else (None, [])
        if plan is None and (problems or not terminals):
            return {"ok": False, "problems": problems or ["no solids given"]}
        bridge = get_bridge()
        lib = await _only_open_pcblib(bridge)
        await _focus_document(bridge, lib)
        lands = await _footprint_lands(bridge, footprint_name, lib)
        placed = 0
        if terminals:
            extra, problems = models3d.terminal_solids(
                lands, str(terminals.get("kind", "")),
                float(terminals.get("height") or 0),
                float(terminals.get("diameter") or 0),
                terminals.get("chamfered"))
            if problems:
                return {"ok": False, "problems": problems}
            if plan is None:
                plan, problems = models3d.plan_from_solids(
                    [s.to_dict() for s in extra], source)
                if plan is None:
                    return {"ok": False, "problems": problems}
            else:
                plan.solids.extend(extra)
                plan.height = round(max(plan.height, max(
                    models3d._top(x) for x in extra)), 6)
            placed = len(extra)
        strips = models3d.strip_terminals(plan.solids, lands)
        if strips:
            return {"ok": False, "problems": strips}
        from ..preferences import check_on, check_skipped
        dims: Optional[dict[str, Any]] = None
        if check_on("model_body"):
            from ..design.model_drawing import check_model_dims
            dims = check_model_dims(plan.solids, drawing or {})
            if not dims["ok"]:
                return {"ok": False, "check": "model_body",
                    "if_the_user_insists": if_the_user_insists("model_body"),
                        "drawing_dims": dims["rows"], "reason": dims["reason"]}
        folder = Path(output_dir) if output_dir else None
        if folder is None:
            active = await bridge.send_command_async(
                "application.get_active_document", {}) or {}
            doc = str(active.get("file_path") or "") if isinstance(active, dict) else ""
            folder = (Path(doc).parent / "3D" if doc.lower().endswith(".pcblib")
                      else get_config().workspace_dir / "models")
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_"
                       for ch in footprint_name) or "model"
        wrote = await asyncio.to_thread(
            models3d.write_step, plan, folder / f"{safe}.step",
            name=footprint_name or safe,
            review=folder / f"{safe}_review.png" if review else None)
        if not wrote["ok"]:
            return {"ok": False, "reason": wrote.get("reason"),
                    "tried": wrote.get("tried")}
        replaced = (await _remove_old_bodies(bridge, footprint_name)
                    if replace_existing else None)
        linked = await bridge.send_command_async(
            "library.link_3d_model",
            {"component_name": footprint_name, "model_path": wrote["path"],
             "offset_x": 0, "offset_y": 0, "offset_z": 0,
             "rotation_x": 0, "rotation_y": 0, "rotation_z": 0})
        ok = isinstance(linked, dict) and linked.get("success") is not False
        return {"ok": ok, "path": wrote["path"], "writer": wrote["writer"],
                "height_mm": plan.height, "solids": len(plan.solids),
                "source": source, "linked": linked,
                "replaced_bodies": replaced, "terminals": placed,
                **({"review": wrote["review"]} if wrote.get("review") else {}),
                **({"drawing_dims": dims["rows"]} if dims is not None
                   else {"unchecked": check_skipped("model_body")})}

    @mcp.tool()
    async def lib_add_footprint_bodies(
        bodies: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add extruded 3D bodies to a PcbLib footprint in ONE call.

        The fallback body. A part's 3D body should be its STEP model:
        the vendor's, linked with lib_link_3d_model, or one generated from
        the package description (lib_create_footprint_from_package does
        that first). Use this for a part with neither, or for a clearance
        or keep-in volume: an outline lifted from standoff_height to
        overall_height.

        Args:
            bodies: list of ``{"points": [[x, y], ...], "overall_height":
                ..}``, the outline relative to the footprint origin, with
                optional ``standoff_height`` (default 0), ``layer``
                (default TopLayer, the side the body projects from; a
                mechanical layer such as Mechanical13 is common),
                ``identifier`` (a name to find the body again by),
                ``color`` (Altium TColor integer) and ``opacity`` (0-1).
            footprint_name: footprint to write into; empty uses the
                current one.
            units: "mil" (default) or "mm", for outline and heights.

        Returns:
            Dict with added, failed, bad_points, bad_height,
            unknown_layers, total and ``bodies``, each read back
            (outline, heights, identifier, layer) with which optional
            properties were applied. Unless the Config tab allows basic
            3D models, ``basic_3d_models`` says to ask the user before
            these stand in for the part's model.
        """
        from ..preferences import basic_3d_models_allowed
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _bodies_payload(bodies)
        if not payload:
            return {"error": "No valid bodies", "added": 0,
                    "total": len(bodies or []), "refused": problems}
        params: dict[str, Any] = {"bodies": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_footprint_bodies", _with_units(params, units))
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        if isinstance(result, dict) and not basic_3d_models_allowed():
            result["basic_3d_models"] = (
                "An extruded body is a basic 3D model, which the Config tab "
                "does not allow as a part's model. A clearance or keep-in "
                "volume is fine. If these bodies stand in for the part, tell "
                "the user and ask whether to build its STEP model from the "
                "datasheet drawing with lib_create_3d_model instead.")
        return result

    @mcp.tool()
    async def lib_set_via_properties(
        x: float,
        y: float,
        library_path: str = "",
        footprint_name: str = "",
        units: str = "mil",
        hole_size: Optional[float] = None,
        size: Optional[float] = None,
        dia_mid: Optional[float] = None,
        dia_bottom: Optional[float] = None,
        stack_mode: Optional[str] = None,
        tenting_top: Optional[bool] = None,
        tenting_bottom: Optional[bool] = None,
        mask_expansion: Optional[float] = None,
        mask_bottom_expansion: Optional[float] = None,
        mask_separate: Optional[bool] = None,
        mask_manual: Optional[bool] = None,
        mask_from_hole_edge: Optional[bool] = None,
        structure_type: Optional[int | str] = None,
    ) -> dict[str, Any]:
        """Modify one via inside a footprint of an open PCB library.

        The via is found by its position relative to the footprint origin
        (within 1 mil, whatever ``units``). No via there is an error, and so
        is more than one: nothing is changed. Only the fields given are
        written, and each is read back: one that did not take sets
        ``all_writes_ran`` false. A middle or bottom diameter raises the via
        to a local-stack via in the same call. The mask expansions are set
        through the pad cache.

        Tenting holds only on a manual mask expansion, so a rule-driven
        via is switched to a manual expansion at its current value first
        (``mask_made_manual``).

        Args:
            x, y: The via centre, relative to the footprint origin.
            library_path: Full path to the open .PcbLib; it must be the
                focused library, or the call refuses. Empty: the focused
                library.
            footprint_name: footprint to change; empty uses the current one.
            units: "mil" (default) or "mm".
            hole_size: Drill diameter.
            size: Top-layer diameter.
            dia_mid: Middle-layer diameter (makes a local-stack via).
            dia_bottom: Bottom-layer diameter (makes a local-stack via).
            stack_mode: "simple" (one diameter on every layer) or
                "top-middle-bottom", written before the sizes.
            tenting_top, tenting_bottom: Solder mask tenting on each side.
            mask_expansion: Solder mask expansion (manual), both sides
                unless ``mask_bottom_expansion`` is also given.
            mask_bottom_expansion: Bottom solder mask expansion (manual).
            mask_separate: Separate (True) or linked (False) mask expansions.
            mask_manual: True keeps the mask as written; False hands it
                back to the design rule (not with a mask value).
            mask_from_hole_edge: Measure the mask from the drill edge.
            structure_type: The IPC-4761 type (Altium's "Via Features"):
                its place in Altium's list, 0 (none) to 12, or its name,
                none, type1a, type1b ... type5, type6a, type6b, type7.
                Written before tenting and the mask, which are kept.

        Returns:
            Dictionary with ``all_writes_ran``, the via's drill and size,
            its tenting and mask expansions read back, ``mask_source``
            (manual or rule), ``mask_from_hole_edge``, ``stack_mode``,
            ``mid_unverified`` (a middle diameter that reads back 0 on
            this build, so the write could not be checked),
            ``mask_made_manual`` and ``structure_type`` / ``structure`` /
            ``structure_label``. A field this build cannot read comes back
            null.
        """
        if stack_mode is not None and stack_mode not in ("simple",
                                                         "top-middle-bottom"):
            return {"success": False,
                    "error": "stack_mode must be simple or top-middle-bottom"}
        if stack_mode == "simple" and (dia_mid is not None
                                       or dia_bottom is not None):
            return {"success": False,
                    "error": "a simple via has one size; dia_mid and "
                             "dia_bottom need top-middle-bottom"}
        if mask_manual is False and (mask_expansion is not None
                                     or mask_bottom_expansion is not None):
            return {"success": False,
                    "error": "mask_manual=False hands the mask to the rule; "
                             "a mask value with it would be ignored"}
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        params: dict[str, Any] = {
            "x": format_length(x),
            "y": format_length(y),
        }
        if structure_type is not None:
            try:
                params["structure_type"] = str(via_structure_number(structure_type))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
        if library_path:
            params["library_path"] = library_path
        if footprint_name:
            params["footprint_name"] = footprint_name
        if stack_mode is not None:
            params["stack_mode"] = stack_mode
        for key, value in (("hole_size", hole_size), ("size", size),
                           ("dia_mid", dia_mid), ("dia_bottom", dia_bottom)):
            if value is not None:
                params[key] = format_length(value)
        for key, value in (("tenting_top", tenting_top),
                           ("tenting_bottom", tenting_bottom),
                           ("mask_separate", mask_separate),
                           ("mask_manual", mask_manual),
                           ("mask_from_hole_edge", mask_from_hole_edge)):
            if value is not None:
                params[key] = "true" if value else "false"
        for key, value in (("mask_expansion", mask_expansion),
                           ("mask_bottom_expansion", mask_bottom_expansion)):
            if value is not None:
                params[key] = format_length(value)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_via_properties", _with_units(params, units))

    @mcp.tool()
    async def lib_set_footprint_mask(
        footprint_name: str = "",
        library_path: str = "",
        kind: str = "both",
        layer: str = "",
        selected: bool = False,
        solder_mode: Optional[str] = None,
        solder_expansion: Optional[float] = None,
        paste_mode: Optional[str] = None,
        paste_expansion: Optional[float] = None,
    ) -> dict[str, Any]:
        """Set the solder and paste mask of the fills and regions in a
        footprint of an open PCB library (Altium's Solder / Paste Mask
        Expansion on a fill or region).

        Every matching fill or region takes the fields given. Values are
        checked before anything is written. Modes go in before values, and
        a value switches its mask to manual (a value only counts there), so
        a value beside a ``none`` or ``rule`` mode for the same mask is
        refused. Every write is read back.

        Args:
            footprint_name: The footprint; empty uses the one on screen.
                A named one is made current.
            library_path: Full path to the open .PcbLib; it must be the
                focused library. Empty: the focused library.
            kind: "fill", "region" or "both".
            layer: Only objects on this layer (e.g. "TopLayer").
            selected: Only the objects selected in the editor.
            solder_mode, paste_mode: "none", "rule" or "manual".
            solder_expansion, paste_expansion: Expansion, negative allowed.

        Returns:
            ``matched``, ``changed``, ``all_writes_ran``, ``objects``
            [{kind, layer, x1, y1, x2, y2 (box from the footprint origin),
            solder_mode, solder_expansion, paste_mode, paste_expansion}] as
            read after the writes, and ``failed``: those objects with
            ``not_written``. ``lib_get_footprint_primitives(mask=True)``
            reads the same fields.
        """
        modes = {"none": "0", "rule": "1", "manual": "2"}
        params: dict[str, Any] = {}
        for key, value in (("solder_mode", solder_mode), ("paste_mode", paste_mode)):
            if value is None:
                continue
            word = str(value).strip().lower()
            if word not in modes:
                return {"success": False,
                        "error": f"{key} is none, rule or manual; nothing was changed"}
            params[key] = modes[word]
        for key, value in (("solder_expansion_mils", solder_expansion),
                           ("paste_expansion_mils", paste_expansion)):
            if value is not None:
                params[key] = format_length(value)
        if not params:
            return {"success": False,
                    "error": "give solder_mode, solder_expansion, paste_mode or "
                             "paste_expansion; nothing was changed"}
        kind_word = (kind or "both").strip().lower()
        if kind_word not in ("fill", "region", "both"):
            return {"success": False,
                    "error": "kind is fill, region or both; nothing was changed"}
        params["kind"] = kind_word
        if footprint_name:
            params["footprint_name"] = footprint_name
        if library_path:
            params["library_path"] = library_path
        if layer:
            params["layer"] = layer
        if selected:
            params["selected"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("library.set_footprint_mask", params)

    @mcp.tool()
    async def lib_count_layer_objects(library_path: str = "") -> dict[str, Any]:
        """Count what is on each layer across every footprint of a PCB library.

        Read only. Answers "is this layer empty in every footprint?" before a
        layer is disabled or a layer scheme is tidied, and names the
        footprints that use each layer, so a layer that is not empty says
        where to look. Covers tracks, arcs, text, regions, fills, 3D bodies,
        pads, vias, polygons, dimensions and coordinate markers. Mechanical
        layers past 16 are named by number (``Mechanical17``...).

        Args:
            library_path: Full path to the open .PcbLib; it must be the
                focused library, or the call refuses. Empty: the focused
                library.

        Returns:
            Dictionary with ``layers`` (``{layer, count, footprints}`` for
            each layer that holds anything), ``footprints`` and ``objects``
        """
        bridge = get_bridge()
        params = {"library_path": library_path} if library_path else {}
        return await bridge.send_command_async(
            "library.count_layer_objects", params, timeout=60.0)

    @mcp.tool()
    async def lib_get_library_origin(library_path: str) -> dict[str, Any]:
        """Report where a PCB library's origin marker sits.

        Read from the library's backing board, in that board's absolute
        mils. Footprint writers place from the footprint's own reference
        point instead: for the origin in that frame read
        ``editor_origin_*`` from ``lib_get_footprint_primitives`` (the
        current footprint only). The library must already be open and
        focused in Altium.

        Args:
            library_path: Full path to the open .PcbLib. It must be the
                focused library, or the call refuses.

        Returns:
            Dictionary with origin_x_mil, origin_y_mil and library_path
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.get_library_origin", {"library_path": library_path})

    @mcp.tool()
    async def lib_add_footprint_pads(
        pads: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
        compared: str = "",
    ) -> dict[str, Any]:
        """Add pads to the current footprint in ONE call (a list of one adds
        a single pad). Coordinates are not snapped. A footprint new from
        lib_create_footprint takes lands only with ``compared``, the id
        footprint_compare_drawing returned for them.

        Args:
            pads: List of pad dicts, each with:
                - designator (required), e.g. "1", "A1"
                - x, y: pad centre
                - x_size, y_size (default 60 mil)
                - hole_size (default 0 = SMD; drilled pads are MultiLayer)
                - shape: round, rectangular (default), octagonal or
                  roundrect; oval is round with unequal sizes. Another
                  word refuses the whole call, no pad added.
                  "custom": a pad whose copper is ``outline`` (SMD, or
                  thru-hole with hole_size, the hole inside the copper),
                  points as in lib_add_footprint_regions ([x, y] or
                  [x, y, sweep] for an arc edge); x, y is the pad's
                  anchor, inside the copper (default: a point well
                  inside it, also for a U or L whose box middle is not).
                  An outline of plain corners is rounded with
                  corner_radius_length (every convex corner) and
                  inside_radius (every concave one), both lengths.
                  Read back per pad in ``custom_pads``, with
                  ``arc_edges``, the arc edges its shape kept
                - corner_radius: roundrect corner in % (default 25), or
                  corner_radius_length as a length
                - rotation: degrees
                - layer: SMD side, "TopLayer" (default) or "BottomLayer"
                - optional: hole_length (slot), hole_rotation (the
                  slot's turn from the pad's X axis; left out, the slot
                  runs along the pad's longer side),
                  plated (false = NPTH, which may have no designator),
                  unnumbered (true: copper with no designator, a fiducial),
                  paste_expansion, mask_expansion (minus the larger side
                  closes the paste); refused writes show in
                  ``property_failures``
            footprint_name: Footprint to write into; empty uses the
                current one, a name makes it current or refuses.
            units: "mil" (default) or "mm" for every pad, kept exact.

        Returns:
            Dict with added, failed, total counts.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        grouped = _grouped_designators(pads)
        if grouped:
            return {"ok": False, "reason": "one pad per designator; split these: "
                    + ", ".join(grouped), "added": 0, "total": len(pads)}
        unchecked = _unchecked_lands(footprint_name, len(pads), compared)
        if unchecked:
            return {**unchecked, "total": len(pads)}
        skipped = _lands_skipped(footprint_name)
        custom = [p for p in pads if isinstance(p, dict)
                  and str(p.get("shape") or "").strip().lower() == "custom"]
        plain = [p for p in pads if p not in custom]
        custom_result: dict[str, Any] = {}
        if custom:
            custom_payload, problems = _custom_pads_payload(custom)
            if problems:
                return {"ok": False, "reason": "; ".join(problems), "added": 0,
                        "total": len(pads)}
            params_c: dict[str, Any] = {"pads": custom_payload}
            if footprint_name:
                params_c["footprint_name"] = footprint_name
            custom_result = await get_bridge().send_command_async(
                "library.add_footprint_custom_pads", _with_units(params_c, units))
            if not plain:
                return custom_result
        payload, skipped_invalid = _pads_payload(plain, units)

        if not payload:
            return {
                "error": "No valid pads (every entry was missing a designator)",
                "added": 0,
                "total": len(pads),
                "skipped_invalid": skipped_invalid,
            }

        bridge = get_bridge()
        params: dict[str, Any] = {"pads": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_pads", _with_units(params, units))
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        if skipped and isinstance(result, dict):
            result["unchecked"] = skipped
        if custom_result and isinstance(result, dict):
            result["custom_pads"] = custom_result
        return result

    @mcp.tool()
    async def lib_add_footprint_track(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        width: Optional[float] = None,
        layer: str = "TopOverlay",
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add a track to the current footprint (for silkscreen/courtyard).

        Args:
            x1: Start X in mils
            y1: Start Y in mils
            x2: End X in mils
            y2: End Y in mils
            width: Track width in mils
            layer: Layer name. Default "TopOverlay" (silkscreen). Any
                Altium layer is accepted, e.g. "BottomOverlay" or
                "Mechanical1".."Mechanical16" for courtyard / assembly
                outlines.
            footprint_name: footprint to write into. Empty uses the
                editor's current footprint; a name makes that footprint
                current first and refuses if it cannot.
            units: "mil" (default) or "mm", for every length and
                coordinate here, kept exact rather than rounded to
                whole mils.

        Returns:
            Dictionary confirming track addition
        """
        bridge = get_bridge()
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        params: dict[str, Any] = {
            "x1": format_length(x1), "y1": format_length(y1),
            "x2": format_length(x2), "y2": format_length(y2),
            "width": format_length(
                length_in(units, 10) if width is None else width),
            "layer": layer}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_track", _with_units(params, units))
        hint = BulkHintTracker.record_and_hint("lib_add_footprint_track")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def lib_add_footprint_tracks(
        tracks: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add MANY tracks to the current footprint in ONE call.

        One call, one undo step and one save for a whole outline; a list
        of one adds a single track.

        Args:
            tracks: ``{x1, y1, x2, y2, width (default 10), layer
                (default "TopOverlay")}`` each; any layer name, e.g.
                "Mechanical13" for an assembly outline. ``keepout`` and
                ``keepout_for`` as in lib_add_footprint_regions.

        ``footprint_name`` picks the footprint; empty uses the current
        one, and a name that cannot be made current is refused.
        ``units`` is "mil" (default) or "mm", kept exact.

        Returns:
            Dict with added, failed, total counts, and keepouts,
            keepout_failures, bad_keepouts as for regions.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        refused: list[str] = []
        payload, skipped_invalid = _tracks_payload(tracks, units, refused)
        op_strs = [op for op in payload.split("~~") if op]

        if not op_strs:
            return {
                "error": "No valid tracks (each needs x1,y1,x2,y2)",
                "added": 0,
                "total": len(tracks),
                "skipped_invalid": skipped_invalid,
                **({"refused": refused} if refused else {}),
            }

        bridge = get_bridge()
        params: dict[str, Any] = {"tracks": "~~".join(op_strs)}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_tracks", _with_units(params, units))
        if isinstance(result, dict) and skipped_invalid:
            result["skipped_invalid"] = skipped_invalid
        if isinstance(result, dict) and refused:
            result["refused"] = refused
        return result

    @mcp.tool()
    async def lib_add_footprint_regions(
        regions: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add solid polygon regions to a PcbLib footprint in ONE call.

        For example, paste windows over an exposed pad (on TopPaste, with
        the pad's own paste closed by a negative paste_expansion in
        lib_add_footprint_pads), or a filled shape on any layer.

        Args:
            regions: list of ``{"layer": ..., "points": [[x, y], ...]}``,
                three or more points each, relative to the footprint
                origin. The layer is required: there is no default,
                because a solid shape defaulted onto copper is a short.
                A point ``[x, y, sweep]`` makes the edge to the next point
                a true arc of ``sweep`` degrees, counterclockwise when
                positive (a slot's round end is 180 or -180); other edges
                are straight. ``"keepout": true`` makes the region a
                keepout on its own layer, and ``"keepout_for"`` lists
                what it keeps out ("copper", "track", "via", "smd_pad",
                "th_pad"; all five when left out). ``["copper"]`` on a
                signal layer keeps pours off that layer alone while
                tracks may cross; KeepOutLayer acts on every layer, and
                a region there is always made a keepout.
            footprint_name: footprint to write into; empty uses the
                current one, and a name that cannot be made current is
                refused.
            units: "mil" (default) or "mm", for every point, kept exact.

        Returns:
            Dict with added, failed, bad_points, unknown_layers, total,
            and arc_edges: the arc edges the created regions read back
            as holding; keepouts (made keepouts whose flags read back as
            asked), keepout_failures and bad_keepouts. A region refused
            here before sending is listed
            in ``refused`` with the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _regions_payload(regions)
        if not payload:
            return {"error": "No valid regions", "added": 0,
                    "total": len(regions or []), "refused": problems}
        bridge = get_bridge()
        params: dict[str, Any] = {"regions": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_regions", _with_units(params, units))
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_add_footprint_fills(
        fills: list[dict[str, Any]],
        footprint_name: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add rectangular fills to a PcbLib footprint in ONE call.

        A fill stays an Altium fill, not a four-point region, so it reads
        back and edits as one. Use it for a grid of paste windows over an
        exposed pad, or a solid block on a mechanical or overlay layer.
        For any other outline use lib_add_footprint_regions.

        Args:
            fills: list of ``{"layer": ..., "x1": .., "y1": .., "x2": ..,
                "y2": ..}``, opposite corners relative to the footprint
                origin, with an optional ``"rotation"`` in degrees about
                the fill's centre. The layer is required: there is no
                default, because a solid shape defaulted onto copper is a
                short. A fill with no area is refused. ``keepout`` and
                ``keepout_for`` as in lib_add_footprint_regions.
            footprint_name: footprint to write into. Empty uses the
                editor's current footprint; a name makes that footprint
                current first and refuses if it cannot.
            units: "mil" (default) or "mm", for every corner, kept exact.

        Returns:
            Dict with added, failed, bad_extent, unknown_layers, total,
            keepouts, keepout_failures, bad_keepouts. A
            fill refused here before sending is listed in ``refused`` with
            the reason.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        payload, problems = _fills_payload(fills)
        if not payload:
            return {"error": "No valid fills", "added": 0,
                    "total": len(fills or []), "refused": problems}
        bridge = get_bridge()
        params: dict[str, Any] = {"fills": payload}
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_fills", _with_units(params, units))
        if isinstance(result, dict) and problems:
            result["refused"] = problems
        return result

    @mcp.tool()
    async def lib_add_footprint_arc(
        x_center: float,
        y_center: float,
        radius: float,
        start_angle: float = 0,
        end_angle: float = 360,
        width: Optional[float] = None,
        layer: str = "TopOverlay",
        footprint_name: str = "",
        units: str = "mil",
        keepout: bool = False,
        keepout_for: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Add an arc to the current footprint.

        Args:
            x_center: Center X in mils
            y_center: Center Y in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees
            end_angle: End angle in degrees
            width: Line width in mils
            layer: Layer name. Default "TopOverlay" (silkscreen). Any
                Altium layer accepted, e.g. "Mechanical1".."Mechanical16"
                for pin-1 / assembly markers.
            footprint_name: footprint to write into. Empty uses the
                editor's current footprint; a name makes that footprint
                current first and refuses if it cannot.
            units: "mil" (default) or "mm", for every length and
                coordinate here, kept exact rather than rounded to
                whole mils.
            keepout, keepout_for: make the arc a keepout, as in
                lib_add_footprint_regions.

        Returns:
            Dictionary confirming arc addition; for a keepout also
            keepout_verified, keepout and keepout_for as read back.
        """
        bridge = get_bridge()
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        keep = _keepout_restrictions(
            {"keepout": keepout, "keepout_for": keepout_for})
        if isinstance(keep, str):
            return {"success": False, "error": keep,
                    "error_code": "BAD_KEEPOUT"}
        params: dict[str, Any] = {
            "x_center": format_length(x_center),
            "y_center": format_length(y_center),
            "radius": format_length(radius),
            "start_angle": start_angle,
            "end_angle": end_angle,
            "width": format_length(
                length_in(units, 10) if width is None else width),
            "layer": layer,
        }
        if keep:
            params["keepout"] = "1"
            params["keepout_for"] = ",".join(keep)
        if footprint_name:
            params["footprint_name"] = footprint_name
        result = await bridge.send_command_async(
            "library.add_footprint_arc", _with_units(params, units))
        return result

    @mcp.tool()
    async def lib_add_footprint_text(
        text: str,
        x: float = 0,
        y: float = 0,
        size: Optional[float] = None,
        width: Optional[float] = None,
        rotation: int = 0,
        layer: str = "TopOverlay",
        use_ttfont: bool = False,
        mirror: bool = False,
        library_path: Optional[str] = None,
        component_name: Optional[str] = None,
        units: str = "mil",
    ) -> dict[str, Any]:
        """Add a text primitive to a PcbLib footprint.

        Args:
            text: The string to place. Required.
            x, y: Position relative to the footprint's origin.
            size: Text height (default 50 mil).
            width: Stroke width (default 8 mil); scale with ``size``.
            rotation: Degrees.
            layer: Layer name (``TopOverlay``, ``BottomOverlay``,
                ``Mechanical1`` ...).
            use_ttfont: TrueType instead of the stroke font.
            mirror: Mirror the text; set it for a BOTTOM layer.
            library_path: .PcbLib to focus first; default the active one.
            component_name: Footprint to switch to first; default the
                current one.
            units: "mil" (default) or "mm", kept exact.

        Returns:
            ``success``, ``footprint``, ``text``, ``layer``, ``x``, ``y``.
        """
        if not text:
            return {"ok": False,
                    "reason": "text is required: pass the string to place"}
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        bridge = get_bridge()
        params: dict[str, Any] = _with_units({
            "text": text,
            "x": format_length(x), "y": format_length(y),
            "size": format_length(length_in(units, 50) if size is None else size),
            "width": format_length(length_in(units, 8) if width is None else width),
            "rotation": rotation, "layer": layer,
        }, units)
        if use_ttfont:
            params["use_ttfont"] = "true"
        if mirror:
            params["mirror"] = "true"
        if library_path:
            params["library_path"] = library_path
        if component_name:
            params["component_name"] = component_name
        result = await bridge.send_command_async(
            "library.add_footprint_text", params,
        )
        return result

    @mcp.tool()
    async def lib_extract_intlib(
        intlib_path: str,
    ) -> dict[str, Any]:
        """Extract .SchLib + .PcbLib sources from an .IntLib.

        Writes the sources into a folder beside the IntLib named after it,
        without opening the IntLib (no "Open Integrated Library" prompt).
        Pass the reported paths as ``library_path`` to the other library
        tools.

        Args:
            intlib_path: Absolute path to the .IntLib file.

        Returns:
            Dict with ``intlib_path``, ``extract_dir``, ``sch_lib_path``,
            ``sch_lib_found``, ``pcb_lib_path``, ``pcb_lib_found``, and
            ``sch_libs`` / ``pcb_libs`` listing every source extracted
            (their names come from inside the IntLib). A ``_found`` flag
            of False means that source did not appear.
        """
        if not intlib_path:
            return {"ok": False, "reason":
                    "intlib_path is required: absolute path to the .IntLib"}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.extract_intlib",
            {"intlib_path": intlib_path},
            timeout=60.0,
        )
        if isinstance(result, dict):
            return _extracted_sources(result)
        return result or {}

    @mcp.tool()
    async def lib_get_footprints(
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Enumerate every footprint in a PcbLib.

        The PcbLib counterpart of ``lib_get_components``.

        Args:
            library_path: Optional .PcbLib path to focus first.
                Defaults to the focused document.

        Returns:
            Dict with ``library_path``, ``count``, ``footprints``
            (a list of ``{name, description}``) and ``current``: the
            name of the footprint the editor has current in that
            library, or "" when none is. Writers called without a
            footprint name, the library origin read and processes such
            as ``PCB:SetComponentReference`` act on that footprint.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.get_footprints", params,
        )
        return result

    @mcp.tool()
    async def lib_audit_footprint_policies(
        library_path: Optional[str] = None,
        policy: Optional[dict] = None,
    ) -> dict[str, Any]:
        """Sweep a PcbLib and flag footprints that break the library's own
        conventions: inconsistent layer usage, pad rules, pin-1 markings,
        courtyard, silkscreen, 3D models, designator style.

        Each convention is the library's most common one, so any house
        style works; ``policy`` pins one instead, e.g.
        ``{"silk_layer": "Top Overlay", "courtyard": true}``. Each finding
        gives footprint, dimension, expected and actual. Designators must
        sit on the average pad centre, within
        ``policy={"designator_center_tol": <mils>}``. One library pass.

        Args:
            library_path: Optional .PcbLib to focus first; defaults to the
                focused library.
            policy: Optional explicit conventions to enforce; omitted
                dimensions are inferred from the library.

        Returns ``{library_path, footprint_count, conventions, findings,
        summary}``, and ``basic_3d_models`` when footprints have only
        extruded, cylinder or sphere bodies and the Config tab does not
        allow basic 3D models: tell the user and ask before replacing any.
        """
        from ..design.footprint_policy import (
            audit_footprint_library,
            plan_footprint_fixes,
        )
        from ..preferences import basic_3d_models_report, is_basic_3d_model

        bridge = get_bridge()
        footprints, resolved_path = await _read_library_geometry(
            bridge, library_path)
        report = audit_footprint_library(footprints, policy=policy)
        report["fixes"] = plan_footprint_fixes(report)
        report["library_path"] = resolved_path
        report.update(basic_3d_models_report([
            str(fp.get("name") or "") for fp in footprints
            if "step_bodies" in fp
            and is_basic_3d_model(int(fp.get("bodies") or 0),
                                  int(fp.get("step_bodies") or 0))]))
        return report

    @mcp.tool()
    async def lib_convert_designators_to_stroke(
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Convert every TrueType ``.Designator`` in a PcbLib to a stroke font.

        A TrueType designator's position reverts on reload, so it cannot be
        centred. This clears ``UseTTFonts``, ``Bold`` and ``Italic``, reads
        back, saves and reloads; ``lib_fix_designators`` can then centre
        them.

        Returns ``{library_path, designators, converted, names, saved}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        res = await bridge.send_command_async(
            "library.convert_designators_to_stroke", params,
            timeout=_GEOMETRY_TIMEOUT)
        res = res if isinstance(res, dict) else {}
        saved = False
        if res.get("converted"):
            resolved = res.get("library_path") or library_path
            try:
                saved, why = await _save_library(bridge, resolved)
                if not saved:
                    res.setdefault("errors", []).append(f"save failed: {why}")
            except Exception as e:
                res.setdefault("errors", []).append(f"save failed: {e}")
            if not await _reload_library(bridge, resolved):
                res.setdefault("errors", []).append(
                    "reload failed: reads may show the library as it was")
        res["saved"] = saved
        return res

    @mcp.tool()
    async def lib_reload_library(library_path: str) -> dict[str, Any]:
        """Close and reopen a PcbLib so Altium rebuilds its caches from disk.

        A text's extent is not refreshed after it moves or is resized until
        the library is reloaded, so reload between a write and the next read.

        SAVE FIRST: this does not save, and closing a dirty document loses the
        edits or raises a prompt. ``lib_fix_designators`` already does this.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.reload_library", {"library_path": library_path},
            timeout=_GEOMETRY_TIMEOUT)

    @mcp.tool()
    async def lib_probe_designator(
        footprint_name: str,
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Diagnostic: dump one footprint's raw designator geometry.

        Read-only. Returns the footprint origin and bounding rectangle, the pad
        extents, and the ``.Designator`` anchor, bounding rectangle, size and
        width, in Altium's internal units.

        Returns ``{footprint, fp_x, fp_y, fp_rect, pad_count, pad_rect,
        desig_anchor, desig_rect, desig_size, desig_width, desig_text}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"footprint_name": footprint_name}
        if library_path:
            params["library_path"] = library_path
        return await bridge.send_command_async(
            "library.probe_designator", params, timeout=_GEOMETRY_TIMEOUT)

    @mcp.tool()
    async def lib_fix_designators(
        library_path: Optional[str] = None,
        dry_run: bool = True,
        fix_layer: bool = True,
        fix_center: bool = True,
        fix_height: bool = False,
        add_missing: bool = False,
        policy: Optional[dict] = None,
    ) -> dict[str, Any]:
        """Bring every footprint's ``.Designator`` onto the library's OWN
        convention: the layer, height and centring the majority already use.

        The conventions are inferred from this library (see
        ``lib_audit_footprint_policies``); ``policy`` overrides them.
        "Centred" means on the average pad centre. A dry run by default.
        Applying repeats apply, save, reload until nothing is left; a few
        designators may not persist and come back in ``unrepairable``
        with ``converged: false``. ``applied`` counts only writes
        confirmed by read-back.

        Args:
            library_path: .PcbLib to fix; defaults to the focused library.
            dry_run: report the plan without writing (default True).
            fix_layer: move designators that are not on the convention
                layer onto it.
            fix_center: re-centre designators beyond the library's tolerance.
            fix_height: also normalise text height to the library norm.
            add_missing: create a ``.Designator`` on footprints that lack one.
            policy: explicit conventions, e.g.
                ``{"designator_center_tol": 50, "designator_height": 20}``.

        Returns ``{library_path, dry_run, conventions, planned, applied,
        created, passes, converged, failed, skipped, actions}``.
        """
        from ..design.footprint_policy import plan_designator_repairs

        bridge = get_bridge()
        footprints, resolved_path = await _read_library_geometry(
            bridge, library_path)
        if not footprints:
            return {"success": False,
                    "error": "no footprints (open the PcbLib)"}

        plan = plan_designator_repairs(
            footprints, fix_layer=fix_layer, fix_center=fix_center,
            fix_height=fix_height, add_missing=add_missing, policy=policy)
        actions = plan["actions"]

        result: dict[str, Any] = {
            "library_path": resolved_path,
            "dry_run": dry_run,
            "conventions": plan["conventions"],
            "planned": len(actions),
            "skipped": plan["skipped"],
            "actions": actions,
        }
        if dry_run or not actions:
            result["applied"] = 0
            result["failed"] = []
            return result

        # Baseline BEFORE any write: the loop rebinds `footprints` each pass,
        # and blaming a write for duplicates that were already there makes the
        # guard cry wolf and stop being believed.
        from ..design.footprint_policy import _designator_count
        before_dupes = {fp.get("name") for fp in footprints
                        if _designator_count(fp) > 1}

        # Apply, save, RELOAD, re-plan -- until nothing is left to do.
        #
        # One pass is never enough. Altium caches each text's BoundingRectangle
        # at load and does not refresh it when XLocation or Size changes, so
        # after a write every rectangle in memory is stale. Centring is computed
        # from that rectangle, so a second pass in the same session would move
        # designators by a wrong delta. Reloading the document drops the caches;
        # the next read gets true geometry. Resizing a text also changes its
        # box, so height fixes and centring genuinely need separate passes.
        failed: list[dict] = []
        applied, created, saved, passes = 0, 0, False, 0
        touched: set = set()

        while actions and passes < _MAX_PASSES:
            passes += 1
            touched.update(a["footprint"] for a in actions)
            a, c = await _apply_edits(bridge, actions, resolved_path, failed)
            applied += a
            created += c
            if not a:
                break

            try:
                saved, why = await _save_library(bridge, resolved_path)
            except Exception as e:
                saved, why = False, str(e)
            if not saved:
                failed.append({"footprint": "*", "error": f"save failed: {why}"})
                break

            if not await _reload_library(bridge, resolved_path):
                failed.append({
                    "footprint": "*",
                    "error": "library reload failed; stopping after one pass "
                             "(further passes would read a stale bounding-box "
                             "cache and misplace designators)"})
                break

            footprints, _ = await _read_library_geometry(bridge, resolved_path)
            next_actions = plan_designator_repairs(
                footprints, fix_layer=fix_layer, fix_center=fix_center,
                fix_height=fix_height, add_missing=add_missing,
                policy=policy)["actions"]

            # A pass that changes nothing will never change anything. Repeating
            # it burns passes and, worse, reports a growing `applied` count for
            # edits that are not landing.
            if _same_plan(actions, next_actions):
                stuck = [a["footprint"] for a in next_actions]
                failed.append({
                    "footprint": "*",
                    "error": f"{len(stuck)} designators would not move; "
                             f"stopping (no progress): {', '.join(stuck[:10])}"})
                actions = next_actions
                break
            actions = next_actions

        result["passes"] = passes
        result["converged"] = not actions
        if actions:
            result["remaining"] = len(actions)
            result["unrepairable"] = [a["footprint"] for a in actions][:25]

        # Read the library BACK and confirm no footprint gained a second
        # .Designator. A create that lands on the wrong component is invisible
        # to the writer, so the only honest check is to re-measure.
        if applied:
            from ..design.footprint_policy import _designator_offsets

            after, _ = await _read_library_geometry(bridge, resolved_path)
            dupes = [fp.get("name") for fp in after
                     if _designator_count(fp) > 1
                     and fp.get("name") not in before_dupes]
            result["verified_no_duplicates"] = not dupes
            result["preexisting_duplicates"] = sorted(before_dupes)
            if dupes:
                result["duplicates_created"] = dupes[:25]
                failed.append({
                    "footprint": "*",
                    "error": f"{len(dupes)} footprints now have duplicate "
                             f".Designator strings: RESTORE FROM BACKUP"})

            # A designator left at the board origin instead of on its part sits
            # tens of thousands of mils away. Nothing legitimate does that.
            stray = [fp.get("name") for fp, off, _, _ in
                     _designator_offsets(after)
                     if fp.get("name") in touched and off > _STRAY_MILS]
            result["verified_no_stray_designators"] = not stray
            if stray:
                result["strays_created"] = stray[:25]
                failed.append({
                    "footprint": "*",
                    "error": f"{len(stray)} designators landed >{_STRAY_MILS} "
                             f"mils from their pads: RESTORE FROM BACKUP"})

        result["applied"] = applied
        result["created"] = created
        result["failed"] = failed
        result["saved"] = saved
        return result

    # =========================================================================
    # Component Linking
    # =========================================================================

    @mcp.tool()
    async def lib_update_footprint_heights_from_3d(
        mode: str = "raise",
    ) -> dict[str, Any]:
        """Set every footprint's height in the active PcbLib from its
        tallest 3D body, for the height-clearance DRC (a height of 0
        makes that rule pass silently).

        Args:
            mode: ``raise`` (default) only increases a height, so a
                hand-set one survives. ``match`` also lowers it to the
                model; use it when heights are too tall. For one
                footprint, or one with no model, use
                ``lib_set_footprint_height``.

        A footprint with no 3D body is never set to 0; it is listed in
        ``without_model``. The library is not saved; review ``items``
        and save in Altium.

        Returns:
            Dict with ``mode``, ``inspected``, ``updated``, ``lowered``,
            ``without_model``, ``without_model_names``, and ``items``
            (``{name, old_height_mm, new_height_mm}`` per footprint).
        """
        mode = (mode or "raise").strip().lower()
        if mode not in ("raise", "match"):
            return {
                "ok": False,
                "reason": (
                    f"mode must be 'raise' (only increase, the default) or "
                    f"'match' (also lower to the model). Got {mode!r}."),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.update_footprint_heights_from_3d", {"mode": mode},
            timeout=60.0,
        )

    @mcp.tool()
    async def lib_set_footprint_height(
        height_mm: float,
        footprint_name: str = "",
    ) -> dict[str, Any]:
        """Set one footprint's Height directly, up or down.

        For a part with no 3D model, or a wrong one. The height drives the
        height-clearance DRC: too tall flags parts that are fine, and ZERO
        DISABLES the check for that footprint (the reply says so).

        Args:
            height_mm: the height in MILLIMETRES, not mils. Must be
                non-negative.
            footprint_name: which footprint. Empty uses the library's
                current component.

        Returns:
            ``{name, old_height_mm, new_height_mm, changed, saved,
            save_note, note}``. ``saved`` is always false: the library
            is modified in memory and left for you to review and save.
        """
        try:
            height = float(height_mm)
        except (TypeError, ValueError):
            return {"ok": False,
                    "reason": f"height_mm must be a number, got {height_mm!r}"}
        if height < 0 or height != height:      # NaN fails both comparisons
            return {"ok": False,
                    "reason": (f"height_mm must be a non-negative number of "
                               f"millimetres, got {height_mm!r}")}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_footprint_height",
            {"height_mm": height, "footprint_name": footprint_name},
        )

    @mcp.tool()
    @bulk_items_by(_links_together)
    async def lib_link_footprint(
        component_name: str,
        footprint_name: str,
        footprint_library: str = "",
        replace: bool = True,
        pin_map: Optional[dict[str, Union[str, list[str]]]] = None,
    ) -> dict[str, Any]:
        """Link a footprint to a schematic component in the open SchLib
        (brought forward itself).

        With replace=True (default) existing footprint models are removed
        first; False adds another.

        The symbol's pin numbers are compared with the footprint's pad
        names first (its .PcbLib must be open): a pin with no pad or a
        named plated pad with no pin refuses the link. Unnamed pads and
        unplated holes are left out.

        Args:
            component_name: Name of the schematic component, made current
                first. Empty uses the current component.
            footprint_name: Name of the footprint to link
            footprint_library: Not applied: the footprint is bound by
                name, so install its library and keep names unambiguous.
            replace: remove existing footprint models before adding (default True)
            pin_map: Pads of the pins whose number is not their pad's name,
                e.g. {"A": "2", "K": ["1", "3"]}; the comparison follows it.
                Needs component_name. ``pin_map`` in the reply is the read-back.

        Returns:
            {success, footprint, replaced, footprints, pin_pad_parity}:
            ``footprints`` is read back from the component. Altium's Models pane is
            not redrawn after a scripted link and can show the previous
            part; this list is the link as stored.
        """
        return await _link_footprint(component_name, footprint_name, replace,
                                     pin_map=pin_map)

    @mcp.tool()
    async def lib_link_3d_model(
        component_name: str,
        model_path: str,
        offset_x: float = 0,
        offset_y: float = 0,
        offset_z: float = 0,
        rotation_x: float = 0,
        rotation_y: float = 0,
        rotation_z: float = 0,
        replace_existing: bool = True,
    ) -> dict[str, Any]:
        """Link a 3D STEP model to a footprint in the ACTIVE .PcbLib, as a
        component body (drives the 3D view and height DRC).

        The footprint's existing 3D bodies are removed first
        (``replace_existing``, reported as ``replaced_bodies``).

        Args:
            component_name: Footprint name (empty: the current footprint).
            model_path: Existing .step/.stp file.
            offset_x: X offset in mils from the footprint's origin (the
                body is moved onto that origin first).
            offset_y: Y offset in mils.
            offset_z: Standoff height in mils (lifts the body).
            rotation_x, rotation_y, rotation_z: degrees, set on the
                model before it is bound to the body. It cannot be read back, so
                ``applied.rotation`` says it was written, not checked.
            replace_existing: remove the footprint's 3D bodies before
                linking (default True); False adds this one beside them,
                for a part built from several models.

        Returns:
            ``success``, ``footprint``, ``model``,
            ``footprint_origin_mils``, ``moved_to_footprint_origin``
            (false: the body may sit away from the footprint) and
            ``applied`` {standoff_height, rotation, offset_xy}; false
            means not written, including a zero left at its default.
        """
        bridge = get_bridge()
        replaced = (await _remove_old_bodies(bridge, component_name)
                    if replace_existing else None)
        result = await bridge.send_command_async(
            "library.link_3d_model",
            {
                "component_name": component_name,
                "model_path": model_path,
                "offset_x": offset_x,
                "offset_y": offset_y,
                "offset_z": offset_z,
                "rotation_x": rotation_x,
                "rotation_y": rotation_y,
                "rotation_z": rotation_z,
            },
        )
        if isinstance(result, dict) and replaced is not None:
            result["replaced_bodies"] = replaced
        return result

    @mcp.tool()
    async def lib_auto_link_3d_models(
        model_dir: str,
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Batch-link STEP models to footprints by matching file names.

        Enumerates every footprint in the PcbLib, scans `model_dir` for
        .step/.stp files, and links each footprint whose name matches a model
        file's stem (case-insensitive). No offset or rotation is set.

        Args:
            model_dir: Folder containing .step/.stp model files.
            library_path: Optional .PcbLib to focus first; uses the focused
                document otherwise.

        Returns:
            {"linked": [{footprint, model}], "unmatched_footprints": [...],
             "unused_models": [...]}.
        """
        from pathlib import Path

        d = Path(model_dir)
        if not d.is_dir():
            return {"success": False, "error": f"not a directory: {model_dir}"}

        models: dict[str, str] = {}
        for f in d.iterdir():
            if f.is_file() and f.suffix.lower() in (".step", ".stp"):
                models[f.stem.lower()] = str(f)

        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        fp_data = await bridge.send_command_async("library.get_footprints", params)
        footprints = fp_data.get("footprints", []) if isinstance(fp_data, dict) else []

        linked: list[dict[str, str]] = []
        unmatched: list[str] = []
        used: set[str] = set()
        for fp in footprints:
            fname = str(fp.get("name", "")).strip()
            key = fname.lower()
            if key in models:
                await bridge.send_command_async(
                    "library.link_3d_model",
                    {
                        "component_name": fname,
                        "model_path": models[key],
                        "offset_x": 0, "offset_y": 0, "offset_z": 0,
                        "rotation_x": 0, "rotation_y": 0, "rotation_z": 0,
                    },
                )
                linked.append({"footprint": fname, "model": models[key]})
                used.add(key)
            else:
                unmatched.append(fname)

        return {
            "success": True,
            "linked": linked,
            "unmatched_footprints": unmatched,
            "unused_models": [models[k] for k in models if k not in used],
        }

    # =========================================================================
    # Library Search and Information
    # =========================================================================

    @mcp.tool()
    async def lib_get_components(
        library_path: Optional[str] = None,
        with_parameters: bool = False,
        with_designator: bool = False,
        exact_part_counts: bool = False,
    ) -> dict[str, Any]:
        """List the components in a library: name, alias_name, part_count,
        description, fast. ``part_count`` here can read one high; use
        lib_get_component_details when it matters.

        Args:
            library_path: Library path (default: the active library).
            with_parameters: Add each component's parameters (slow on
                large libraries; for one symbol use
                lib_get_component_details).
            with_designator: Add each default designator ("U?"); also
                loads every symbol, so slow on large libraries.
            exact_part_counts: Count each symbol's parts in the open
                library (opening it if needed) instead of the file
                reader's count, which can be one high. Rows then carry
                ``part_count_checked``.

        Returns:
            ``count`` and ``components`` [{index, name, alias_name,
            part_count, description, parameters?, designator?}]. Pass
            ``index`` as component_index to the details, delete and
            rename tools when a name has characters you cannot type.
            The list is the SAVED file. When the library is open, two more
            keys compare it with the symbols in memory:
            ``unsaved_symbols`` (in the open library, not yet in the file,
            for example renamed or new) and
            ``saved_names_not_in_open_library`` (in the file, gone from the
            open library). Name a symbol as the open library has it.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if library_path:
            params["library_path"] = library_path
        if with_parameters:
            params["with_parameters"] = "true"
        if with_designator:
            params["with_designator"] = "true"
        if exact_part_counts:
            params["exact_part_counts"] = "true"
        result = await bridge.send_command_async("library.get_components", params)
        if isinstance(result, dict):
            return tag_response(
                result, components=result, context="lib_get_components"
            )
        return result or {}

    @mcp.tool()
    async def lib_search(
        query: str,
        search_type: str = "all",
        library_path: Optional[str] = None,
        limit: int = 100,
        include_dblibs: bool = True,
    ) -> dict[str, Any]:
        """Search open SchLib documents and installed database libraries.

        Searched: every .SchLib open (in a project or standalone) and every
        installed DbLib, case-insensitive substring. NOT searched: IntLibs,
        query/SVN libraries, workspace components, closed SchLibs, so 0
        hits is not "no such part"; ``not_searched`` and ``coverage_note``
        say what was skipped. It reads files ON DISK: a symbol created and
        not yet saved is not found (use lib_get_component_details).
        DbLib rows match on every column (MPN, value) and are marked
        ``source: "dblib"``; lib_dblib_search narrows to a table.

        DATASHEET DISCIPLINE: fetch a part's datasheet before recommending
        it; do not go on symbol metadata alone.

        Args:
            query: Substring to match.
            search_type: "all" (name, alias, description; default),
                "name", "description", or "parameters" (slow).
            library_path: Restrict to one .SchLib or .DbLib.
            limit: Cap on matches, SchLib and DbLib together (default 100).
            include_dblibs: Also search installed DbLibs (default True;
                slower on large databases).

        Returns:
            ``query``, ``search_type``, ``count``, ``limit``,
            ``truncated``, ``results`` [{name, alias_name, description,
            library_path, part_count, source}; DbLib rows add table,
            key_field, symbol_ref, symbol_library, footprints,
            matched_field], ``_datasheet_guidance``,
            ``libraries_searched``, ``not_searched`` [{library_path,
            library_type, reason}], ``dblib_searches``, ``coverage_note``.
        """
        bridge = get_bridge()
        if library_path and is_dblib_path(library_path):
            result = await _search_named_dblib(
                bridge, library_path, query, search_type, limit)
            if result.get("success") is False:
                return result
            synthetic = {"components": result.get("results") or []}
            return tag_response(
                result, components=synthetic, context="lib_search"
            )
        params: dict[str, Any] = {
            "query": query,
            "search_type": search_type,
            "limit": str(limit),
        }
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async("library.search", params)
        if isinstance(result, list):
            result = {"results": result}
        if isinstance(result, dict) and "error" not in result:
            for row in result.get("results") or []:
                if isinstance(row, dict):
                    row.setdefault("source", "schlib")
            result.update(await _search_coverage(bridge, library_path))
            if not library_path:
                await _search_dblibs(bridge, result, query, limit, include_dblibs)
        if isinstance(result, dict):
            synthetic = {"components": (
                result.get("results") or result.get("components") or []
            )}
            return tag_response(
                result, components=synthetic, context="lib_search"
            )
        return result

    # =========================================================================
    # Database libraries (DbLib)
    # =========================================================================

    @mcp.tool()
    async def lib_dblib_info(
        library_path: str,
        with_fields: bool = True,
    ) -> dict[str, Any]:
        """What a database library (.DbLib) declares, and how it connects.

        Call it first on an unfamiliar DbLib: per table it names the key
        column and the symbol and footprint columns that
        ``lib_dblib_get_record`` and ``sch_place_dblib_component`` take.
        The password is never returned (``redacted``, ``has_password``).
        ``key_field_source`` says how the key was found; ``first_column``
        is a guess. Altium answers for the library; the file is not
        opened. A library that is not installed is installed for the read
        and uninstalled after it.

        Args:
            library_path: Full path of the .DbLib (or .SVNDbLib);
                lib_get_installed_libraries lists installed ones.
            with_fields: Connect read-only to list each table's columns
                (default True). False asks Altium only.

        Returns:
            {"library_path", "connection": {"provider", "kind" (access /
            excel / sql_server / odbc / oracle / other), "data_source",
            "has_password", "redacted", "read_only"}, "left_quote",
            "right_quote", "search_path", "table_count", "tables": [{"name",
            "enabled", "schema", "key_field", "key_field_source",
            "key_field_found", "symbol_ref_field", "symbol_library_field",
            "description_field", "footprint_fields": [{"ref_field",
            "library_field"}], "fields" (null when not read), "field_count",
            "error", "settings"}], "fields_included",
            "connected" (null when no connection was attempted)}.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        bridge = get_bridge()
        params: dict[str, Any] = {"library_path": library_path}
        if not with_fields:
            params["with_fields"] = "false"
        result = await bridge.send_command_async(
            "library.get_dblib_info", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def lib_dblib_search(
        query: str,
        library_path: Optional[str] = None,
        table: Optional[str] = None,
        fields: Optional[list[str]] = None,
        limit: int = 50,
        max_rows: int = 20000,
    ) -> dict[str, Any]:
        """Search database libraries (.DbLib) for components, read-only.

        Case-insensitive substring match over every row of every enabled
        table (lib_search folds these in already; this narrows to a table
        or columns). The query never reaches the database as SQL: rows
        are read and matched inside Altium, bounded by ``max_rows``
        (``scan_capped`` says the bound was hit).

        Args:
            query: Text to find (case-insensitive substring).
            library_path: One .DbLib to search. Omitted, every installed
                database library is searched.
            table: One table the DbLib declares (as lib_dblib_info names
                it). Omitted, every enabled table.
            fields: Column names to match. Omitted, every column. A name
                a table lacks is reported under ``unknown_fields``.
            limit: Cap on returned rows (1 to 1000, default 50).
            max_rows: Cap on rows read in total (default 20000).

        Returns:
            "query", "count", "limit", "truncated", "rows_scanned",
            "scan_capped", "libraries" (per library: searched, an error
            code, tables searched and failed, unknown_fields), and
            "results" (library_path, table, key, key_field, symbol_ref,
            symbol_library, footprints, description, matched_field,
            matched_value). No connection string is ever returned.
        """
        if not isinstance(query, str) or not query.strip():
            return {"success": False, "error": "query is required"}
        if library_path:
            refusal = dblib_path_refusal(library_path)
            if refusal:
                return refusal
        if not 1 <= int(limit) <= 1000:
            return {"success": False, "error": "limit must be between 1 and 1000"}
        if int(max_rows) < 1:
            return {"success": False, "error": "max_rows must be at least 1"}
        names = [str(f).strip() for f in (fields or [])]
        if any(not n or "|" in n for n in names):
            return {"success": False,
                    "error": ("each entry in fields must be a non-empty column "
                              "name without '|', which separates them on the "
                              "way to Altium")}
        params: dict[str, Any] = {
            "query": query,
            "limit": str(int(limit)),
            "max_rows": str(int(max_rows)),
        }
        if library_path:
            params["library_path"] = library_path
        if table:
            params["table"] = table
        if names:
            params["fields"] = "|".join(names)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.query_dblib", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def lib_dblib_get_record(
        library_path: str,
        table: str,
        key: str,
        key_field: Optional[str] = None,
    ) -> dict[str, Any]:
        """Every column of one row of a database library table.

        The row is found by its key, the value in the table's key column
        (``key`` in a ``lib_dblib_search`` result; the column is
        ``key_field`` in ``lib_dblib_info``). The key is passed to the
        database as a parameter, never as SQL text. ``lookup`` says how
        the row was found: ``parameter`` when the database matched it,
        ``scan`` when the parameterised query could not run and the
        table was read and compared instead.

        Args:
            library_path: Full path of the .DbLib file.
            table: A table the DbLib declares.
            key: The row's key value.
            key_field: Optional column to match instead of the DbLib's
                own key column; it must be a column of the table.

        Returns:
            {"library_path", "table", "key", "key_field",
            "key_field_source", "lookup", "found", "match_count",
            "rows_scanned", "scan_capped", "symbol_ref", "symbol_library",
            "footprints": [{"ref", "library"}], "description",
            "fields": {column: value}}. ``found`` False is an answer, not
            an error: the key is not in that table. ``match_count`` above
            1 means the key is not unique and the first row is shown.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        if not isinstance(table, str) or not table.strip():
            return {"success": False, "error": "table is required"}
        if not isinstance(key, str) or not key.strip():
            return {"success": False, "error": "key is required"}
        params: dict[str, Any] = {
            "library_path": library_path, "table": table, "key": key,
        }
        if key_field:
            params["key_field"] = key_field
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.get_dblib_record", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def sch_place_dblib_component(
        library_path: str,
        table: str,
        key: str,
        x: float,
        y: float,
        rotation: int = 0,
        designator: Optional[str] = None,
        sheet_path: Optional[str] = None,
        part_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Place one database library (DbLib) part on a schematic sheet.

        Altium builds the part from the row (symbol, footprints,
        parameters and database link) and drops it at (x, y), with no
        cursor or click. The DbLib must be installed (lib_install_library)
        or in the project, or the call is refused. ``database_linked``
        says whether the placed part kept its link. For a whole sheet use
        sch_draw_template instead.

        Args:
            library_path: Full path of the .DbLib file.
            table: A table the DbLib declares.
            key: The row's key value (``key`` in a lib_dblib_search
                result).
            x, y: Location in mils.
            rotation: 0, 90, 180 or 270.
            designator: Optional designator to stamp on the part.
            sheet_path: Optional .SchDoc path; default the active sheet.
            part_id: Which part of a multi-part component to place, from
                1 (A); part 1 when left out.

        Returns:
            "placed", "library_path", "table", "key", "lib_reference",
            "database_table", "database_linked", "x", "y", "rotation",
            "part_id" (read back), "part_count", "part_id_applied",
            "designator", "bbox" (body + visible labels), "body_bbox",
            "visible_labels"; "reason" PART_REFUSED when part_id did not take.
        """
        refusal = dblib_path_refusal(library_path)
        if refusal:
            return refusal
        if not isinstance(table, str) or not table.strip():
            return {"success": False, "error": "table is required"}
        if not isinstance(key, str) or not key.strip():
            return {"success": False, "error": "key is required"}
        if int(rotation) not in (0, 90, 180, 270):
            return {"success": False, "error": "rotation must be 0, 90, 180 or 270"}
        if part_id is not None and int(part_id) < 1:
            return {"success": False, "error": "part_id must be 1 or more"}
        params: dict[str, Any] = {
            "library_path": library_path, "table": table, "key": key,
            "x": _mils(x), "y": _mils(y), "rotation": str(int(rotation)),
        }
        if designator:
            params["designator"] = designator
        if sheet_path:
            params["sheet_path"] = sheet_path
        if part_id is not None:
            params["part_id"] = str(int(part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.place_dblib_component", params, timeout=_DBLIB_TIMEOUT)
        return redact_reply(result)

    @mcp.tool()
    async def sch_place_dblib_rows(
        rows: list[dict[str, Any]],
        library_path: str = "",
        table: str = "",
        sheet_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Place many database library (DbLib) rows on one sheet in ONE call.

        Every row goes down as sch_place_dblib_component places one: the
        symbol, footprints, parameters and database link from the row, no
        cursor, then read back. Each library and table is checked once. A
        row Altium cannot build is reported with its reason and the rest
        are still placed.

        Args:
            rows: ``{"key", "x", "y"}`` each, optionally ``rotation`` (0,
                90, 180, 270), ``designator``, ``part_id`` (from 1, default 1), and
                ``table`` or ``library_path`` where it is not the call's.
            library_path: The .DbLib of rows that name none.
            table: The table of rows that name none.
            sheet_path: The .SchDoc; defaults to the active sheet.

        Returns:
            ``sheet``, ``placed``, ``refused`` and ``rows``: per row its
            ``row`` number and what sch_place_dblib_component reads back,
            or ``placed`` false with the ``reason``.
        """
        fields = ("key", "x", "y", "rotation", "designator", "part_id", "table",
                  "library_path")

        def op_for(n: int, row: Any) -> tuple[str, str]:
            """The row as a batch op and its library; ValueError says why not."""
            if not isinstance(row, dict):
                raise ValueError(f"rows[{n}] is not an object")
            extra = sorted(set(row) - set(fields))
            if extra:
                raise ValueError(f"rows[{n}] has {', '.join(extra)}; the fields are "
                                 + ", ".join(fields))
            text = {k: str(row.get(k) or "").strip() for k in
                    ("key", "designator", "table", "library_path")}
            text["table"] = text["table"] or table.strip()
            text["library_path"] = text["library_path"] or library_path
            if not text["key"] or not text["table"]:
                raise ValueError(f"rows[{n}] needs a key and a table (its own or the call's)")
            for k, v in text.items():
                if ";" in v or "~~" in v:
                    raise ValueError(f"rows[{n}].{k} holds ';' or '~~', which the batch "
                                     "format cannot carry")
            try:
                at = (float(row.get("x", 0)), float(row.get("y", 0)))
                turn, part = int(row.get("rotation", 0)), int(row.get("part_id") or 0)
            except (TypeError, ValueError):
                raise ValueError(f"rows[{n}]: x, y, rotation and part_id are numbers") from None
            if turn not in (0, 90, 180, 270) or part < 0:
                raise ValueError(f"rows[{n}]: rotation is 0, 90, 180 or 270 and part_id "
                                 "counts from 1")
            parts = [f"key={text['key']}", f"table={text['table']}",
                     f"library_path={text['library_path']}",
                     f"x={_mils(at[0])}", f"y={_mils(at[1])}", f"rotation={turn}"]
            parts += [f"part_id={part}"] if part else []
            parts += [f"designator={text['designator']}"] if text["designator"] else []
            return ";".join(parts), text["library_path"]

        if not isinstance(rows, list) or not rows:
            return {"success": False, "error": "rows is a list of {key, x, y}"}
        try:
            built = [op_for(n, row) for n, row in enumerate(rows)]
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        for lib in sorted({lib for _, lib in built}):
            refusal = dblib_path_refusal(lib)
            if refusal:
                return refusal
        params: dict[str, Any] = {"rows": "~~".join(op for op, _ in built)}
        if sheet_path:
            params["sheet_path"] = sheet_path
        reply = await get_bridge().send_command_async(
            "library.place_dblib_rows", params,
            timeout=_DBLIB_TIMEOUT + 30.0 * len(built))
        return redact_reply(reply)

    @mcp.tool()
    async def lib_get_component_details(
        component_name: str = "",
        library_path: Optional[str] = None,
        component_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Everything about one library symbol in one call: metadata, pins,
        parameters, models, and the style (font_id, color, is_hidden, x,
        y, orientation, justification) of its designator, comment and
        parameters. obj_get_font_spec expands a font_id. Naming
        library_path opens (focuses) that library; nothing is saved.

        DATASHEET DISCIPLINE: pins, parameters and MPN here are hints;
        fetch the datasheet and cite it before stating a pin or rating.

        Args:
            component_name: LibRef in the .SchLib.
            library_path: .SchLib path (default: the focused library).
            component_index: ``index`` from lib_get_components, for a name
                with characters you cannot reproduce. Give exactly one of
                name or index.

        Returns:
            name, library_path, description, alias_name, part_count (the
            file reader's), part_count_live (the open symbol's),
            parts_with_pins (highest part that has pins) and a
            part_count_note when they disagree, pin_count;
            ``designator`` and ``comment`` (text plus style);
            ``pins`` [{designator, name, electrical_type, x, y,
            orientation, hidden, label_hidden}]; ``parameters`` (name ->
            value); ``parameter_styles``; ``models`` [{model_name,
            model_type, is_current, datafile_links}];
            ``_datasheet_guidance``.
        """
        if not component_name and component_index is None:
            return {"ok": False, "reason":
                    "provide component_name or component_index to pick "
                    "the part"}
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.get_component_details", params,
        )
        if isinstance(result, dict):
            mfr = ""
            mpn = ""
            params = result.get("parameters") or {}
            if isinstance(params, dict):
                mfr = str(
                    params.get("Manufacturer")
                    or params.get("manufacturer")
                    or ""
                ).strip()
                mpn = str(
                    params.get("ManufacturerPartNumber")
                    or params.get("Manufacturer Part Number")
                    or params.get("Partnumber")
                    or params.get("PartNumber")
                    or params.get("Comment")
                    or ""
                ).strip()
            if not mpn:
                mpn = str(result.get("name") or component_name or "").strip()
            explicit = (
                [{"manufacturer": mfr, "part_number": mpn, "designators": ""}]
                if mpn
                else []
            )
            return tag_response(
                result,
                explicit_parts=explicit,
                context="lib_get_component_details",
            )
        return result

    @mcp.tool()
    async def lib_audit_styles(
        library_path: Optional[str] = None,
        with_comment: bool = False,
        with_parameters: bool = False,
        with_pins: bool = False,
        expect_designator_font_id: Optional[int] = None,
        expect_designator_color: Optional[int] = None,
        limit: int = 5000,
        timeout: Optional[float] = None,
        check_standard_symbols: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Audit label styles across every symbol of a library in one call.

        Reports each symbol's designator style; comment, parameter styles
        and pins are opt-in. With an ``expect_designator_*`` filter only
        the symbols that do NOT match come back.
        ``check_standard_symbols`` adds ``standard_symbol_warnings``:
        amplifiers drawn as a rectangle instead of a triangle (warns only).

        Args:
            library_path: .SchLib (default: the focused one).
            with_comment: Add the comment style.
            with_parameters: Add parameter styles (slower).
            with_pins: Add pins, ``body`` (rectangle and polygon counts)
                and description.
            check_standard_symbols: Flag rectangular amplifiers (implies
                with_pins).
            expect_designator_font_id: Keep only symbols whose designator
                font differs.
            expect_designator_color: Keep only symbols whose designator
                colour differs (BGR int, e.g. 8388608 for navy).
            limit: Cap on symbols returned (default 5000).
            timeout: Poll timeout in seconds.
            refresh: SAVE the library and read it back in first. Symbols
                are listed from the saved file, so ones created or changed
                since the last save are otherwise missing or stale.

        Returns:
            library_path, count, mismatch_count, limit, truncated,
            filter_applied, refreshed, ``components`` [{name, designator,
            mismatched, comment?, pins?, parameter_styles?}].
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"limit": str(limit)}
        if library_path:
            params["library_path"] = library_path
        if with_comment:
            params["with_comment"] = "true"
        if with_parameters:
            params["with_parameters"] = "true"
        if with_pins or check_standard_symbols:
            params["with_pins"] = "true"
        if expect_designator_font_id is not None:
            params["expect_designator_font_id"] = str(expect_designator_font_id)
        if expect_designator_color is not None:
            params["expect_designator_color"] = str(expect_designator_color)
        if refresh:
            params["refresh"] = "true"
        result = await bridge.send_command_async(
            "library.audit_styles", params, timeout=timeout,
        )
        result = result or {}
        if check_standard_symbols and isinstance(result, dict):
            result["standard_symbol_warnings"] = _standard_symbol_warnings(
                result.get("components") or [])
        return result

    @mcp.tool()
    async def lib_set_label_formats(
        ops: list[dict[str, Any]],
        component_name: Optional[str] = None,
        library_path: Optional[str] = None,
        only_mismatched: bool = True,
        limit: int = 5000,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Set label styles on SchLib symbols, several targets in ONE call
        (no single-target variant), across one symbol or the whole library.

        Each op writes only the fields it gives (at least one):
            {"target": "designator" | "comment" | "parameter:<Name>",
             "font_id", "color" (BGR int), "is_hidden", "orientation"
             (0/90/180/270), "justification", "x", "y" (mils, symbol
             frame), "text" (e.g. "=Partnumber" on the comment)}
        Resolve font_id with ``obj_get_font_id`` / ``obj_get_font_spec``.

        Args:
            ops: Non-empty list of ops; targets cannot contain ';' or
                '~~'.
            component_name: One symbol only; omit for the whole library.
            library_path: .SchLib (default: the focused one).
            only_mismatched: Skip labels already matching (default True).
            limit: Cap on components in a library walk.
            timeout: Poll timeout override.

        Returns:
            library_path, scope ("single"|"bulk"), total, limit,
            truncated, and ``ops`` [{target, modified, already_compliant,
            missing_target, failed}].
        """
        if not ops:
            return {"ok": False,
                    "reason": "ops must be a non-empty list of style ops"}
        encoded_ops: list[str] = []
        for i, op in enumerate(ops):
            if not isinstance(op, dict):
                return {"ok": False,
                        "reason": f"ops[{i}] must be a dict of style keys"}
            target = op.get("target", "designator")
            if (not isinstance(target, str) or ";" in target
                    or "~~" in target):
                return {"ok": False, "reason":
                        f"ops[{i}].target must be a string without "
                        "';' or '~~'"}
            unknown = sorted(set(op) - _LABEL_OP_KEYS)
            if unknown:
                # A key this does not encode would be dropped on the way to
                # Altium while the reply still said "modified". That is how
                # designator x/y moves reported success and never moved.
                return {"ok": False, "reason":
                        f"ops[{i}] has keys this tool does not set: "
                        f"{unknown}. Known keys: "
                        f"{sorted(_LABEL_OP_KEYS)}"}
            parts = [f"target={target}"]
            style_set = False
            if op.get("font_id") is not None:
                parts.append(f"font_id={int(op['font_id'])}")
                style_set = True
            if op.get("color") is not None:
                parts.append(f"color={int(op['color'])}")
                style_set = True
            if op.get("is_hidden") is not None:
                parts.append(
                    "is_hidden="
                    + ("true" if op["is_hidden"] else "false")
                )
                style_set = True
            if op.get("orientation") is not None:
                parts.append(f"orientation={int(op['orientation'])}")
                style_set = True
            if op.get("justification") is not None:
                parts.append(f"justification={int(op['justification'])}")
                style_set = True
            for axis in ("x", "y"):
                if op.get(axis) is not None:
                    parts.append(f"{axis}={_mils(op[axis])}")
                    style_set = True
            if op.get("text") is not None:
                text = str(op["text"])
                if not text or ";" in text or "~~" in text:
                    return {"ok": False, "reason":
                            f"ops[{i}].text must be non-empty and contain "
                            "neither ';' nor '~~'"}
                parts.append(f"text={text}")
                style_set = True
            if not style_set:
                return {"ok": False, "reason":
                        f"ops[{i}] must set at least one of font_id / "
                        "color / is_hidden / orientation / justification "
                        "/ x / y / text"}
            encoded_ops.append(";".join(parts))
        bridge = get_bridge()
        params: dict[str, Any] = {
            "ops": "~~".join(encoded_ops),
            "limit": str(limit),
        }
        if component_name:
            params["component_name"] = component_name
        if library_path:
            params["library_path"] = library_path
        if not only_mismatched:
            params["only_mismatched"] = "false"
        result = await bridge.send_command_async(
            "library.set_label_formats", params, timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_set_mech_layers(
        layers: list[dict[str, Any]],
        library_path: Optional[str] = None,
        tidy_pairs: bool = False,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Name, enable and set the kind of a library's mechanical layers.

        Takes the library by PATH (unlike the pcb_* layer tools, which act
        on whatever is focused) and refuses unless that library is the one
        focused. Every change is read back and failures are reported per
        layer. A Top/Bottom kind ("Courtyard Top") belongs to a layer PAIR,
        so give the partner kind to another layer in the same call. Use
        ``lib_run_across`` to apply one scheme to many libraries.

        Args:
            layers: [{layer (e.g. "Mechanical13"), name?, enabled?,
                kind?}].
            library_path: Library to edit (default: the focused one; only
                safe for a single library).
            tidy_pairs: Also remove layer pairs whose two layers are not a
                matching Top/Bottom kind pair (default off: it removes
                pairs).
            timeout: Seconds.

        Returns:
            ``library``, ``layers`` [{layer, changed, problem}],
            ``changed``, ``failed``, ``kinds_displaced``,
            ``pairs_removed``, ``pairs_tidied``, ``pairs_scanned_to``.
        """
        encoded = _encode_layer_ops(layers)
        if isinstance(encoded, dict):
            return encoded

        params: dict[str, Any] = {"layers": encoded}
        if library_path:
            params["library_path"] = library_path
        if tidy_pairs:
            params["tidy_pairs"] = "true"

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.set_mech_layers", params, timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_run_across(
        action: str,
        libraries: list[str],
        params: Optional[dict[str, Any]] = None,
        timeout: float = 600.0,
    ) -> dict[str, Any]:
        """Run one library command against several libraries in one call
        (the loop runs inside Altium; each library is still opened).

        Works for commands that accept a ``library_path`` (most reads and
        batch edits). Footprint editing commands (``create_footprint``,
        ``add_footprint_pad``, ``link_3d_model``...) act on the open
        library and cannot be swept.

        Failure is per library: one that will not open does not stop the
        rest, and each is reported separately.

        Args:
            action: Library command without its namespace, e.g.
                "get_components", "batch_rename", "audit_styles".
            libraries: Full paths. Passed to Altium separated by "|",
                which cannot occur in a Windows path.
            params: Parameters shared by every library. Any
                ``library_path`` here is overridden per library.
            timeout: Seconds for the whole sweep, not per library.

        Returns:
            Dict with ``results`` (each: library, success, data, error),
            ``succeeded``, ``failed`` and ``libraries``.
        """
        paths = [str(p).strip() for p in (libraries or []) if str(p).strip()]
        if not paths:
            return {"success": False,
                    "error": ("libraries is empty, so nothing would run. A "
                              "sweep over no libraries would report a clean "
                              "pass having done nothing")}
        if not str(action or "").strip():
            return {"success": False, "error": "action is required"}
        bad = [p for p in paths if "|" in p]
        if bad:
            return {"success": False,
                    "error": (f"a library path contains the '|' separator, "
                              f"so the list cannot be split safely: {bad}")}

        merged: dict[str, Any] = dict(params or {})
        merged.pop("library_path", None)

        # A `layers` LIST has to be encoded the same way
        # lib_set_mech_layers encodes it. Passed through raw it arrives
        # as a JSON array, the handler parses no operations from it, and
        # the sweep reports a success per library having changed
        # nothing. Anything already a string is left alone, so a caller
        # who encoded it themselves is not re-encoded.
        if isinstance(merged.get("layers"), (list, tuple)):
            encoded = _encode_layer_ops(merged["layers"])
            if isinstance(encoded, dict):
                return encoded
            merged["layers"] = encoded

        # Every value crossing the bridge is a JSON string field. A
        # nested object or list in any other parameter would arrive the
        # same way `layers` did, so it is refused rather than silently
        # flattened into something the handler cannot read.
        for key, value in merged.items():
            if isinstance(value, (list, tuple, dict)):
                return {"success": False,
                        "error": (f"params[{key!r}] is a "
                                  f"{type(value).__name__}, which the "
                                  f"handler receives as raw JSON and cannot "
                                  f"parse. Pass it in the encoded form that "
                                  f"action expects.")}

        merged["action"] = str(action).strip()
        merged["libraries"] = "|".join(paths)

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.run_across", merged, timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def lib_batch_set_params(
        assignments: list[dict[str, str]],
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Batch set parameters on library components.

        Each assignment updates or creates one parameter. Three names set
        properties instead: ``"Description"``, ``"Designator"`` (the
        default, e.g. ``"U?"``) and ``"Comment"`` (e.g. ``"=Partnumber"``).
        A created parameter is hidden; ``lib_set_label_formats`` shows,
        hides or moves it.

        Args:
            assignments: List of dicts with keys:
                - component_name: Name of the component in the library
                - param_name: Parameter name (e.g., "Partnumber", "Manufacturer"),
                  or the special "Description" / "Designator" / "Comment" keys
                - param_value: Value to set
            library_path: Path to library (uses active library if not specified)

        Returns:
            Dictionary with counts of updated, created, and failed assignments
        """
        if not assignments:
            return {"ok": False, "reason":
                    "assignments must be a non-empty list of "
                    "component_name/param_name/param_value dicts"}
        # Validate keys and values BEFORE touching the workspace, so a
        # bad call leaves no half-written batch file behind.
        required_keys = {"component_name", "param_name", "param_value"}
        encoding = _batch_encoding()
        for i, a in enumerate(assignments):
            missing = required_keys - set(a.keys())
            if missing:
                return {"ok": False, "reason":
                        f"assignment {i} is missing required keys: "
                        f"{', '.join(sorted(missing))}"}
            for key in required_keys:
                if "|" in str(a[key]):
                    return {"ok": False, "reason":
                            f"assignment {i}: '{key}' value contains the "
                            "pipe character '|' which would corrupt the "
                            "batch file"}
                try:
                    str(a[key]).encode(encoding)
                except UnicodeEncodeError:
                    bad = _first_unencodable(str(a[key]), encoding)
                    return {"ok": False, "reason":
                            f"assignment {i}: '{key}' contains "
                            f"{bad!r}, which the Altium-side batch "
                            f"reader's codepage ({encoding}) cannot "
                            "represent; use a plain-text equivalent"}

        config = get_config()
        config.ensure_workspace()
        batch_path = config.workspace_dir / "batch_params.txt"

        # Windows would translate the newline into CR LF here. The
        # Pascal reader splits on the newline and leaves the carriage
        # return attached to the LAST field on the line, so a rename
        # wrote a LibReference ending in CR and a parameter got a CR
        # in its value. The Pascal side trims as well; both, because
        # either alone leaves the other half of the contract unstated.
        with open(batch_path, "w", encoding=encoding, newline="") as f:
            for a in assignments:
                f.write(f"{a['component_name']}|{a['param_name']}|{a['param_value']}\n")

        bridge = get_bridge()
        params = {"batch_file": str(batch_path)}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.batch_set_params", params, timeout=120.0
        )
        return result

    @mcp.tool()
    async def lib_batch_rename(
        assignments: list[dict[str, str]],
        library_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Batch rename components in a schematic library.

        What ``lib_rename_component(items=[...])`` runs by name, kept under
        this name for callers that use it.

        Each assignment renames one component from old_name to new_name.
        A new name another component keeps, case ignored, is in
        ``failures``; one that component gives up in the same call is free.
        To swap two names, go through a third.

        Args:
            assignments: List of dicts with keys:
                - old_name: Current name of the component in the library
                - new_name: New name for the component
            library_path: Path to library (uses active library if not specified)

        Returns:
            Dictionary with counts of renamed and failed assignments
        """
        if not assignments:
            return {"ok": False, "reason":
                    "assignments must be a non-empty list of "
                    "old_name/new_name dicts"}
        # Validate keys and values BEFORE touching the workspace, so a
        # bad call leaves no half-written batch file behind.
        required_keys = {"old_name", "new_name"}
        encoding = _batch_encoding()
        for i, a in enumerate(assignments):
            missing = required_keys - set(a.keys())
            if missing:
                return {"ok": False, "reason":
                        f"assignment {i} is missing required keys: "
                        f"{', '.join(sorted(missing))}"}
            for key in required_keys:
                if "|" in str(a[key]):
                    return {"ok": False, "reason":
                            f"assignment {i}: '{key}' value contains the "
                            "pipe character '|' which would corrupt the "
                            "batch file"}
                try:
                    str(a[key]).encode(encoding)
                except UnicodeEncodeError:
                    bad = _first_unencodable(str(a[key]), encoding)
                    return {"ok": False, "reason":
                            f"assignment {i}: '{key}' contains "
                            f"{bad!r}, which the Altium-side batch "
                            f"reader's codepage ({encoding}) cannot "
                            "represent; use a plain-text equivalent"}

        config = get_config()
        config.ensure_workspace()
        batch_path = config.workspace_dir / "batch_rename.txt"

        # Windows would translate the newline into CR LF here. The
        # Pascal reader splits on the newline and leaves the carriage
        # return attached to the LAST field on the line, so a rename
        # wrote a LibReference ending in CR and a parameter got a CR
        # in its value. The Pascal side trims as well; both, because
        # either alone leaves the other half of the contract unstated.
        with open(batch_path, "w", encoding=encoding, newline="") as f:
            for a in assignments:
                f.write(f"{a['old_name']}|{a['new_name']}\n")

        bridge = get_bridge()
        params = {"batch_file": str(batch_path)}
        if library_path:
            params["library_path"] = library_path
        result = await bridge.send_command_async(
            "library.batch_rename", params, timeout=120.0
        )
        return result

    @mcp.tool()
    async def lib_diff_libraries(
        library_a: str,
        library_b: str,
    ) -> dict[str, Any]:
        """Compare two schematic libraries and report differences.

        Returns which components are only in library A, only in B, or shared.

        Args:
            library_a: Full path to the first SchLib file
            library_b: Full path to the second SchLib file

        Returns:
            Dictionary with only_in_a, only_in_b, common arrays,
            and count_a, count_b, only_a, only_b, shared counts
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.diff_libraries",
            {"library_a": library_a, "library_b": library_b},
            timeout=60.0,
        )
        return result

    @mcp.tool()
    async def lib_add_symbol_arc(
        x_center: int,
        y_center: int,
        radius: int,
        start_angle: float = 0,
        end_angle: float = 360,
        width: int = 1,
        grid: int = 25,
        color: Optional[int] = None,
        owner_part_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Add an arc to the current library symbol.

        Args:
            x_center: Center X coordinate in mils
            y_center: Center Y coordinate in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees (0 = right, 90 = up)
            end_angle: End angle in degrees
            width: Line width (0=zero, 1=small, 2=medium, 3=large)
            grid: snap grid (mils); arcs are glyph detail and don't need
                the 100-mil pin grid (rule 15), so the default is a finer
                25 mils (e.g. inductor coils). Pass 100 mils for coarse,
                0 for none.
            color: line colour (Altium colour integer); omit for the
                default.
            owner_part_id: the part of a multi-part symbol it belongs to;
                omit for the current part.

        Returns:
            Dictionary confirming arc addition, with ``color`` and
            ``line_width`` read back
        """
        params: dict[str, Any] = {
            "x_center": _snap_grid(x_center, grid),
            "y_center": _snap_grid(y_center, grid),
            "radius": _snap_grid(radius, grid),
            "start_angle": start_angle,
            "end_angle": end_angle,
            "width": width,
        }
        if color is not None:
            params["color"] = int(color)
        if owner_part_id is not None:
            params["owner_part_id"] = str(int(owner_part_id))
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_symbol_arc", params)
        return result

    @mcp.tool()
    async def lib_add_symbol_polygon(
        vertices: str,
        grid: int = 25,
        fill_color: Optional[int] = None,
        owner_part_id: Optional[int] = None,
        color: Optional[int] = None,
        line_width: Optional[int] = None,
        is_solid: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Add a polygon (filled shape) to the current library symbol.

        Args:
            vertices: Comma-separated x,y coordinate pairs.
                Example: "0,0,100,0,100,100,0,100" creates a square with
                vertices at (0,0), (100,0), (100,100), (0,100).
                Minimum 3 vertices (6 values) required. "0,0;100,0;..."
                (Vertices as obj_query returns them) is taken too.
            grid: snap grid (mils) for the vertices. A filled polygon is
                glyph detail (e.g. a diode triangle) and doesn't need the
                100-mil pin grid (rule 15), so the default is a finer 25
                mils; pass 100 mils for coarse or 0 to disable snapping.
            fill_color: omit for a solid glyph in the line colour (a diode
                triangle); a colour such as 8454143, Altium's block yellow,
                makes it a filled BODY (an amplifier triangle); -1 draws
                an outline only.
            owner_part_id: the part of a multi-part symbol to draw on;
                omit for the current part.
            color: border colour (Altium colour integer).
            line_width: border width, 0 (smallest) to 3 (large).
            is_solid: fill (True) or outline only (False), over what
                ``fill_color`` implies.

        Returns:
            Dictionary confirming polygon addition with vertex count, and
            the style it now holds read back: ``color``, ``area_color``,
            ``line_width``, ``is_solid``
        """
        if line_width is not None and line_width not in (0, 1, 2, 3):
            return {"success": False, "error": "line_width is 0 to 3"}
        # Snap each (x, y) vertex pair to the chosen glyph grid (default 25;
        # finer than the 100-mil pin grid per rule 15) so triangles/chevrons
        # keep their shape instead of collapsing.
        try:
            # obj_query returns Vertices as "x,y;x,y", and obj_modify takes
            # that; here it was refused as fewer than 3 vertices.
            vertices = ",".join(v.strip() for v in vertices.split(";") if v.strip())
            coords = [float(v.strip()) for v in vertices.split(",") if v.strip()]
            if len(coords) >= 6 and len(coords) % 2 == 0:
                vertices = ",".join(
                    str(_snap_grid(round(c), grid)) if grid > 1 else format_length(c)
                    for c in coords)
        except (ValueError, AttributeError):
            # Pass through; bridge will reject malformed vertices itself.
            pass
        params: dict[str, Any] = {"vertices": vertices}
        if fill_color is not None:
            params["fill_color"] = int(fill_color)
        if owner_part_id is not None:
            params["owner_part_id"] = int(owner_part_id)
        if color is not None:
            params["color"] = int(color)
        if line_width is not None:
            params["line_width"] = int(line_width)
        if is_solid is not None:
            params["is_solid"] = "true" if is_solid else "false"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.add_symbol_polygon", params,
        )
        return result

    @mcp.tool()
    async def lib_set_component_description(
        component_name: str,
        description: str,
    ) -> dict[str, Any]:
        """Set the description field on a library component.

        Args:
            component_name: Name of the component in the active library
            description: New description text

        Returns:
            Dictionary confirming the description was set
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.set_component_description",
            {"component_name": component_name, "description": description},
        )
        return result

    async def _pin_lists_by_library(items, shared):
        """A list of named symbols, read one library at a time: each
        library is brought forward once and all of its symbols are read in
        one request. None leaves anything else to the item-by-item run."""
        allowed = {"component_name", "library_path", "output_path",
                   "inline_limit"}
        merged = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                return None
            m = {**shared, **item}
            if set(m) - allowed or not str(m.get("component_name") or "").strip() \
                    or not isinstance(m.get("inline_limit", 150), int):
                return None
            merged.append(m)
        if len(merged) < 2:
            return None
        groups: dict[str, list[int]] = {}
        for i, m in enumerate(merged):
            groups.setdefault(str(m.get("library_path") or "").strip(), []).append(i)
        # The library in front first, before any other is brought forward.
        order = sorted(groups, key=lambda lib: lib != "")
        bridge = get_bridge()
        out: list[Any] = [None] * len(merged)
        for lib in order:
            idx = groups[lib]
            if lib:
                problem = await _open_document(bridge, lib)
                if problem:
                    for i in idx:
                        out[i] = {"success": False, "error": problem}
                    continue
            replies = await read_pin_lists(
                bridge, [str(merged[i]["component_name"]).strip() for i in idx])
            for i in idx:
                m = merged[i]
                out[i] = _pin_list_reply(
                    dict(replies[str(m["component_name"]).strip()]),
                    str(m.get("output_path") or ""), m.get("inline_limit", 150))
        failed = sum(1 for r in out
                     if isinstance(r, dict) and r.get("success") is False)
        return {"bulk": True, "count": len(merged),
                "succeeded": len(merged) - failed, "failed": failed,
                "libraries": len(groups), "items": out}

    @mcp.tool()
    @bulk_items_by(_pin_lists_by_library)
    async def lib_get_pin_list(
        component_name: str = "",
        output_path: str = "",
        inline_limit: int = 150,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Get all pins of a library component.

        Name the component: without ``component_name`` this reads the
        current symbol, the one ``lib_add_pins`` writes into (see there),
        which need not be the one on screen. Pin names and types in a
        symbol can be wrong; check them against the datasheet before
        relying on them. With ``items`` the symbols of one library are
        read 25 to a request.

        Args:
            component_name: library reference of the symbol to read.
                Empty reads the current symbol.
            output_path: write the full pin array here as JSON and
                return a summary instead.
            inline_limit: above this many pins the array goes to a file
                (``pins_path``); 0 always returns inline.
            library_path: the .SchLib to read; it is brought to the front
                (opened if need be) first, so a sheet in front does not
                stop the read. Empty reads the library in front.

        Returns:
            "count", "component", and "pins", each with designator,
            name, electrical_type, x, y, orientation, hidden,
            ``owner_part_id`` and ``display_mode`` (0 normal, 1+ an
            alternate mode, not a duplicate). Spilled: "pins_path" and
            "summary" instead of "pins". Plus `_datasheet_guidance`.
        """
        bridge = get_bridge()
        if library_path:
            problem = await _open_document(bridge, library_path)
            if problem:
                return {"success": False, "error": problem}
        params: dict[str, Any] = {}
        if str(component_name).strip():
            params["component_name"] = component_name
        result = await bridge.send_command_async(
            "library.get_pin_list", params
        )
        return _pin_list_reply(result, output_path, inline_limit)

    @mcp.tool()
    async def lib_set_pin_owner_part(
        pin_designators: str,
        owner_part_id: int,
        component_name: str = "",
    ) -> dict[str, Any]:
        """Reassign pins of a multi-part symbol to a sub-part, or to Part Zero.

        ``owner_part_id=0`` is Part Zero: the pin belongs to the package,
        not one sub-part, which is where supply pins go. A supply pin
        owned by a sub-part is drawn at every instance and can short two
        rails where instances sit close.

        Changes the library only. Placed instances pick it up on the
        next Update From Libraries, which produces an ECO.

        Args:
            pin_designators: comma-separated pin numbers, e.g. "3,12".
            owner_part_id: 0 for Part Zero, or 1..part_count.
            component_name: library reference of the symbol to edit.
                Empty edits the current symbol (see ``lib_add_pins``).

        Returns:
            Dictionary with "component", "owner_part_id", the
            "pins_changed" list and its "count".
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "pin_designators": pin_designators,
            "owner_part_id": int(owner_part_id),
        }
        if str(component_name).strip():
            params["component_name"] = str(component_name).strip()
        return await bridge.send_command_async(
            "library.set_pin_owner_part", params
        )

    @mcp.tool()
    async def lib_export_kicad_symbol(
        component_name: str = "",
        output_path: str = "",
        reference: str = "U",
    ) -> dict[str, Any]:
        """Export a SchLib symbol to a KiCad .kicad_sym file.

        A KiCad 6+ symbol: a body rectangle round the pins and every pin
        with number, name, type and position, in mm. Naming a component
        leaves it current in the library (``current_component``), so a
        later call without a name, such as ``lib_add_pins``, acts on it.

        Args:
            component_name: LibRef to export. If empty, exports whatever
                component is currently selected in the SchLib.
            output_path: Destination .kicad_sym file. Defaults to
                workspace/<name>.kicad_sym.
            reference: Reference designator prefix for the symbol (default
                "U").

        Returns:
            {"output_path", "symbol", "pin_count"} or an error.
        """
        from pathlib import Path

        bridge = get_bridge()
        if component_name:
            await bridge.send_command_async(
                "library.set_current_component", {"name": component_name}
            )
        pin_data = await bridge.send_command_async("library.get_pin_list", {})
        if not isinstance(pin_data, dict):
            return {"success": False, "error": "could not read pin list"}
        name = component_name or str(pin_data.get("component") or "").strip()
        if not name:
            return {"success": False, "error": "no component selected and none named"}
        pins = pin_data.get("pins", []) or []

        from eda_agent.units import MM_PER_MIL as MM  # mils -> mm

        def esc(s: str) -> str:
            return str(s).replace("\\", "\\\\").replace('"', '\\"')

        # Altium electrical type -> KiCad pin electrical type.
        etype_map = {
            "input": "input", "output": "output", "io": "bidirectional",
            "bidirectional": "bidirectional", "opencollector": "open_collector",
            "open_collector": "open_collector", "openemitter": "open_emitter",
            "open_emitter": "open_emitter", "power": "power_in",
            "power_in": "power_in", "power_out": "power_out",
            "hiz": "tri_state", "tristate": "tri_state", "tri_state": "tri_state",
            "passive": "passive",
        }
        # Altium orientation 0/1/2/3 (right/up/left/down) -> KiCad pin angle.
        angle_map = {0: 0, 1: 90, 2: 180, 3: 270}
        # Unit direction of each orientation, to find each pin's body root.
        dir_map = {0: (1, 0), 1: (0, 1), 2: (-1, 0), 3: (0, -1)}
        PIN_LEN_MILS = 100

        roots_x: list[float] = []
        roots_y: list[float] = []
        pin_lines: list[str] = []
        for p in pins:
            try:
                px = float(p.get("x", 0))
                py = float(p.get("y", 0))
            except (TypeError, ValueError):
                continue
            orient = int(p.get("orientation", 0)) % 4
            dx, dy = dir_map[orient]
            roots_x.append((px - dx * PIN_LEN_MILS) * MM)
            roots_y.append((py - dy * PIN_LEN_MILS) * MM)
            ktype = etype_map.get(
                str(p.get("electrical_type", "")).strip().lower().replace(" ", ""),
                "unspecified",
            )
            number = esc(p.get("designator", ""))
            pname = esc(p.get("name", "") or "~")
            pin_lines.append(
                f'        (pin {ktype} line (at {px * MM:.4f} {py * MM:.4f} '
                f'{angle_map[orient]}) (length {PIN_LEN_MILS * MM:.4f})\n'
                f'          (name "{pname}" (effects (font (size 1.27 1.27))))\n'
                f'          (number "{number}" (effects (font (size 1.27 1.27)))))'
            )

        if roots_x and roots_y:
            minx, maxx = min(roots_x), max(roots_x)
            miny, maxy = min(roots_y), max(roots_y)
            if maxx - minx < 2.54:
                maxx = minx + 2.54
            if maxy - miny < 2.54:
                maxy = miny + 2.54
        else:
            minx, miny, maxx, maxy = -2.54, -2.54, 2.54, 2.54

        nm = esc(name)
        body = (
            f'(kicad_symbol_lib\n'
            f'  (version 20211014)\n'
            f'  (generator eda_agent)\n'
            f'  (symbol "{nm}"\n'
            f'    (in_bom yes)\n'
            f'    (on_board yes)\n'
            f'    (property "Reference" "{esc(reference)}" (at 0 {maxy + 2.54:.4f} 0)\n'
            f'      (effects (font (size 1.27 1.27))))\n'
            f'    (property "Value" "{nm}" (at 0 {miny - 2.54:.4f} 0)\n'
            f'      (effects (font (size 1.27 1.27))))\n'
            f'    (property "Footprint" "" (at 0 0 0)\n'
            f'      (effects (font (size 1.27 1.27)) hide))\n'
            f'    (property "Datasheet" "" (at 0 0 0)\n'
            f'      (effects (font (size 1.27 1.27)) hide))\n'
            f'    (symbol "{nm}_0_1"\n'
            f'      (rectangle (start {minx:.4f} {maxy:.4f}) (end {maxx:.4f} {miny:.4f})\n'
            f'        (stroke (width 0.254) (type default))\n'
            f'        (fill (type background)))\n'
            f'    )\n'
            f'    (symbol "{nm}_1_1"\n'
            + "\n".join(pin_lines) + ("\n" if pin_lines else "")
            + f'    )\n'
            f'  )\n'
            f')\n'
        )

        if output_path:
            out = Path(output_path)
        else:
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            out = get_config().workspace_dir / f"{safe}.kicad_sym"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")

        result = {
            "success": True,
            "output_path": str(out),
            "symbol": name,
            "pin_count": len(pin_lines),
        }
        # Naming a component SELECTS it, and the selection outlives this
        # call. Library tools that take no component name act on whatever
        # is current, so a later lib_add_pins would land here rather than
        # on whatever the caller was editing. Reported instead of
        # restored: the caller asked about this component, so leaving it
        # selected is reasonable, but leaving it silent is not.
        if component_name:
            result["current_component"] = name
            result["note"] = (
                f"the library is now on '{name}'; tools that take no "
                "component name will act on it")
        return result

    @mcp.tool()
    async def lib_export_kicad_footprint(
        footprint_name: str = "",
        output_path: str = "",
    ) -> dict[str, Any]:
        """Export a PcbLib footprint to a KiCad ``.kicad_mod`` file.

        A KiCad 6+ footprint of the pads (number, position, size, shape,
        drill, layer set), in mm with the y axis flipped.

        Args:
            footprint_name: Footprint to export. If empty, exports the
                library's current footprint.
            output_path: Destination .kicad_mod file. Defaults to
                workspace/<name>.kicad_mod.

        Returns:
            {"output_path", "footprint", "pad_count"} or an error.
        """
        from pathlib import Path

        from ..export.kicad_footprint import format_kicad_footprint

        bridge = get_bridge()
        args: dict[str, Any] = {}
        if footprint_name:
            args["footprint_name"] = footprint_name
        data = await bridge.send_command_async(
            "library.get_footprint_pads", args
        )
        if not isinstance(data, dict) or "pads" not in data:
            return {"success": False,
                    "error": "could not read footprint pads (open the PcbLib)"}
        name = footprint_name or str(data.get("name") or "").strip()
        if not name:
            return {"success": False,
                    "error": "no footprint selected and none named"}
        pads = data.get("pads", []) or []
        # Pascal returns x/y/size_x/size_y/hole in mils; map to the writer's
        # mil-suffixed keys.
        norm = [
            {
                "name": p.get("name", ""),
                "x_mils": p.get("x", 0),
                "y_mils": p.get("y", 0),
                "size_x_mils": p.get("size_x", 0),
                "size_y_mils": p.get("size_y", 0),
                "shape": p.get("shape", "round"),
                "layer": p.get("layer", "top"),
                "hole_mils": p.get("hole", 0),
                "rotation": p.get("rotation", 0),
            }
            for p in pads
        ]
        body = format_kicad_footprint(name, norm)

        if output_path:
            out = Path(output_path)
        else:
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
            out = get_config().workspace_dir / f"{safe}.kicad_mod"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")

        result = {
            "success": True,
            "output_path": str(out),
            "footprint": name,
            "pad_count": len(norm),
        }
        custom = [p["name"] for p in norm
                  if str(p["shape"]).strip().lower() == "custom"]
        if custom:
            result["custom_pads"] = custom
            result["warning"] = (
                "Custom-shaped pads were written as rectangles of their "
                "bounding box, not their outline: " + ", ".join(custom))
        return result

    @mcp.tool()
    async def lib_copy_component(
        source_name: str,
        new_name: Optional[str] = None,
        source_library: Optional[str] = None,
        dest_library: Optional[str] = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Copy a component WITHIN or BETWEEN schematic libraries.

        Copies pins, graphics and parameters. The destination ends
        focused with the copy selected; save with ``app_save_all``.

        Args:
            source_name: lib_ref of the component to copy.
            new_name: lib_ref for the clone. Defaults to ``source_name``
                (natural choice for cross-library copies that should
                keep their identity).
            source_library: .SchLib path to read from. Defaults to the
                currently focused document.
            dest_library: .SchLib path to write to. Omit (or pass the
                same path as ``source_library``) for a same-library
                duplicate.
            overwrite: When True, a component already named ``new_name``
                in the destination is removed first. Default False
                returns ``NAME_EXISTS`` and changes nothing.

        Returns:
            Dictionary with ``success``, ``source``, ``new_name``,
            ``source_library``, ``dest_library``, ``same_library`` and
            ``overwrote`` flags. ``source_holder`` true: the source held
            one symbol, so a temporary one was shown and removed; the
            source library is left modified, not saved.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"source_name": source_name}
        if new_name:
            params["new_name"] = new_name
        if source_library:
            params["source_library"] = source_library
        if dest_library:
            params["dest_library"] = dest_library
        if overwrite:
            params["overwrite"] = "true"
        result = await bridge.send_command_async(
            "library.copy_component", params,
        )
        return result

    @mcp.tool()
    async def lib_copy_footprint(
        source_name: str,
        new_name: str = "",
        source_library: str = "",
        dest_library: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Copy one footprint (all pads/primitives) into a PcbLib, optionally renaming.

        A same-library copy needs a different new_name; an existing
        new_name in dest is refused unless overwrite. A library that is
        not open is opened as a document, so the copy can be saved; the
        copy is read back before success.

        Args:
            source_name: the footprint to copy.
            new_name: name for the copy (default source_name).
            source_library: source .PcbLib path (default the focused lib).
            dest_library: destination .PcbLib path (default source).
            overwrite: replace a same-named footprint already in dest.

        Returns:
            {"success": true, "source": "...", "new_name": "...",
             "same_library": bool}.
        """
        params: dict[str, Any] = {"source_name": source_name}
        if new_name:
            params["new_name"] = new_name
        if source_library:
            params["source_library"] = source_library
        if dest_library:
            params["dest_library"] = dest_library
        if overwrite:
            params["overwrite"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("library.copy_footprint", params)

    @mcp.tool()
    async def lib_move_components(
        source_schlib: str,
        dest_schlib: str,
        names: Optional[list[str]] = None,
        name_regex: str = "",
        delete_from_source: bool = True,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move matching components (symbol + params + models) between SchLibs.

        Bulk lib_copy_component: copies each match whole, then removes it
        from the source unless ``delete_from_source`` is False. One already
        in the destination is skipped unless ``overwrite``. A failed copy
        is never deleted from the source.

        Args:
            source_schlib: source .SchLib path.
            dest_schlib: destination .SchLib path.
            names: explicit list of component LibReferences to move.
            name_regex: regex matched against source component names when names
                is not given.
            delete_from_source: remove moved components from source (default True).
            overwrite: replace a same-named component already in dest.
            dry_run: report the selection without moving anything. Use it
                with name_regex, which is a ``search``, not a full match
                (``R`` selects every name containing an R).

        Returns:
            {"success": true, "moved": N, "skipped": N, "failed": N}, or
            in dry-run {"dry_run", "resolved", "count", ...}.
        """
        resolved: list[str] = list(names or [])
        if not resolved and name_regex:
            import re

            listing = await get_bridge().send_command_async(
                "library.get_components", {"library_path": source_schlib}
            )
            comps = (listing or {}).get("components") or []
            pat = re.compile(name_regex)
            for c in comps:
                nm = c.get("name") or c.get("lib_ref") or ""
                if nm and pat.search(nm):
                    resolved.append(nm)
        if not resolved:
            return {
                "error": "no components to move: provide names[] or a "
                "name_regex that matches at least one source component"
            }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "source_schlib": source_schlib,
                "dest_schlib": dest_schlib,
                "resolved": resolved,
                "count": len(resolved),
                "delete_from_source": delete_from_source,
                "overwrite": overwrite,
                "note": "nothing was moved; re-run with dry_run=False",
            }
        # Names ride a '~~'-separated field, and the default is to
        # DELETE the moved parts from the source: a name carrying the
        # separator splits into fragments that can match real parts.
        # Refuse rather than strip.
        bad = [n for n in resolved if "~~" in n]
        if bad:
            return {"ok": False, "reason":
                    f"component names {bad} contain '~~', which is the "
                    "wire-format separator; fragments could match other "
                    "parts, so the call is refused"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.move_components",
            {
                "source_library": source_schlib,
                "dest_library": dest_schlib,
                "names": "~~".join(resolved),
                "delete_from_source": "true" if delete_from_source else "false",
                "overwrite": "true" if overwrite else "false",
            },
        )

    @mcp.tool()
    async def lib_rotate_footprint(
        library_path: str,
        footprint: str,
        angle: int,
        dry_run: bool = False,
        save: bool = True,
        show: bool = False,
    ) -> dict[str, Any]:
        """Turn a footprint in a .PcbLib about its own origin by 90, 180 or
        270 degrees, counter-clockwise (-90 is 270), every primitive with it:
        pads (position and pad rotation), tracks, arcs, fills, regions, vias,
        texts (.Designator / .Comment included) and 3D bodies, whose model
        turns with the body as it does under Altium's own Rotate Selection
        (the model's own rotation fields are never written). The library is
        opened by path; it need not be focused, and the user's selection is
        not touched.

        Every pad is read back: its centre must land where the turn puts it
        and its rotation must move by the angle. Any that did not are
        listed in ``pad_mismatches`` and counted in ``mismatches``; the
        library is then NOT saved, so it can be inspected (or the footprint
        turned back by the opposite angle). Polygons and dimensions in a
        footprint are counted in ``not_turned``. Look at one turned
        footprint in 3D before a batch (``show``), since the model's
        orientation cannot be read back.

        Args:
            library_path: the .PcbLib.
            footprint: footprint name (case-insensitive).
            angle: 90, 180, 270 or -90.
            dry_run: count what would be turned, change nothing.
            save: save the library afterwards when nothing mismatched.
            show: make the footprint the library's current one afterwards,
                to look at it (its 3D model shows only there). Changes what
                the library editor has on screen.

        Returns:
            ``kinds`` (count per primitive kind), ``turned``,
            ``not_turned``, ``mismatches``, ``pad_mismatches``,
            ``bodies_with_models`` and ``saved``.
        """
        if angle not in (90, 180, 270, -90):
            return {"success": False,
                    "error": "angle must be 90, 180, 270 or -90 (counter-clockwise)"}
        bridge = get_bridge()
        if not dry_run:
            # A library Altium has not opened as a document is loaded off
            # screen by the turn, where nothing can save it: the edit would
            # be lost. Open it first, the way the template tools open a sheet.
            opened = await _open_document(bridge, library_path)
            if opened:
                return {"success": False, "saved": False, "error": opened}
        result = await bridge.send_command_async(
            "library.rotate_footprint",
            {"library_path": library_path, "footprint": footprint,
             "angle": str(angle), "dry_run": "true" if dry_run else "false",
             "show": "true" if show else "false"},
            timeout=60.0,
        )
        if not isinstance(result, dict) or dry_run:
            return result
        out = dict(result)
        out["saved"] = False
        if not save:
            out["next_step"] = "Not saved (save=False). app_save_document on the library writes it."
        elif out.get("mismatches"):
            out["next_step"] = ("Not saved: something did not turn as expected. Inspect it, "
                                "or turn the footprint back with the opposite angle.")
        else:
            out["saved"], reason = await _save_library(bridge, library_path)
            if not out["saved"]:
                out["save_problem"] = reason
        return out

    @mcp.tool()
    async def lib_move_footprints(
        source_pcblib: str,
        dest_pcblib: str,
        names: Optional[list[str]] = None,
        name_regex: str = "",
        delete_from_source: bool = True,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move matching footprints between PcbLibs (the PcbLib analog of move).

        Copies each footprint whole, then removes it from the source
        unless delete_from_source is False; with lib_move_components it
        splits a library. Give names or name_regex. A footprint already in
        dest is skipped unless overwrite=True.

        Args:
            source_pcblib: source .PcbLib path.
            dest_pcblib: destination .PcbLib path.
            names: explicit list of footprint names to move.
            name_regex: regex matched against source footprint names when names
                is not given.
            delete_from_source: remove moved footprints from source (default True).
            overwrite: replace a same-named footprint already in dest.
            dry_run: report the selection and move nothing. Use it with
                name_regex: the pattern matches anywhere in a name, so a
                short one selects far more, and the default deletes them
                from the source.

        Returns:
            {"success": true, "moved": N, "skipped": N, "failed": N}, or
            in dry-run {"dry_run", "resolved", "count", ...} with nothing
            sent to the bridge.
        """
        resolved: list[str] = list(names or [])
        if not resolved and name_regex:
            import re

            listing = await get_bridge().send_command_async(
                "library.get_footprints", {"library_path": source_pcblib}
            )
            fps = (listing or {}).get("footprints") or []
            pat = re.compile(name_regex)
            for f in fps:
                nm = f.get("name") or ""
                if nm and pat.search(nm):
                    resolved.append(nm)
        if not resolved:
            return {
                "error": "no footprints to move: provide names[] or a "
                "name_regex that matches at least one source footprint"
            }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "source_pcblib": source_pcblib,
                "dest_pcblib": dest_pcblib,
                "resolved": resolved,
                "count": len(resolved),
                "delete_from_source": delete_from_source,
                "overwrite": overwrite,
                "note": "nothing was moved; re-run with dry_run=False",
            }
        # Same wire format and same default-delete as
        # lib_move_components; same refusal.
        bad = [n for n in resolved if "~~" in n]
        if bad:
            return {"ok": False, "reason":
                    f"footprint names {bad} contain '~~', which is the "
                    "wire-format separator; fragments could match other "
                    "footprints, so the call is refused"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.move_footprints",
            {
                "source_library": source_pcblib,
                "dest_library": dest_pcblib,
                "names": "~~".join(resolved),
                "delete_from_source": "true" if delete_from_source else "false",
                "overwrite": "true" if overwrite else "false",
            },
        )

    @mcp.tool()
    async def lib_split_pin_functions() -> dict[str, Any]:
        """Split slash-delimited pin names into pin function lists.

        For the current library symbol (see ``lib_add_pins``), parses each
        pin whose name is `PRIMARY/ALT1/ALT2/...` into the pin's function
        list (the alternate-function popup). The pin's name is left as it
        was: shorten it yourself if only `PRIMARY` should show. Pins
        without a `/` are unchanged.

        Returns:
            {"pins_processed": N}, every pin looked at, with or without
            a `/`.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("library.split_pin_functions", {})

    @mcp.tool()
    async def lib_get_installed_libraries(
        with_counts: bool = True,
    ) -> dict[str, Any]:
        """List the libraries installed in the Altium environment.

        Reads the environment's own list (IntLib, SchLib, PcbLib,
        database and query libraries), open or not; `lib_search` sees
        only open SchLibs. Installed means switched on; the available
        total comes beside it, so a library present but switched off
        shows as a gap between the two numbers.

        Args:
            with_counts: True (default) also reports how many components
                each library holds. That opens every library to count
                them, so pass False for a fast listing; the count then
                comes back as -1, meaning not asked rather than empty.

        Returns:
            {"libraries": [{"library_path", "file_name", "library_type",
            "library_type_ordinal", "component_count"}], "installed_count",
            "available_count", "counts_included"}. ``library_type`` is one
            of integrated / source / datafile / database / none / query /
            design_items, or unknown; it reads "unknown" with an ordinal of
            -1 when a library is installed but missing from the available
            list, which is a real state and not an error.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if not with_counts:
            params["with_counts"] = "false"
        result = await bridge.send_command_async(
            "library.get_installed_libraries", params
        )
        # Altium's component count is not a database library's row count:
        # MEASURED on AD26, a DbLib of five rows read 0 while its connection
        # was unreadable and 1 once it worked. Reported as unknown, with
        # where the real answer is, rather than as a number.
        if isinstance(result, dict) and with_counts:
            for lib in result.get("libraries") or []:
                if isinstance(lib, dict) and lib.get("library_type") in ("database", "query"):
                    lib["component_count"] = None
                    lib["count_note"] = ("Altium's count does not reflect a database "
                                         "library's rows; lib_dblib_info and "
                                         "lib_dblib_search read the database.")
        return result

    @mcp.tool()
    async def lib_install_library(library_path: str) -> dict[str, Any]:
        """Register a library with the environment's Available Libraries.

        An .IntLib / .SchLib / .PcbLib, so its parts resolve by name. A
        .PvLib goes into the PCB editor's pad/via libraries instead.

        Args:
            library_path: absolute path to the library file.

        Returns:
            {"installed": bool, "library_path": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.install_library", {"library_path": library_path}
        )

    @mcp.tool()
    async def lib_get_vault_name() -> dict[str, Any]:
        """The Workspace name the managed tools would use, read off the design.

        Altium writes the Workspace name onto every managed part it
        places. This reads it from the active sheet, then from the other
        sheets that are already open; it never opens one. A part addressed
        by kind 4 (VaultName) is preferred; ``other_kind`` says when only
        another kind was found.

        Returns:
            ``found``, ``vault``, ``other_kind`` and ``seen``, every
            ``kind:name`` met, separated by ``|``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("library.get_vault_name", {})

    @mcp.tool()
    async def lib_find_vault_components(name: str) -> dict[str, Any]:
        """Find the Design Item ID of a managed part by its exact name.

        Looks through the managed (Workspace) parts already placed on the
        sheets Altium has open, and matches ``name`` exactly, case
        ignored, against each part's comment, library reference and
        Design Item ID. Every match comes back, one per Design Item ID,
        with the lifecycle state the library manager reports, so two
        parts sharing a name are both shown rather than the first one
        being picked.

        It does not search the whole Workspace: a part not yet used in
        the design has to be looked up in Altium's Components panel.

        Args:
            name: The comment, library reference or Design Item ID.

        Returns:
            ``name``, ``count``, ``sheets_searched`` and ``matches``, each
            with design_item_id, comment, lib_reference, vault,
            lib_identifier_kind, revision_guid, lifecycle_state and sheet.
        """
        if not str(name or "").strip():
            return {"success": False, "error": "name is required"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.find_vault_components", {"name": str(name).strip()})

    @mcp.tool()
    async def lib_get_vault_component(
        design_item_id: str,
        vault: str = "",
        lib_identifier_kind: Optional[int] = None,
    ) -> dict[str, Any]:
        """Check one managed (Workspace) component can be placed, without placing it.

        Loads the item the way ``sch_place_vault_components`` would, reads
        its identity, and throws it away again; nothing reaches a sheet.
        The kind asked for is tried first, then the others. The library
        manager's lookups (library path, lifecycle state, revisions,
        placement parameters) are reported alongside. Give the Design
        Item ID, not a part number.

        Args:
            design_item_id: The component's Design Item ID.
            vault: The Workspace name. Usually left out; see
                ``lib_get_vault_name``.
            lib_identifier_kind: Altium's TLibIdentifierKind, tried first:
                0 Any, 1 NameNoType, 2 NameWithType, 3 FullPath, 4 VaultName
                (the default). A managed part Altium placed shows the kind
                and identifier that work, through ``obj_query`` on
                ``eSchComponent``.

        Returns:
            ``placeable``, ``loader_callable``, lib_identifier_kind (the
            kind that loaded, -1 if none), ``load_probe`` (``kind:result``
            for each try), the loaded ``loaded_design_item_id``,
            ``vault_guid``, ``item_guid`` and ``revision_guid``, then
            ``library_path``, ``display_path``, ``lifecycle_state``,
            ``has_revisions``, ``revisions``, ``placement_parameters``,
            ``note`` and ``diag`` (library manager calls that raised).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"design_item_id": design_item_id}
        if vault:
            params["vault"] = vault
        if lib_identifier_kind is not None:
            params["lib_identifier_kind"] = int(lib_identifier_kind)
        return await bridge.send_command_async(
            "library.get_vault_component", params)

    @mcp.tool()
    async def lib_uninstall_library(library_path: str) -> dict[str, Any]:
        """Unregister a library from the environment's Available Libraries.

        A .PvLib is removed from the PCB editor's installed pad/via
        libraries instead.

        Args:
            library_path: absolute path to the library file.

        Returns:
            ``uninstalled`` (checked against the installed list),
            ``still_installed``, ``closed_document`` (an .IntLib open as a
            document was closed), ``library_path`` and ``file_locked``
            (True: Altium still holds the file, so it cannot be deleted
            or rebuilt in place until Altium restarts).
        """
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "library.uninstall_library", {"library_path": library_path}
        )
        locked = _file_locked(library_path)
        if isinstance(reply, dict) and locked is not None:
            reply["file_locked"] = locked
            if locked:
                reply["reason"] = (
                    "the library is uninstalled but Altium still holds the "
                    "file open; no script call releases it. Build to another "
                    "file name, or restart Altium to free it.")
        return reply

    @mcp.tool()
    async def lib_delete_component(
        component_name: str = "",
        library_path: str = "",
        component_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Delete one symbol from a schematic library (.SchLib).

        Removes one named component; save with app_save_all. An unknown
        name is COMPONENT_NOT_FOUND.

        Args:
            component_name: the component's LibReference (its library name).
            library_path: optional absolute .SchLib path to target; defaults
                to the currently focused library document.
            component_index: alternative to component_name; the integer
                `index` from lib_get_components. Use it to delete a part
                whose name carries unreproducible bytes (embedded quote or
                control char). Provide exactly one of the two.

        Returns:
            {"success": true, "library_path": "...", "deleted": "..."}.
        """
        if not component_name and component_index is None:
            return {"ok": False, "reason":
                    "provide component_name or component_index to pick "
                    "the part"}
        bridge = get_bridge()
        params: dict[str, Any] = {"library_path": library_path}
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        return await bridge.send_command_async(
            "library.delete_component", params,
        )

    @mcp.tool()
    async def lib_rename_component(
        new_name: str = "",
        component_name: str = "",
        library_path: str = "",
        component_index: Optional[int] = None,
        items: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Rename one symbol's LibReference in a schematic library (.SchLib).

        Also repairs a name a caller cannot type (a quote or control
        character from a broken import): address it by
        ``component_index``. A name another component has, case ignored, is
        NAME_EXISTS, or in ``failures`` when items run as a batch.
        Save with app_save_all.

        For several, give ``items``: a list of {component_name, new_name}
        dicts (component_index works too). Items by name in one library
        run as one batch in Altium; arguments given beside ``items`` apply
        to every item.

        Args:
            new_name: the clean LibReference to write.
            component_name: current LibReference of the target. Provide this
                or component_index.
            library_path: optional absolute .SchLib path; defaults to the
                focused library.
            component_index: the integer `index` from lib_get_components,
                the name-free way to pick the target. Provide this or
                component_name.

        Returns:
            {"success": true, "library_path": "...", "old_name": "...",
             "new_name": "..."}. With items by name: the counts of renamed
            and failed; otherwise each item's own reply.
        """
        if items is not None:
            if not isinstance(items, list) or not items or not all(
                    isinstance(i, dict) for i in items):
                return {"ok": False, "reason": "items must be a non-empty "
                                               "list of argument dicts"}
            shared = {k: v for k, v in (("new_name", new_name),
                                        ("component_name", component_name),
                                        ("library_path", library_path)) if v}
            takes = {"new_name", "component_name", "library_path",
                     "component_index"}
            for n, item in enumerate(items):
                unknown = sorted(k for k in item if k not in takes)
                if unknown:
                    return {"ok": False, "reason": f"items[{n}] takes no "
                            f"argument {', '.join(unknown)}; nothing was sent",
                            "takes": sorted(takes)}
            merged = [{**shared, **i} for i in items]
            libraries = {m.get("library_path", "") for m in merged}
            by_name = all(m.get("component_name") and m.get("new_name")
                          and m.get("component_index") is None
                          for m in merged)
            if by_name and len(libraries) == 1:
                return await lib_batch_rename(
                    [{"old_name": m["component_name"],
                      "new_name": m["new_name"]} for m in merged],
                    library_path=libraries.pop() or None)
            from .bulk import run_bulk
            return await run_bulk(lib_rename_component, "lib_rename_component",
                                  merged, {}, {})
        if not new_name:
            return {"ok": False, "reason":
                    "lib_rename_component needs new_name, or items"}
        if not component_name and component_index is None:
            return {"ok": False, "reason":
                    "provide component_name or component_index to pick "
                    "the part"}
        bridge = get_bridge()
        params: dict[str, Any] = {
            "new_name": new_name,
            "library_path": library_path,
        }
        if component_name:
            params["component_name"] = component_name
        if component_index is not None:
            params["component_index"] = component_index
        return await bridge.send_command_async(
            "library.rename_component", params,
        )

    @mcp.tool()
    async def lib_delete_footprint_primitives(
        footprint_name: str,
        object_type: str = "",
        layer: str = "",
        library_path: str = "",
        include_pads: bool = False,
        confirm: bool = False,
        identifier: str = "",
        pad_name: str = "",
    ) -> dict[str, Any]:
        """Delete primitives inside ONE footprint of a PCB library.

        The library-scoped delete: ``obj_delete`` and ``pcb_delete_object``
        act on a BOARD, and aimed at a library can delete from another
        open PcbDoc. The library, footprint
        and type or layer must all match. Pads are kept unless
        ``include_pads``. A footprint on screen is edited with another
        made current, then shown again (``was_current``).

        Args:
            footprint_name: The footprint to edit. Required.
            object_type: e.g. "track", "arc", "text", "region", "fill".
                Give this or ``layer``.
            layer: One layer, e.g. "TopOverlay" or a stack name such as
                "Top Assembly"; an unknown name is refused.
            library_path: The .PcbLib; default the focused document.
            include_pads: Allow pads to be removed.
            confirm: Required True; check first with
                ``lib_get_footprint_primitives`` or
                ``lib_count_layer_objects``. In a library of one
                footprint a temporary ``EDA_AGENT_HOLD`` footprint is
                made current for the delete and removed again.
            identifier: 3D bodies whose Identifier starts with this (one
                prefix takes every suffix a tool wrote); implies
                object_type "body". Bodies built by a tool can be taken
                away without the footprint's own STEP model, which sits
                on the same layer.
            pad_name: The pads with this designator (every one of them;
                ``layer`` narrows to one side); implies object_type "pad"
                and include_pads.

        Returns:
            ``library``, ``footprint``, ``matched``, ``removed``,
            ``leftover`` (matching primitives still there after the
            delete, counted again), ``hint`` (why, when something matched
            and stayed or nothing matched), ``examined``, ``layers``,
            ``pads_included``, ``was_current``.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not (object_type.strip() or layer.strip() or identifier.strip()
                or pad_name.strip()):
            return {"ok": False, "reason": (
                "give object_type, layer, identifier or pad_name. Emptying a "
                "whole footprint is not something to reach by leaving them off")}
        if identifier.strip() and object_type.strip() not in ("", "body"):
            return {"ok": False, "reason": "identifier picks 3D bodies; object_type is body"}
        if pad_name.strip() and (object_type.strip() not in ("", "pad")
                                 or identifier.strip()):
            return {"ok": False, "reason": "pad_name picks pads; object_type is pad"}

        params: dict[str, Any] = {"footprint_name": footprint_name}
        if object_type.strip():
            params["object_type"] = object_type.strip()
        if layer.strip():
            params["layer"] = layer.strip()
        if library_path.strip():
            params["library_path"] = library_path.strip()
        if include_pads:
            params["include_pads"] = "true"
        if confirm:
            params["confirm"] = "true"
        if identifier.strip():
            params["identifier"] = identifier.strip()
        if pad_name.strip():
            params["pad_name"] = pad_name.strip()

        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.delete_footprint_primitives", params)

    @mcp.tool()
    async def lib_move_bodies_to_layer(
        layer: str,
        footprint_names: Optional[list[str]] = None,
        keep_layers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Put the 3D bodies of the focused PCB library on one mechanical
        layer.

        For libraries merged from sources that used different layers.
        Bodies already on the layer are counted and left; nothing is added
        or removed.

        Args:
            layer: The mechanical layer, by number ("Mechanical13") or by
                the name the library's stack gives it. Anything else is
                refused, as Altium's body dialog only offers mechanical
                layers.
            footprint_names: Only these footprints. Empty means every
                footprint in the library; names no footprint has come
                back in ``not_found``.
            keep_layers: Layers whose bodies stay where they are, by the
                same names as ``layer``. A body already on one of them is
                counted as already on the layer. Every other body moves.
                An unknown name refuses the whole call, and nothing moves.
                Empty: every body moves.

        Does NOT save the library. A mechanical layer the library has not
        enabled is accepted, with ``layer_enabled`` false and a
        ``warning``, since Altium does not draw what is on it.

        Returns:
            Dict with ``layer``, ``layer_enabled``, ``footprints``,
            ``bodies``, ``moved``,
            ``already_on_layer``, ``footprints_without_bodies``,
            ``not_found``, and ``items`` (``{name, moved, from}`` for
            each footprint that changed).
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        params: dict[str, Any] = {"layer": layer.strip()}
        names = [n.strip() for n in (footprint_names or []) if n.strip()]
        if names:
            params["footprint_names"] = "\t".join(names)
        keep = [k.strip() for k in (keep_layers or []) if k.strip()]
        if keep:
            params["keep_layers"] = ",".join(keep)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.move_bodies_to_layer", params, timeout=60.0)

    @mcp.tool()
    async def lib_set_symbol_parts(
        name: str,
        library_path: str = "",
        part_count: Optional[int] = None,
        display_mode_count: Optional[int] = None,
        remove_parts: Optional[list[int]] = None,
        allow_pins: bool = False,
    ) -> dict[str, Any]:
        """Set how many parts and display modes a SchLib symbol has, or
        remove given parts.

        Uses the library editor's own Add Part / Remove Part and Add /
        Remove Display Mode, one step at a time, each read back. Parts
        and modes are added and removed at the end: a part count going
        from 4 to 2 removes parts 4 and 3 with their pins and graphics
        (``pins_removed`` says how many). A new part or mode is empty;
        draw it with lib_add_pins (a pin's ``display_mode`` names the
        mode) and the lib_add_symbol_* tools.

        Args:
            name: The symbol (its library reference).
            library_path: The .SchLib. Defaults to the focused library.
            part_count: Parts wanted, from 1. Omit to leave as is.
            display_mode_count: Display modes wanted, from 1 (the normal
                mode only). Omit to leave as is.
            remove_parts: Part numbers to take out from anywhere, e.g.
                [4, 6, 11]: removed highest first, each checked by what
                every other part still holds; the parts after a removed
                one move down. Given alone, without the counts. A part
                that still has pins is refused (``PART_HAS_PINS``, nothing
                changed) unless ``allow_pins``.
            allow_pins: Remove parts in ``remove_parts`` with their pins.

        Does NOT save the library.

        Returns:
            ``part_count_before``, ``part_count``,
            ``display_mode_count_before``, ``display_mode_count``,
            ``pins_removed``, and ``complete`` (false with ``stopped``
            saying which step did not take). With ``remove_parts``:
            ``removed_parts`` and ``parts`` (pins per part left).
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        if remove_parts:
            if part_count is not None or display_mode_count is not None:
                return {"ok": False, "reason": "give remove_parts alone, "
                        "without part_count or display_mode_count"}
            if any(int(p) < 1 for p in remove_parts):
                return {"ok": False, "reason": "parts are numbered from 1"}
            params_rm: dict[str, Any] = {
                "name": name.strip(),
                "remove_parts": ",".join(str(int(p)) for p in remove_parts),
                "allow_pins": "true" if allow_pins else "false"}
            path = library_path.strip()
            if path:
                if not Path(path).is_file():
                    return {"ok": False, "reason": f"{path} is not a file"}
                params_rm["library_path"] = path
            return await get_bridge().send_command_async(
                "library.set_symbol_parts", params_rm, timeout=60.0)
        if part_count is None and display_mode_count is None:
            return {"ok": False, "reason": "give part_count, display_mode_count, "
                    "remove_parts, or both counts"}
        params: dict[str, Any] = {"name": name.strip()}
        for key, value in (("part_count", part_count),
                           ("display_mode_count", display_mode_count)):
            if value is None:
                continue
            if value < 1:
                return {"ok": False, "reason": f"{key} starts at 1"}
            params[key] = str(value)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_symbol_parts", params, timeout=60.0)

    @mcp.tool()
    async def lib_set_symbol_aliases(
        name: str,
        library_path: str = "",
        add: Optional[list[str]] = None,
        remove: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Read, add or remove a SchLib symbol's aliases.

        An alias lets one symbol be placed under several part names (a
        74HC00 drawn once, offered as 74HCT00 too). Removal runs before
        adding. Call with only ``name`` to read.

        Args:
            name: The symbol (its library reference).
            library_path: The .SchLib. Defaults to the focused library.
            add: Alias names to add.
            remove: Alias names to remove.

        Does NOT save the library.

        Returns:
            ``aliases_before`` and ``aliases``.
        """
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        params: dict[str, Any] = {"name": name.strip()}
        for key, values in (("add", add), ("remove", remove)):
            items = [v.strip() for v in (values or []) if v and v.strip()]
            if any("\t" in v for v in items):
                return {"ok": False, "reason": f"{key}: an alias cannot hold a tab"}
            if items:
                params[key] = "\t".join(items)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        return await get_bridge().send_command_async(
            "library.set_symbol_aliases", params, timeout=60.0)

    @mcp.tool()
    async def lib_check_schlib(
        library_path: str = "",
        checks: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Run Altium's own component rule check on a schematic library.

        Checks every symbol for duplicate pins, duplicate parts, missing
        pin numbers, names, designator, footprint or description, and
        gaps in the pin numbering. No report window opens; Altium writes
        its report as <library>.ERR beside the library, and that is
        read back.

        Args:
            library_path: The .SchLib. Defaults to the focused library.
            checks: Only these: duplicate_pins, duplicate_component,
                missing_pin_number, missing_default_designator,
                missing_footprint, missing_description, missing_pin_name,
                missing_pins_in_sequence. ``None`` runs all.

        Returns:
            ``ran``, ``report`` (the .ERR file Altium wrote beside the
            library, None when it wrote none), ``symbols_with_problems``
            and ``problems`` (``symbol`` and the ``problems`` Altium
            named, such as "No Footprint").
        """
        import time
        params: dict[str, Any] = {}
        if checks is not None:
            unknown = [c for c in checks if c not in _SCHLIB_CHECKS]
            if unknown or not checks:
                return {"ok": False, "reason": "checks are: " + ", ".join(_SCHLIB_CHECKS)}
            params["checks"] = "\t".join(checks)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            params["library_path"] = path
        started = time.time() - 2
        reply = await get_bridge().send_command_async(
            "library.check_schlib", params, timeout=180.0)
        if not isinstance(reply, dict) or not reply.get("library"):
            return reply
        report, problems = _schlib_check_report(Path(reply["library"]), started)
        reply["report"] = str(report) if report else None
        reply["symbols_with_problems"] = len(problems)
        reply["problems"] = problems
        return reply

    @mcp.tool()
    async def lib_check_pcblib(
        library_path: str = "",
        checks: Optional[list[str]] = None,
        footprint_name: str = "",
    ) -> dict[str, Any]:
        """Check a PCB library's footprints, as Altium's Component Rule Check.

        The same checks, run here without the dialog: duplicate_pads (one pad name used
        twice), duplicate_primitives (the same object drawn twice on one
        layer), missing_pad_names, mirrored_component (primitives on the
        bottom side only), offset_reference (the origin outside the
        footprint), shorted_copper (pads of different names joined by
        copper), unconnected_copper (copper touching no pad) and
        duplicate_footprints (two footprints with one name). Copper
        touches when Altium measures no gap between two pieces on a
        shared layer; a through-hole pad or via is on every copper layer.
        Each footprint is shown in turn to measure it, and the one shown
        before is shown again at the end. Nothing is changed.

        Args:
            library_path: The .PcbLib. Defaults to the focused library.
            checks: Only these, from the names above. ``None`` runs all.
            footprint_name: Only this footprint.

        Returns:
            ``footprints_checked``, ``footprints_with_problems`` and
            ``footprints`` [{footprint, pieces, problems [{check,
            detail}]}]; positions in a detail are mil from the
            footprint's origin. ``basic_3d_models`` names the footprints
            whose 3D model is only extruded, cylinder or sphere bodies
            when the Config tab does not allow basic 3D models: tell the
            user and ask before replacing any.
        """
        from ..preferences import (basic_3d_models_allowed,
                                   basic_3d_models_report, is_basic_3d_model)
        params: dict[str, Any] = {}
        if checks is not None:
            unknown = [c for c in checks if c not in _PCBLIB_CHECKS]
            if unknown or not checks:
                return {"ok": False, "reason": "checks are: " + ", ".join(_PCBLIB_CHECKS)}
            params["checks"] = "\t".join(checks)
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            if Path(path).suffix.lower() != ".pcblib":
                return {"ok": False, "reason": "library_path is a .PcbLib"}
            params["library_path"] = path
        if footprint_name.strip():
            params["footprint_name"] = footprint_name.strip()
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.check_pcblib", params, timeout=600.0)
        if isinstance(result, dict) and not basic_3d_models_allowed():
            footprints, _ = await _read_library_geometry(bridge, path or None)
            only = footprint_name.strip()
            result.update(basic_3d_models_report([
                str(fp.get("name") or "") for fp in footprints
                if (not only or fp.get("name") == only) and "step_bodies" in fp
                and is_basic_3d_model(int(fp.get("bodies") or 0),
                                      int(fp.get("step_bodies") or 0))]))
        return result

    @mcp.tool()
    async def lib_set_pin_timing(
        component_name: str,
        pins: dict[str, dict[str, float]],
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set symbol pins' package length and propagation delay.

        The length and delay inside the package, from the die to the
        pin, which Altium adds to a net's routed length when it matches
        lengths. Every pin with the designator is set, a pin repeated in
        another display mode too. The edit is in memory until
        app_save_all.

        Args:
            component_name: The symbol in the .SchLib.
            pins: designator -> ``{"package_length_mil": 120.5,
                "propagation_delay_ps": 35}``; either key alone sets only
                that value. 0 clears it.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``pins_changed``, ``not_found`` (designators no pin has) and
            ``pins`` [{designator, package_length_mil,
            propagation_delay_ps}], read back from every pin.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        if not pins:
            return {"ok": False, "reason": "pins is empty"}
        items = []
        for des, values in pins.items():
            des = str(des).strip()
            if not des or any(c in des for c in ("=", ",", "~~")):
                return {"ok": False, "reason": f"pin designator {des!r} is empty or "
                        "holds '=', ',' or '~~'"}
            if not isinstance(values, dict):
                return {"ok": False, "reason": f"pin {des}: give a dict of values"}
            unknown = set(values) - {"package_length_mil", "propagation_delay_ps"}
            if unknown or not values:
                return {"ok": False, "reason": f"pin {des}: the keys are "
                        "package_length_mil and propagation_delay_ps"}
            fields = []
            for key in ("package_length_mil", "propagation_delay_ps"):
                value = values.get(key)
                if value is None:
                    fields.append("")
                    continue
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    return {"ok": False, "reason": f"pin {des}: {key} is not a number"}
                if not math.isfinite(number) or number < 0:
                    return {"ok": False, "reason": f"pin {des}: {key} must be 0 or more"}
                fields.append(repr(number))
            items.append(f"{des}={fields[0]},{fields[1]}")
        params: dict[str, Any] = {"component_name": component_name.strip(),
                                  "pins": "~~".join(items)}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        return await get_bridge().send_command_async(
            "library.set_pin_timing", params, timeout=120.0)

    def _supplier_links(reply: dict[str, Any]) -> list[dict[str, str]]:
        links: dict[int, dict[str, str]] = {}
        for p in reply.get("parameters") or []:
            links.setdefault(int(p["link"]), {})[p["field"]] = p["value"]
        return [{"link": n, **links[n]} for n in sorted(links)]

    @mcp.tool()
    async def lib_set_supplier_links(
        component_name: str,
        links: list[dict[str, str]],
        library_path: str = "",
    ) -> dict[str, Any]:
        """Replace a library symbol's manufacturer and supplier links.

        A file-based library keeps them as numbered parameters, the names
        Altium's Supplier Links writes: "Manufacturer 1",
        "Manufacturer Part Number 1", "Supplier 1", "Supplier Part
        Number 1", then 2 and on. Every existing one is removed and the
        given links are written from 1, so the list is the whole set; an
        empty list clears them. Other parameters are left alone. The
        edit is in memory until app_save_all.

        Args:
            component_name: The symbol in the .SchLib.
            links: ``{"manufacturer", "mpn", "supplier",
                "supplier_part_number"}`` each, any of them; a link with
                none is refused.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``removed`` and ``written`` (parameters), ``parameters`` read
            back, and ``links`` grouped by number.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        items = []
        for i, link in enumerate(links or [], 1):
            if not isinstance(link, dict):
                return {"ok": False, "reason": f"link {i} is not a dict"}
            unknown = set(link) - set(_SUPPLIER_LINK_FIELDS)
            if unknown:
                return {"ok": False, "reason": f"link {i}: unknown keys "
                        f"{sorted(unknown)}; the keys are "
                        + ", ".join(_SUPPLIER_LINK_FIELDS)}
            values = [str(link.get(k) or "").strip() for k in _SUPPLIER_LINK_FIELDS]
            if not any(values):
                return {"ok": False, "reason": f"link {i} is empty"}
            if any("^^" in v or "~~" in v for v in values):
                return {"ok": False, "reason": f"link {i}: a value holds '^^' or '~~'"}
            items.append("^^".join(values))
        params: dict[str, Any] = {"component_name": component_name.strip(),
                                  "links": "~~".join(items)}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        reply = await get_bridge().send_command_async(
            "library.set_supplier_links", params, timeout=120.0)
        if isinstance(reply, dict) and "parameters" in reply:
            reply["links"] = _supplier_links(reply)
        return reply

    @mcp.tool()
    async def lib_get_supplier_links(
        component_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """A library symbol's manufacturer and supplier links.

        Read from the numbered parameters a file-based library keeps them
        in ("Manufacturer 1", "Manufacturer Part Number 1", "Supplier 1",
        "Supplier Part Number 1", ...). Changes nothing.

        Args:
            component_name: The symbol in the .SchLib.
            library_path: The .SchLib. Defaults to the focused library.

        Returns:
            ``links`` [{link, manufacturer, mpn, supplier,
            supplier_part_number}] (the fields it has) and the
            ``parameters`` they came from.
        """
        if not component_name.strip():
            return {"ok": False, "reason": "component_name is required"}
        params: dict[str, Any] = {"component_name": component_name.strip()}
        if library_path.strip():
            params["library_path"] = library_path.strip()
        reply = await get_bridge().send_command_async(
            "library.get_supplier_links", params, timeout=120.0)
        if isinstance(reply, dict) and "parameters" in reply:
            reply["links"] = _supplier_links(reply)
        return reply

    @mcp.tool()
    async def lib_library_report(
        library_path: str,
        out_path: str = "",
    ) -> dict[str, Any]:
        """Write a library report: every symbol or footprint on one page.

        One HTML page, read through Altium without its dialog: for a
        .SchLib each symbol's description, designator, parts, pins,
        models and parameters; for a .PcbLib each footprint's
        description and pads. One read per entry, so a large library
        takes a while.

        Args:
            library_path: The .SchLib or .PcbLib.
            out_path: The .html to write. Defaults to "<library> Library
                Report.html" beside the library.

        Returns:
            ``report`` (the file), ``kind``, ``entries`` and ``unread``
            (entries Altium gave nothing for, also named on the page).
        """
        from ..export.library_report import render_library_report

        lib = Path(library_path.strip())
        kind = lib.suffix.lower().lstrip(".")
        if kind not in ("schlib", "pcblib"):
            return {"ok": False, "reason": "library_path is a .SchLib or .PcbLib"}
        if not lib.is_file():
            return {"ok": False, "reason": f"{lib} is not a file"}
        out = Path(out_path.strip()) if out_path.strip() else \
            lib.with_name(f"{lib.stem} Library Report.html")
        if out.suffix.lower() not in (".html", ".htm"):
            return {"ok": False, "reason": "out_path is an .html file"}
        bridge = get_bridge()
        entries: list[dict[str, Any]] = []
        unread: list[str] = []
        if kind == "schlib":
            listing = await bridge.send_command_async(
                "library.get_components", {"library_path": str(lib)}, timeout=120.0)
            if not isinstance(listing, dict) or "components" not in listing:
                return listing
            for comp in listing["components"]:
                name = comp.get("name") or ""
                d = await bridge.send_command_async(
                    "library.get_component_details",
                    {"component_name": name, "library_path": str(lib)}, timeout=120.0)
                if not isinstance(d, dict) or "pins" not in d:
                    unread.append(name)
                    continue
                desig = d.get("designator")
                entries.append({
                    "name": name, "description": d.get("description"),
                    "designator": desig.get("text") if isinstance(desig, dict) else desig,
                    "part_count": d.get("part_count_live", d.get("part_count")),
                    "pin_count": d.get("pin_count"),
                    "models": d.get("models") or [],
                    "parameters": d.get("parameters") or {}})
        else:
            listing = await bridge.send_command_async(
                "library.get_footprints", {"library_path": str(lib)}, timeout=120.0)
            if not isinstance(listing, dict) or "footprints" not in listing:
                return listing
            for fp in listing["footprints"]:
                name = fp.get("name") or ""
                d = await bridge.send_command_async(
                    "library.get_footprint_pads",
                    {"footprint_name": name, "library_path": str(lib)}, timeout=120.0)
                if not isinstance(d, dict) or "pads" not in d:
                    unread.append(name)
                    continue
                pads = d.get("pads") or []
                entries.append({
                    "name": name, "description": fp.get("description"),
                    "pad_count": len(pads),
                    "pad_names": [str(p.get("name", "")) for p in pads]})
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_library_report(str(lib), kind, entries, unread),
                       encoding="utf-8")
        return {"success": True, "report": str(out), "kind": kind,
                "entries": len(entries), "unread": unread}

    @mcp.tool()
    async def lib_save_footprint_library(
        footprint_name: str,
        out_path: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Write one footprint of a PCB library to a new .PcbLib of its own.

        Args:
            footprint_name: The footprint.
            out_path: Full path of the .PcbLib to write; never the source.
                On Altium 25 and later an existing file is written over; on
                older versions it must be a new file.
            library_path: The source library. Defaults to the focused one.

        Returns:
            ``written`` (a new file is at out_path) and ``reported``
            (whether the new destination was saved).
        """
        import os
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        if Path(out_path).suffix.lower() != ".pcblib":
            return {"ok": False, "reason": "out_path is a .PcbLib"}
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": f"{path} is not a file"}
            if Path(path).resolve() == Path(out_path).resolve():
                return {"ok": False, "reason": "out_path is the source library"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        before = _file_stamps(Path(out_path).parent).get(str(Path(out_path)))
        params: dict[str, Any] = {"footprint_name": footprint_name.strip(),
                                  "out_path": out_path}
        if path:
            params["library_path"] = path
        reply = await get_bridge().send_command_async(
            "library.save_footprint_library", params, timeout=120.0)
        if isinstance(reply, dict) and "reported" in reply:
            after = _file_stamps(Path(out_path).parent).get(str(Path(out_path)))
            reply["written"] = after is not None and after != before
        return reply

    @mcp.tool()
    async def lib_export_3d_model(
        footprint_name: str,
        out_path: str,
        library_path: str = "",
        body_index: int = 1,
    ) -> dict[str, Any]:
        """Write the STEP model of a footprint's 3D body to a file, through Altium.

        Altium re-encodes the model, so this gives the GEOMETRY, not the
        vendor's file: lib_extract_embedded_models gives the original
        bytes. Use this one for an unsaved library or a linked model.

        Args:
            footprint_name: The footprint whose model to write.
            out_path: Full path of the .step file to write.
            library_path: The .PcbLib. Defaults to the focused library.
            body_index: Which STEP body, 1-based, when a footprint has
                several.

        Returns:
            ``written`` (a new file is at out_path), ``model`` (the model
            file name Altium holds), ``footprint`` and ``out_path``.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        if not out_path or not Path(out_path).is_absolute():
            return {"ok": False, "reason": "out_path must be a full path"}
        if body_index < 1:
            return {"ok": False, "reason": "body_index starts at 1"}
        params: dict[str, Any] = {"footprint_name": footprint_name.strip(),
                                  "out_path": out_path,
                                  "body_index": str(body_index)}
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False, "reason": (
                    f"{path} is not a file. Altium would open a new, empty "
                    "library under that name.")}
            params["library_path"] = path
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.export_model_step", params, timeout=120.0)

    @mcp.tool()
    async def lib_set_3d_body(
        footprint_name: str,
        library_path: str = "",
        standoff_height: Optional[float] = None,
        overall_height: Optional[float] = None,
        opacity: Optional[float] = None,
        layer: str = "",
        body_index: Optional[int] = None,
        units: str = "mil",
        center_x: Optional[float] = None,
        center_y: Optional[float] = None,
    ) -> dict[str, Any]:
        """Read or change the 3D bodies already in a PcbLib footprint.

        Edits bodies in place: height, opacity, layer, centre and standoff
        (the Properties panel's Standoff Height). Call with only
        ``footprint_name`` to read every body.

        On a STEP body the standoff is the model's Z offset. Writing it
        also writes the model's rotations, read from Altium's export of
        the footprint as it is now, unsaved edits included. A STEP body
        the export does not hold is ``skipped``.

        Args:
            footprint_name: The footprint whose bodies to edit. Required.
            library_path: The .PcbLib. Defaults to the focused document;
                the edit is refused if that library cannot be focused,
                and a path that is not a file is refused before Altium
                sees it, since Altium opens a new, empty library there.
            standoff_height: Height of the body's base above the board.
            overall_height: Height of the body's top above the board.
            opacity: 0 (clear) to 1 (solid), not a percentage.
            layer: Move the body to this mechanical layer, by number
                ("Mechanical5") or the name the library's stack gives it.
            body_index: 1-based, in the order ``before`` lists them.
                Empty edits every body of the footprint.
            units: "mil" (default) or "mm" for the two heights and the
                centre.
            center_x, center_y: Move the body so the centre of its box is
                here, relative to the footprint origin (one body: give
                ``body_index``). An axis left out stays. ``after`` reads
                the centre back as ``center_x_mils`` / ``center_y_mils``;
                ``moved_as_asked`` compares it.

        Does NOT save the library.

        Returns:
            Dict with ``library``, ``footprint``, ``bodies``, ``changed``,
            and ``before`` / ``after``: one ``{index, layer, step,
            standoff_height_mils, overall_height_mils, opacity}`` per body
            touched with ``center_x_mils`` / ``center_y_mils``, read
            back from Altium (for a STEP body
            ``standoff_height_mils`` is the unused body field).
            ``exported_bodies`` is each body as Altium exports it, with
            ``model_z_offset_mils`` and ``rotation_deg``.
            ``model_z_offset_written`` lists the STEP bodies whose Z
            offset was written; read again to see it in
            ``exported_bodies``. ``skipped``: bodies left alone, why.
        """
        if not footprint_name.strip():
            return {"ok": False, "reason": "footprint_name is required"}
        unit = units.strip().lower()
        if unit not in ("mil", "mm"):
            return {"ok": False, "reason": f"units is 'mil' or 'mm', got {units!r}"}
        scale = MILS_PER_MM if unit == "mm" else 1.0
        params: dict[str, Any] = {"footprint_name": footprint_name.strip()}
        for name, value in (("standoff_height", standoff_height),
                            ("overall_height", overall_height)):
            if value is None:
                continue
            if value != value:                  # NaN
                return {"ok": False, "reason": f"{name} must be a number"}
            params[name] = str(round(value * scale, 4))
        if opacity is not None:
            if not 0 <= opacity <= 1:
                return {"ok": False,
                        "reason": "opacity is 0 (clear) to 1 (solid), "
                                  "not a percentage"}
            params["opacity"] = str(opacity)
        if body_index is not None:
            if body_index < 1:
                return {"ok": False, "reason": "body_index starts at 1"}
            params["body_index"] = str(body_index)
        if layer.strip():
            params["layer"] = layer.strip()
        for name, value in (("center_x", center_x), ("center_y", center_y)):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                return {"ok": False, "reason": f"{name} must be a number"}
            if body_index is None:
                return {"ok": False, "reason": "center_x and center_y move one body: "
                        "give body_index"}
            params[name] = str(round(value * scale, 4))
        path = library_path.strip()
        if path:
            if not Path(path).is_file():
                return {"ok": False,
                        "reason": f"{path} is not a file. Altium would open a "
                                  "new, empty library under that name."}
            params["library_path"] = path
        bridge = get_bridge()

        async def exported_bodies(lib: str) -> Optional[list[dict[str, Any]]]:
            if not lib:
                return None
            try:
                return footprint_export.body_models(await footprint_export.read_export(
                    bridge, lib, params["footprint_name"]))
            except footprint_export.ExportFailed:
                return None

        if "standoff_height" in params:
            if not path:
                # The rotations come from Altium's export: find which is in front.
                read = await bridge.send_command_async(
                    "library.set_3d_body", {"footprint_name": params["footprint_name"]},
                    timeout=60.0)
                path = read.get("library", "") if isinstance(read, dict) else ""
            bodies = await exported_bodies(path)
            if bodies is not None:
                params["saved_count"] = str(len(bodies))
                params["saved_models"] = "|".join(
                    f"{b['model_file']}|{b['model_type']}|{b['rotation_deg'][0]}"
                    f"|{b['rotation_deg'][1]}|{b['rotation_deg'][2]}" for b in bodies)
        reply = await bridge.send_command_async(
            "library.set_3d_body", params, timeout=60.0)
        if isinstance(reply, dict) and ("center_x" in params or "center_y" in params):
            after = reply.get("after") or [{}]
            body = after[0] if isinstance(after[0], dict) else {}
            reply["moved_as_asked"] = all(
                key not in params or abs(float(body.get(key + "_mils", 1e18))
                                          - float(params[key])) < 0.01
                for key in ("center_x", "center_y"))
        if isinstance(reply, dict):
            now = await exported_bodies(path or reply.get("library", ""))
            if now is not None:
                reply["exported_bodies"] = [dict(b, index=i) for i, b in enumerate(now, 1)]
        return reply

    @mcp.tool()
    async def lib_redraw_assembly(
        layer: str,
        footprint_names: Optional[list[str]] = None,
        outline_from: str = "auto",
        courtyard_layer: str = "",
        width: Optional[float] = None,
        designator: bool = True,
        text_height: float = 0,
        replace: bool = True,
        confirm: bool = False,
        units: str = "mil",
    ) -> dict[str, Any]:
        """Draw the assembly layer of the focused PCB library again from
        each footprint's own geometry: a rectangle round the part and a
        ``.Designator`` in its middle.

        With ``replace`` (the default) the tracks, arcs, texts, fills and
        regions on ``layer`` are cleared first; bodies and pads are never
        touched. Does NOT save. A layer the library has not enabled is
        accepted with ``layer_enabled`` false and a ``warning``.

        Args:
            layer: The mechanical layer for the drawing.
            footprint_names: Only these footprints. Empty means all.
            outline_from: ``body``, ``pads``, ``courtyard`` (drawn on
                ``courtyard_layer``) or ``auto`` (that order of
                preference). A footprint with none is in ``skipped``.
            courtyard_layer: The courtyard's layer; not ``layer`` when
                replacing.
            width: Line width (default 4 mil).
            designator: Place a centred ``.Designator``, upright in a
                tall box.
            text_height: 0 sizes it to the box (0.2 to 1 mm).
            replace: Clear the layer first; False draws beside it.
            confirm: Required with ``replace``.
            units: "mil" (default) or "mm" for ``width`` and
                ``text_height``.

        Returns:
            ``layer``, ``layer_enabled``, ``redrawn``, ``cleared``,
            ``skipped``, ``not_found``, ``items`` (``{name,
            outline_from, cleared, width_mm, height_mm}``).
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        source = (outline_from or "auto").strip().lower()
        if source not in ("auto", "body", "pads", "courtyard"):
            return {"ok": False, "reason": (
                f"outline_from must be auto, body, pads or courtyard; "
                f"got {outline_from!r}")}
        if source == "courtyard" and not courtyard_layer.strip():
            return {"ok": False,
                    "reason": "outline_from courtyard needs courtyard_layer"}
        if text_height < 0 or (width is not None and width <= 0):
            return {"ok": False,
                    "reason": "width must be above 0 and text_height 0 or more"}
        params: dict[str, Any] = {
            "layer": layer.strip(),
            "outline_from": source,
            "width": format_length(length_in(units, 4) if width is None else width),
            "designator": "true" if designator else "false",
            "replace": "true" if replace else "false",
        }
        names = [n.strip() for n in (footprint_names or []) if n.strip()]
        if names:
            params["footprint_names"] = "\t".join(names)
        if courtyard_layer.strip():
            params["courtyard_layer"] = courtyard_layer.strip()
        if text_height:
            params["text_height"] = format_length(text_height)
        if confirm:
            params["confirm"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.redraw_assembly", _with_units(params, units), timeout=120.0)

    @mcp.tool()
    async def lib_delete_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Delete one footprint from a PCB library (.PcbLib).

        Marks the library changed; does NOT write to disk: save with
        `app_save_all`. An unknown name is FOOTPRINT_NOT_FOUND.

        Args:
            footprint_name: the footprint's name in the library.
            library_path: optional absolute .PcbLib path to target; defaults
                to the currently focused library document.

        Returns:
            {"success": true, "library_path": "...", "deleted": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.delete_footprint",
            {"footprint_name": footprint_name, "library_path": library_path},
        )

    @mcp.tool()
    async def lib_set_model_name(
        component_name: str,
        new_model_name: str,
        model_name: str = "",
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set a model's model_name (footprint reference) on a SchLib symbol.

        Rewrites the ModelName of one of the component's implementations.
        If model_name is given, the model whose current ModelName matches is
        targeted; otherwise the current (or first) model is used.

        Args:
            component_name: the component's LibReference.
            new_model_name: the new model_name to write.
            model_name: optional current model_name to target a specific one.
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "component": "...", "new_model_name": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_model_name",
            {
                "component_name": component_name,
                "new_model_name": new_model_name,
                "model_name": model_name,
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_set_model_source(
        component_name: str,
        source_library: str,
        model_name: str = "",
        use_component_library: Optional[bool] = None,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Write the datafile-link Location (source library) on a footprint model.

        With an empty Location a footprint resolves by name in the editor
        but is missing from a compiled library, with no compile error.
        Targets footprint models named model_name, or all of them. Copy
        the exact source_library from a model that embeds correctly
        (``lib_get_component_details`` shows each model's location); it
        is written as given.

        Args:
            component_name: the component's LibReference.
            source_library: the source-library reference written into Location.
            model_name: optional footprint model name to target one model.
            use_component_library: optional; sets the embed-vs-search flag.
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "component": "...", "source_library": "...",
             "models_updated": N}.
        """
        params: dict[str, Any] = {
            "component_name": component_name,
            "source_library": source_library,
            "model_name": model_name,
            "library_path": library_path,
        }
        if use_component_library is not None:
            params["use_component_library"] = (
                "true" if use_component_library else "false"
            )
        bridge = get_bridge()
        return await bridge.send_command_async("library.set_model_source", params)

    @mcp.tool()
    async def lib_remove_model(
        component_name: str,
        model_name: str,
        keep_one: bool = False,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Remove models (implementations) from a SchLib component by name.

        Removes every implementation whose ModelName equals model_name. With
        keep_one=True it keeps the first match and removes the rest, which
        deletes duplicate model links while preserving one. Errors if the
        component is not found; returns removed=0 if no model matches.

        Args:
            component_name: the component's LibReference.
            model_name: the ModelName of the model(s) to remove.
            keep_one: keep the first match and remove the rest (dedup).
            library_path: optional .SchLib path; defaults to the focused lib.

        Returns:
            {"success": true, "model_name": "...", "removed": N,
             "kept_one": bool}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.remove_model",
            {
                "component_name": component_name,
                "model_name": model_name,
                "keep_one": "true" if keep_one else "false",
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_rename_footprint(
        footprint_name: str,
        new_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Rename a footprint in a PCB library (.PcbLib).

        Renames the footprint whose name is footprint_name to new_name.
        Errors if footprint_name is not found or new_name already exists in
        the library.

        MARKS the .PcbLib dirty; it does not write. Call `app_save_all` to
        flush, and check what it reports actually reached disk.

        Args:
            footprint_name: the current footprint name.
            new_name: the new footprint name.
            library_path: optional .PcbLib path; defaults to the focused lib.

        Returns:
            {"success": true, "footprint": "...", "new_name": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.rename_footprint",
            {
                "footprint_name": footprint_name,
                "new_name": new_name,
                "library_path": library_path,
            },
        )

    @mcp.tool()
    async def lib_set_footprint_description(
        footprint_name: str,
        description: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Set the Description of a footprint in a PCB library (.PcbLib).

        The footprint twin of lib_set_component_description. The text is
        read back; ``success`` is false when Altium holds something else.
        Marks the library modified; app_save_document writes it.

        Args:
            footprint_name: The footprint.
            description: The new text; "" clears it.
            library_path: Optional .PcbLib path; defaults to the focused one.

        Returns:
            ``success``, ``footprint``, ``was`` and ``description`` (as read
            back).
        """
        return await get_bridge().send_command_async(
            "library.set_footprint_description",
            {"footprint_name": footprint_name, "description": description,
             "library_path": library_path})

    @mcp.tool()
    async def lib_probe_footprint(
        footprint_name: str,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Read-only dump of a PcbLib footprint's name-bearing fields.

        Finds where an old name persists after a rename: every text
        primitive with its object_id, plus name, description, height and
        primitive count.

        Args:
            footprint_name: the footprint name.
            library_path: optional .PcbLib path; defaults to the focused lib.

        Returns:
            {"success": true, "footprint": "...", "description": "...",
             "height_mils": N, "primitive_count": N,
             "texts": [{"object_id": N, "text": "..."}]}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.probe_footprint",
            {"footprint_name": footprint_name, "library_path": library_path},
        )

    @mcp.tool()
    async def lib_get_pad_geometry(
        footprint_name: str,
        library_path: str = "",
        compact: bool = False,
    ) -> dict[str, Any]:
        """Pad geometry of one PcbLib footprint as floats in mm, relative
        to the footprint origin (no integer-mil rounding, for datasheet
        tolerance checks).

        Args:
            footprint_name: the footprint name in the library.
            library_path: optional .PcbLib path; defaults to the
                focused library.
            compact: pads as ``[name, x_mm, y_mm]`` rows only (a
                thousand-ball BGA in a short reply).

        Returns:
            {name, description, library_path, pad_count, pads: [{
             name, id, x_mm, y_mm, copper_x_mm, copper_y_mm, w_mm, h_mm,
             shape, corner_pct, rotation, hole_rotation, hole_mm,
             hole_w_mm, hole_type, slot_aligned (slots only), plated,
             smd, layer, selected, mode, paste_expansion_mm,
             paste_expansion_source, paste_expansion_state,
             mask_expansion_mm, mask_bottom_expansion_mm, mask_separate,
             mask_expansion_source, mask_expansion_state, mask_shape,
             paste_shape}]}.
            selected is whether the pad is selected in the editor (what
            lib_set_pad_properties selected=True acts on); mode is the
            stack mode, 0 simple, 1 top-middle-bottom, 2 full stack.
            id names the pad for lib_set_pad_properties (stable while the
            library is open). x/y is the pad origin, copper_x/y the copper centre (differs
            on a custom pad). hole_rotation is relative to the pad.
            mask_expansion_mm is the top side when mask_separate, else
            both; mask_bottom_expansion_mm is the stored bottom value.
            *_source is 'manual' (pad override) or 'rule' (value 0; the
            rule holds it); *_state is the cache's manual/valid/invalid.
            mask_shape / paste_shape give each side's opening: "expansion"
            (copper grown by the expansion) or a shape the pad holds of
            its own (round, rectangular, ...), which no expansion changes;
            lib_set_pad_properties mask_shape="expansion" removes it.
        """
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "library.get_pad_geometry",
            {"footprint_name": footprint_name, "library_path": library_path},
        )
        if compact and isinstance(reply, dict) and isinstance(reply.get("pads"), list):
            rows = [[p.get("name"), p.get("x_mm"), p.get("y_mm")]
                    for p in reply["pads"] if isinstance(p, dict)]
            reply = {k: v for k, v in reply.items() if k != "pads"}
            reply.update(columns=["name", "x_mm", "y_mm"], pads=rows)
        return reply

    async def _pad_rows_by_id(items: list, shared: dict):
        """Items that name their pads by ``id`` go to the id writer as
        one call: every row checked first, one walk, all or nothing.
        Items by ``pad_name`` / ``selected`` return None and run one
        by one as before."""
        if not isinstance(items, list) or not items \
                or not all(isinstance(i, dict) for i in items):
            return None
        by_id = [bool(str({**shared, **i}.get("id") or "").strip())
                 for i in items]
        if not any(by_id):
            return None
        if not all(by_id):
            return {"success": False,
                    "error": "give every item an id, or none: pads named "
                             "by id are written together, all or nothing"}
        calls = [{k: v for k, v in {**shared, **i}.items() if v is not None}
                 for i in items]
        for key in ("footprint_name", "library_path", "units"):
            if len({str(c.get(key, "")) for c in calls}) > 1:
                return {"success": False,
                        "error": f"items by id write one footprint in one "
                                 f"call; {key} differs between items"}
        first = calls[0]
        if not first.get("footprint_name"):
            return {"success": False, "error": "footprint_name is required"}
        rows = []
        for c in calls:
            if c.get("pad_name") or c.get("selected"):
                return {"success": False,
                        "error": "an item names its pad by id, or by "
                                 "pad_name / selected, not both"}
            rows.append({k: v for k, v in c.items()
                         if k not in ("footprint_name", "library_path", "units",
                                      "pad_name", "selected")
                         and not (k == "new_name" and v == "")})
        return await lib_set_pad_geometry(
            footprint_name=first["footprint_name"], rows=rows,
            library_path=first.get("library_path", ""),
            units=first.get("units", "mil"))

    @mcp.tool()
    @bulk_items_by(_pad_rows_by_id)
    async def lib_set_pad_properties(
        footprint_name: str,
        pad_name: str = "",
        selected: bool = False,
        id: str = "",
        x_mm: Optional[float] = None,
        y_mm: Optional[float] = None,
        library_path: str = "",
        units: str = "mil",
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        bottom_x_size: Optional[float] = None,
        bottom_y_size: Optional[float] = None,
        shape: Optional[str] = None,
        bottom_shape: Optional[str] = None,
        corner_radius_pct: Optional[float] = None,
        stack_mode: Optional[str] = None,
        rotation: Optional[float] = None,
        hole_type: Optional[str] = None,
        hole_size: Optional[float] = None,
        hole_width: Optional[float] = None,
        hole_rotation: Optional[float] = None,
        plated: Optional[bool] = None,
        paste_expansion: Optional[float] = None,
        paste_manual: Optional[bool] = None,
        mask_expansion: Optional[float] = None,
        mask_bottom_expansion: Optional[float] = None,
        mask_separate: Optional[bool] = None,
        mask_manual: Optional[bool] = None,
        mask_from_hole_edge: Optional[bool] = None,
        paste_top_enabled: Optional[bool] = None,
        mask_shape: Optional[str] = None,
        paste_shape: Optional[str] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        new_name: str = "",
        clear_name: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Change existing pads in a PcbLib footprint, only the fields
        given, each read back. Pick pads by ``pad_name`` (every pad of
        that name), ``selected=True`` (the editor's selection) or ``id``
        (from ``lib_get_pad_geometry``).

        Many pads, different values: ``items``, one dict per pad. Items
        that all carry ``id`` are ONE walk, every item checked first and
        one bad item refusing the call, so a renumbering (3 -> 5,
        5 -> 7) needs no temporary names (about 6 s for 200 pads). Many
        pads, ONE value: select them with ONE broad set in
        ``lib_select_footprint_primitives``, then ``selected=True``.

        A written expansion is made manual (Altium ignores it otherwise);
        ``mask_manual`` / ``paste_manual`` False hands it back to the
        rule. On a per-layer stack ``x_size`` / ``y_size`` are the top
        size (``note``). Undo takes back one pad at a time.

        Args:
            footprint_name: The footprint holding the pad.
            pad_name: The designator; names need not be unique, so
                ``selected`` or ``id`` say which.
            selected: The pads selected in the editor.
            id: The pad's id (stable while the library is open).
            x_mm, y_mm: With ``id``, the position the read gave; a pad
                moved since refuses the call.
            library_path: .PcbLib path; default the focused library.
            units: "mil" (default) or "mm", for every length.
            x_size, y_size: Copper size (top size on a stacked pad).
            bottom_x_size, bottom_y_size: Bottom size; makes the pad
                top-middle-bottom.
            shape: "round", "rectangular", "octagonal" or "roundrect", on
                every copper layer the pad has.
            bottom_shape: Another shape for the bottom alone; makes the
                pad top-middle-bottom.
            corner_radius_pct: Roundrect corner, 0 to 100 % of half the
                shorter side; 25 when roundrect and not given.
            stack_mode: "simple" or "top-middle-bottom", written first.
            rotation: Degrees.
            hole_type: "round", "square" or "slot", written before the
                hole sizes.
            hole_size: Diameter, 0 for surface mount.
            hole_width: Slot length; makes a slot.
            hole_rotation: Slot rotation relative to the pad.
            plated: Whether the hole is plated.
            paste_expansion, mask_expansion: Expansions (mask: both
                sides unless ``mask_bottom_expansion`` is given).
            mask_bottom_expansion: Bottom mask; unlinks the sides.
            paste_manual, mask_manual: True keeps the value written,
                False hands it to the rule.
            mask_separate: Unlink (True) or link the mask sides.
            mask_from_hole_edge: Measure the mask from the drill edge.
            paste_top_enabled: The top paste opening on or off; holds
                only on a manual paste expansion (made manual first).
                Not before Altium Designer 25.
            mask_shape, paste_shape: "expansion" removes a shape the
                pad holds of its own on those layers (both sides), which
                no expansion changes; ``lib_get_pad_geometry`` names them.
            x, y: Move the pad from the footprint origin; one pad only.
            new_name: Renumber the pad.
            clear_name: True leaves the pad without a name: a pad the part
                does not use (an unused ball of a standard BGA), which
                lib_link_footprint leaves out of its pin and pad check.

        Returns:
            ``pads_changed``, ``pads_with_a_failed_write``, ``note`` and
            ``pads`` as read back (sizes, shape, ``middle_shape`` and
            ``bottom_shape`` of a stacked pad, corner, stack, rotation,
            hole, plating, expansions and their state, flags,
            ``all_writes_ran``); by id also ``rows`` and ``repeats``.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if id.strip():
            given = locals()
            return await _pad_rows_by_id(
                [{k: given[k] for k in _PAD_CALL_FIELDS}], {})
        if not pad_name and not selected:
            return {"success": False,
                    "error": "give pad_name, selected=True for the pads "
                             "selected in the editor, or id"}
        if x_mm is not None or y_mm is not None:
            return {"success": False,
                    "error": "x_mm / y_mm guard a pad named by id; to move "
                             "a pad give x / y"}
        if hole_type is not None and hole_type not in ("round", "square", "slot"):
            return {"success": False,
                    "error": "hole_type must be round, square or slot"}
        if hole_type in ("round", "square") and hole_width is not None:
            return {"success": False,
                    "error": "hole_width makes a slot; leave it out for a "
                             "round or square hole"}
        if stack_mode is not None and stack_mode not in ("simple",
                                                         "top-middle-bottom"):
            return {"success": False,
                    "error": "stack_mode must be simple or top-middle-bottom"}
        if corner_radius_pct is not None and not 0 <= corner_radius_pct <= 100:
            return {"success": False,
                    "error": "corner_radius_pct is 0 to 100"}
        if mask_manual is False and (mask_expansion is not None
                                     or mask_bottom_expansion is not None):
            return {"success": False,
                    "error": "mask_manual=False hands the mask to the rule; "
                             "a mask value with it would be ignored"}
        if paste_manual is False and paste_expansion is not None:
            return {"success": False,
                    "error": "paste_manual=False hands the paste to the rule; "
                             "a paste value with it would be ignored"}
        if clear_name and new_name.strip():
            return {"success": False,
                    "error": "clear_name leaves the pad without a name, new_name "
                             "gives it one: give one of them"}
        for key, value in (("mask_shape", mask_shape),
                           ("paste_shape", paste_shape)):
            if value is not None and value != "expansion":
                return {"success": False,
                        "error": f"{key} takes 'expansion', which removes a "
                                 f"shape the pad holds of its own so the "
                                 f"opening follows the copper and the "
                                 f"expansion"}
        params: dict[str, Any] = {"footprint_name": footprint_name,
                                  "pad_name": pad_name,
                                  "library_path": library_path}
        if selected:
            params["selected"] = "true"
        base = len(params)
        if hole_type is not None:
            params["hole_type"] = hole_type
        for key, value in (("x_size", x_size), ("y_size", y_size),
                           ("bottom_x_size", bottom_x_size),
                           ("bottom_y_size", bottom_y_size),
                           ("hole_size", hole_size), ("hole_width", hole_width),
                           ("paste_expansion", paste_expansion),
                           ("mask_expansion", mask_expansion),
                           ("mask_bottom_expansion", mask_bottom_expansion),
                           ("x", x), ("y", y)):
            if value is not None:
                params[key] = format_length(value)
        if new_name.strip():
            params["new_name"] = new_name.strip()
        if clear_name:
            params["clear_name"] = "true"
        for key, value in (("rotation", rotation),
                           ("hole_rotation", hole_rotation)):
            if value is not None:
                params[key] = float(value)
        if shape is not None:
            params["shape"] = shape
        if bottom_shape is not None:
            params["bottom_shape"] = bottom_shape
        if corner_radius_pct is not None:
            params["corner_radius_pct"] = float(corner_radius_pct)
        if stack_mode is not None:
            params["stack_mode"] = stack_mode
        if plated is not None:
            params["plated"] = bool(plated)
        for key, value in (("mask_separate", mask_separate),
                           ("mask_manual", mask_manual),
                           ("paste_manual", paste_manual),
                           ("mask_from_hole_edge", mask_from_hole_edge)):
            if value is not None:
                params[key] = "true" if value else "false"
        if paste_top_enabled is not None:
            # The top paste opening itself, not its expansion (issue #80).
            params["paste_top_enabled"] = "true" if paste_top_enabled else "false"
        for key, value in (("mask_shape", mask_shape),
                           ("paste_shape", paste_shape)):
            if value is not None:
                params[key] = value
        if len(params) == base:
            return {"success": False,
                    "error": "give at least one property to change"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_pad_properties", _with_units(params, units))

    @mcp.tool()
    async def lib_set_pad_geometry(
        footprint_name: str,
        rows: list[dict[str, Any]],
        library_path: str = "",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Change many pads of one PcbLib footprint in ONE call.

        Each row names its pad by ``id`` (from ``lib_get_pad_geometry``)
        and carries the fields to write, under the names
        ``lib_set_pad_properties`` uses: x_size, y_size, bottom_x_size,
        bottom_y_size, shape, bottom_shape, corner_radius_pct, stack_mode, rotation,
        hole_type, hole_size, hole_width, hole_rotation, plated,
        paste_expansion, paste_manual, mask_expansion,
        mask_bottom_expansion, mask_separate, mask_manual,
        mask_from_hole_edge, paste_top_enabled, mask_shape, paste_shape,
        x, y (a move, from the
        footprint origin), new_name and clear_name (True: no name). ``x_mm`` / ``y_mm`` as the read
        gave them (``x_mils`` / ``y_mils`` in a mil session) guard a row: a
        pad that has moved refuses the call.
        Every row is checked before anything is written. Pads are
        matched by id, never by name, so renumbering (3 -> 5, 5 -> 7)
        needs no temporary names. About 6 s for 200 pads. The same
        writer runs for ``lib_set_pad_properties`` given ``items`` that
        carry ``id``. In a library Undo takes back one pad at a time.

        Args:
            footprint_name: The footprint holding the pads.
            rows: One dict per pad: ``id`` (required), optional
                ``x_mm`` / ``y_mm`` guard, then the fields to change.
            library_path: Optional .PcbLib path; defaults to the
                focused library.
            units: "mil" (default) or "mm", for every length in rows.

        Returns:
            ``rows``, ``pads_changed``, ``pads_with_a_failed_write``,
            ``repeats`` (pads the walk handed out twice, expected 0),
            ``note``, and ``pads`` as read back, each with its ``id``.
        """
        refusal = _units_refusal(units)
        if refusal:
            return refusal
        if not rows:
            return {"success": False, "error": "rows is empty"}
        lengths = {"x_size", "y_size", "bottom_x_size", "bottom_y_size",
                   "hole_size", "hole_width", "paste_expansion",
                   "mask_expansion", "mask_bottom_expansion", "x", "y"}
        numbers = {"rotation", "hole_rotation", "corner_radius_pct",
                   "x_mm", "y_mm"}
        flags = {"plated", "paste_manual", "mask_separate", "mask_manual",
                 "mask_from_hole_edge", "paste_top_enabled", "clear_name"}
        words = {"id", "shape", "bottom_shape", "stack_mode", "hole_type", "new_name",
                 "mask_shape", "paste_shape"}
        known = lengths | numbers | flags | words
        ops = []
        for i, row in enumerate(rows):
            unknown = sorted(set(row) - known)
            if unknown:
                return {"success": False,
                        "error": f"row {i}: unknown field(s) {unknown}"}
            if not str(row.get("id") or "").strip():
                return {"success": False, "error": f"row {i}: id is required"}
            fields = []
            for key, value in row.items():
                if value is None:
                    continue
                if key in lengths:
                    text = format_length(value)
                elif key in numbers:
                    text = format_length(value)
                elif key in flags:
                    text = "true" if value else "false"
                else:
                    text = _payload_safe(str(value).strip())
                fields.append(f"{key}={text}")
            ops.append(";".join(fields))
        params = {"footprint_name": footprint_name, "rows": "~~".join(ops),
                  "library_path": library_path}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.set_pad_geometry", _with_units(params, units))

    @mcp.tool()
    async def lib_get_footprint_primitives(
        footprint_name: str,
        library_path: str = "",
        kinds: str = "",
        mask: bool = False,
    ) -> dict[str, Any]:
        """Every non-pad primitive of one PcbLib footprint, with where it is.

        Tracks, arcs, regions, fills, texts and vias, each with its layer
        (the name the library's stack gives it, plus ``layer_id``), in mm
        from the footprint's origin: the frame the ``lib_add_footprint_*``
        writers take. Pads are in ``lib_get_pad_geometry``. Read-only.

        Args:
            footprint_name: The footprint name in the library.
            library_path: Optional .PcbLib path; defaults to the focused
                library.
            kinds: Optional ``|`` list of what to read, from track, arc,
                region, fill, text, via and body (``"via|body"``); empty
                reads all. Each kind is its own filtered walk. A comma
                and a plural are read as meant; any other word is refused.
            mask: Add each fill's and region's solder_mode, paste_mode
                (none, rule or manual), paste_enabled (the paste tick)
                and solder / paste expansion.

        Every primitive carries ``selected``. Each via also carries its
        mask (top, bottom, separate, ``mask_expansion_source`` manual or
        rule, ``mask_from_hole_edge``), tenting, the four testpoint flags
        (read only), ``stack_mode`` and its top / mid / bottom diameters;
        each body its outline box (x1, y1, x2, y2).

        Returns:
            {name, library_path, height_mm, editor_origin_x_mm /
            editor_origin_y_mm (the editor's origin marker in this
            footprint's frame; null unless the footprint is the current
            one, as only that one's marker can be read), current (whether
            it is), kinds, bodies (a count),
            body_layers (the layer of each body), body_models [{layer,
            identifier, has_model, model_file (the file the model was
            embedded from), model_type (Altium's T3DModelType; 1 for a
            STEP model), step_solids (solids in that file when it is
            still there, else null: a STEP model is ONE body whatever its
            detail, so read this, not ``bodies``), rotation,
            overall_height_mm, standoff_mm}], tracks
            [{layer, layer_id, x1, y1, x2, y2, width}], arcs [{layer,
            layer_id, xc, yc, r, start, end, width}], regions and fills
            [{layer, layer_id, x1, y1, x2, y2, area and arc_edges
            (regions)}], texts
            [{text, layer, layer_id, x, y, size, rotation, x1, y1, x2,
            y2}], vias [{x, y, diameter, hole}]}. Tracks, arcs, regions
            and fills also carry keepout, and keepout_for where the
            restrictions act (a keepout, or KeepOutLayer). A text's box
            is Altium's cached one and can lag an edit made this session.
        """
        params: dict[str, Any] = {"footprint_name": footprint_name,
                                  "library_path": library_path}
        if kinds and str(kinds).strip():
            wanted, unknown = _primitive_kinds(kinds)
            if unknown or not wanted:
                return {"ok": False, "reason": (
                    f"kinds {kinds!r} names "
                    + (", ".join(repr(w) for w in unknown) or "nothing")
                    + ", which this read does not know; it reads "
                    + ", ".join(_PRIMITIVE_KINDS) + " (a | list, or empty "
                    "for all). Nothing was read: an unknown kind would have "
                    "come back as an empty list")}
            params["kinds"] = wanted
        if mask:
            params["mask"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "library.get_footprint_primitives", params)
        # ONE BODY IS NOT ONE BLOCK. A STEP model is a single body however
        # detailed it is; a take read "bodies": 1 on every footprint as
        # "single plain blocks" and rebuilt eleven models that already had
        # their terminations and leads. The file says how many solids.
        for model in (result.get("body_models") or []
                      if isinstance(result, dict) else []):
            if isinstance(model, dict) and model.get("model_file"):
                model["step_solids"] = await asyncio.to_thread(
                    _step_solid_count, str(model["model_file"]))
        return result

    @mcp.tool()
    async def lib_select_footprint_primitives(
        footprint_name: str,
        objects: list[dict[str, Any]],
        clear: bool = True,
    ) -> dict[str, Any]:
        """Select primitives of one PcbLib footprint in the editor, for an
        editor command that acts on the selection (obj_run_process with
        PCB:CustomPadShape to merge a pad and a region into a custom pad,
        or ``lib_set_pad_properties(selected=True)``). obj_select acts on a
        board, not a footprint. To delete, ``lib_delete_footprint_primitives``
        is far quicker than a selection and PCB:Clear.

        Several sets select together in one call; with ``clear=False`` a
        later call adds to the selection. Every object is checked against
        every set, so use ONE broad set (object_type + layer) for many
        objects: a set per pad name costs more than writing each pad. Pad names are not unique (an
        SMD "12" and a thru-hole "12" can share a footprint), so narrow by
        layer or box and check the reply before running the command.

        Args:
            footprint_name: The footprint, made current if it is not.
            objects: One or more filter sets; an object matching ANY set is
                selected. Each set has any of ``object_type`` ("pad",
                "region", "track", ...), ``layer`` ("TopLayer",
                "MultiLayer", ...), ``name`` (a pad's designator or a
                region's Name), ``box`` ([x1, y1, x2, y2] from the
                footprint origin, the box lib_get_footprint_primitives
                gives a region, fill or text; matched within 0.001 mm)
                and ``identifier`` (3D bodies whose Identifier starts with
                it, as lib_get_footprint_primitives reports in
                ``body_models``).
            clear: Deselect everything else first (default True).

        Returns:
            {selected (how many matched), layers (theirs), selected_total
            (everything the editor now holds selected)}
        """
        sets: list[str] = []
        for i, spec in enumerate(objects or []):
            if not isinstance(spec, dict):
                return {"ok": False, "reason": f"set {i} is not an object"}
            fields: list[str] = []
            for key in ("object_type", "layer", "name", "identifier"):
                value = str(spec.get(key) or "").strip()
                if value:
                    fields.append(f"{key}={payload_safe(value)}")
            box = spec.get("box")
            if box is not None:
                try:
                    x1, y1, x2, y2 = (float(v) for v in box)
                except (TypeError, ValueError):
                    return {"ok": False,
                            "reason": f"set {i}: box is [x1, y1, x2, y2]"}
                fields.append("box=" + ",".join(
                    format_length(v) for v in (x1, y1, x2, y2)))
            if not fields:
                return {"ok": False, "reason": f"set {i} has no filter; it "
                        "would select the whole footprint"}
            sets.append(";".join(fields))
        if not sets:
            return {"ok": False, "reason": "objects needs at least one set"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.select_footprint_primitives",
            {"footprint_name": footprint_name, "objects": "~~".join(sets),
             "clear": "true" if clear else "false"})

    @mcp.tool()
    async def lib_extract_embedded_models(
        library_path: str,
        footprint_name: str = "",
        model_names: Optional[list] = None,
        out_dir: str = "",
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Get back the ORIGINAL 3D model files (STEP) embedded in a .PcbLib.

        Byte for byte, as Altium exports them: each footprint is exported
        by Altium (its own JSON export, unsaved edits included) and the
        model files it carries are written out. The library is not saved.

        With ``footprint_name``, that footprint's models; with
        ``model_names``, only those; otherwise every footprint's.

        Args:
            library_path: The .PcbLib.
            footprint_name: Extract only this footprint's models.
            model_names: Model file names, e.g. ["NE555DR.stp"].
            out_dir: Folder to write to (default: the workspace's
                models/<library name>).
            overwrite: Replace files already there.

        Returns:
            ``written`` [{name, footprint, path, bytes, sha256, checksum,
            step_header, rotation_deg}], ``refused`` [{name, reason}],
            ``not_found`` (asked for, used by no footprint exported).
        """
        path = Path(library_path)
        if not path.is_file():
            return {"ok": False, "reason": f"no such library file: {library_path}"}
        bridge = get_bridge()
        if footprint_name:
            footprints = [footprint_name]
        else:
            listed = await bridge.send_command_async(
                "library.get_footprints", {"library_path": str(path)}) or {}
            footprints = [f.get("name", "") for f in listed.get("footprints") or []
                          if f.get("name")]
            if not footprints:
                return {"ok": False, "reason": "Altium listed no footprints in the library",
                        "altium": listed}
        target = Path(out_dir) if out_dir else (
            Path(bridge.config.workspace_dir) / "models" / path.stem)
        return await footprint_export.extract_models(
            bridge, str(path), target, footprints=footprints,
            names=list(model_names or []) or None, overwrite=overwrite)

    async def _live_footprint(footprint_name: str, library_path: str,
                              courtyard_layer: str, assembly_layer: str):
        """(model, notes) for one footprint, read from the library live:
        pads, every other primitive, and the library's layer kinds."""
        from ..bridge.exceptions import AltiumCommandError
        from ..design.landpattern.live import model_from_live

        bridge = get_bridge()
        args = {"footprint_name": footprint_name, "library_path": library_path}
        pads = await bridge.send_command_async("library.get_pad_geometry", args)
        prims = await bridge.send_command_async(
            "library.get_footprint_primitives", args)
        notes: list[str] = []
        mech = None
        want = str((prims or {}).get("library_path") or library_path)
        try:
            reply = await bridge.send_command_async(
                "library.get_mech_layers", {"library_path": want})
            got = str((reply or {}).get("library_path") or "")
            if got and want and got.lower() != want.lower():
                notes.append(f"layer kinds were read from {got}, not {want}; "
                             f"layers are matched by the names given only")
            else:
                mech = (reply or {}).get("layers") or []
        except AltiumCommandError as e:
            notes.append(f"layer kinds not read ({e.code or e}); courtyard "
                         f"and assembly come from the names given only")
        model = model_from_live(pads, prims, mech,
                                courtyard_layer=courtyard_layer,
                                assembly_layer=assembly_layer)
        if not model.pads and not model.graphics:
            notes.append(f"{footprint_name} is empty: no pads and no "
                         f"primitives")
        elif not any(g.layer == "courtyard" for g in model.graphics):
            notes.append("no courtyard found: no mechanical layer has the "
                         "Courtyard kind and courtyard_layer was not given")
        return model, notes

    @mcp.tool()
    async def lib_render_footprint(
        footprint_name: str,
        library_path: str = "",
        path: str = "",
        png: bool = True,
        courtyard_layer: str = "",
        assembly_layer: str = "",
    ) -> dict[str, Any]:
        """Draw a footprint as it is in its library, to look at.

        Read live (pads, every primitive, the library's layer kinds) and
        drawn the way ``footprint_render_package`` draws a planned one:
        copper with pad numbers and holes, paste, silkscreen, assembly
        dashed blue, courtyard magenta, anything else dashed grey. Which
        layer is the courtyard comes from Altium's layer KIND; a library
        whose layers have no kind set needs ``courtyard_layer`` /
        ``assembly_layer`` (e.g. "Mechanical15").

        Args:
            footprint_name: the footprint in the library.
            library_path: the .PcbLib; empty = the focused library.
            path: SVG to write; default <workspace>/renders/<name>_live.svg.
            png: also write a PNG beside it when a headless browser is
                installed.
            courtyard_layer / assembly_layer: layer names to use when the
                layer kinds do not say.

        Returns:
            {ok, svg_path, png_path, pads, roles (per role: count and
            extent in mm), height_mm, silk_over_copper (silkscreen lines
            that touch a pad, by pad), notes}.
        """
        from ..design.landpattern.live import role_summary, silk_over_copper
        from ..design.landpattern.svg import render_svg

        model, notes = await _live_footprint(
            footprint_name, library_path, courtyard_layer, assembly_layer)
        on_copper = silk_over_copper(model)
        if on_copper:
            notes.insert(0, f"silkscreen over copper on pad(s) "
                            f"{', '.join(sorted({h['pad'] for h in on_copper}))}")
        svg = render_svg(model, notes=[f"{len(model.pads)} pads, read live",
                                       *notes[:2]])
        if path:
            target = Path(path).with_suffix(".svg")
        else:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", model.name).strip("._") \
                or "footprint"
            target = get_config().workspace_dir / "renders" / f"{safe}_live.svg"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(svg, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "reason": f"could not write {target}: {exc}"}
        out: dict[str, Any] = {
            "ok": True, "svg_path": str(target), "png_path": None,
            "name": model.name, "pads": len(model.pads),
            "roles": role_summary(model), "height_mm": model.body.z1,
            "silk_over_copper": on_copper, "notes": notes,
            "legend": {"copper": "pads", "dark": "paste", "black": "silkscreen",
                       "blue dashed": "assembly", "magenta": "courtyard",
                       "grey dashed": "other layers"}}
        if png:
            from ..render import rasterize_svg, size_svg_for_raster

            sized, w_px, h_px = size_svg_for_raster(svg, target_width=1400)
            raster = target.with_suffix(".raster.svg")
            try:
                raster.write_text(sized, encoding="utf-8")
                rr = await asyncio.to_thread(
                    rasterize_svg, str(raster),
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
    async def lib_compare_footprints(
        footprint_a: str,
        footprint_b: str,
        library_a: str = "",
        library_b: str = "",
        tolerance_mm: float = 0.001,
        courtyard_layer: str = "",
        assembly_layer: str = "",
    ) -> dict[str, Any]:
        """What differs between two footprints, pad by pad and layer by layer.

        Both read live, from one library or two (a vendor's footprint
        against yours, an old revision against the new). Pads are matched
        by number: position, size, shape, corner radius, rotation, hole,
        plating, paste and mask expansion are compared. Silkscreen,
        assembly, courtyard and the other layers are compared by count and
        extent. ``same`` is true only when nothing differs over the
        tolerance.

        Args:
            footprint_a / footprint_b: footprint names.
            library_a / library_b: their .PcbLib files; empty = focused
                library (library_b defaults to library_a).
            tolerance_mm: smallest difference reported.
            courtyard_layer / assembly_layer: layer names to use when the
                layer kinds do not say.
        """
        from ..design.landpattern.live import compare_live

        model_a, notes_a = await _live_footprint(
            footprint_a, library_a, courtyard_layer, assembly_layer)
        model_b, notes_b = await _live_footprint(
            footprint_b, library_b or library_a, courtyard_layer,
            assembly_layer)
        out = compare_live(model_a, model_b, tol=max(0.0, tolerance_mm))
        out.update({"a": {"footprint": footprint_a,
                          "library": model_a.source.get("library_path")},
                    "b": {"footprint": footprint_b,
                          "library": model_b.source.get("library_path")},
                    "notes": sorted(set(notes_a + notes_b))})
        return out

    @mcp.tool()
    async def lib_build_integrated_library(
        package_path: str,
        source_libraries: list[str],
        install: bool = False,
    ) -> dict[str, Any]:
        """Package libraries into a LibPkg and compile it to an IntLib.

        Through Altium, end to end: the .LibPkg is created when it does
        not exist, each source library (.SchLib, .PcbLib, ...) is added to
        it, and the package is compiled. The IntLib Altium writes to
        "Project Outputs for <package>" is then looked for, and
        ``built`` is true only when a NEW file is there, so a compile
        that produced nothing is not reported as done. ``install`` adds
        the IntLib to the installed libraries.

        Args:
            package_path: the .LibPkg to create or update (full path).
            source_libraries: full paths of the libraries to package.
            install: install the compiled IntLib.
        """
        import os
        import time as _time

        if Path(package_path).suffix.lower() != ".libpkg":
            return {"success": False, "error": "BAD_PARAM",
                    "reason": "package_path must be a .LibPkg"}
        sources = [str(s) for s in (source_libraries or []) if str(s).strip()]
        missing = [s for s in sources if not os.path.isfile(s)]
        if not sources or missing:
            return {"success": False, "error": "MISSING_SOURCES",
                    "reason": ("no source libraries given" if not sources
                               else "not found: " + ", ".join(missing))}
        bridge = get_bridge()
        steps: dict[str, Any] = {}
        created = not os.path.isfile(package_path)
        if created:
            os.makedirs(os.path.dirname(package_path) or ".", exist_ok=True)
            steps["create"] = await bridge.send_command_async(
                "project.create", {"project_path": package_path})
        else:
            steps["open"] = await bridge.send_command_async(
                "project.open", {"project_path": package_path})
        added = []
        for src in sources:
            reply = await bridge.send_command_async(
                "project.add_document",
                {"document_path": src, "project_path": package_path})
            added.append({"library": src,
                          "ok": bool(isinstance(reply, dict)
                                     and reply.get("success", True))})
        out_dir = Path(package_path).parent / \
            f"Project Outputs for {Path(package_path).stem}"
        intlib = out_dir / f"{Path(package_path).stem}.IntLib"
        before = intlib.stat().st_mtime if intlib.is_file() else None
        started = _time.time()
        steps["compile"] = await bridge.send_command_async(
            "project.compile", {"project_path": package_path}, timeout=300.0)
        after = intlib.stat().st_mtime if intlib.is_file() else None
        built = after is not None and (before is None or after > before)
        out: dict[str, Any] = {
            "success": built, "built": built, "created": created,
            "package_path": package_path, "added": added,
            "intlib": str(intlib) if intlib.is_file() else None,
            "intlib_bytes": intlib.stat().st_size if intlib.is_file() else None,
            "compile_seconds": round(_time.time() - started, 1)}
        if not built:
            out["reason"] = (f"no new IntLib at {intlib} after the compile; "
                             f"read Altium's Messages panel for the errors")
        elif install:
            out["install"] = await bridge.send_command_async(
                "library.install_library", {"library_path": str(intlib)})
        return out

    @mcp.tool()
    async def lib_audit_footprint_vs_datasheet(
        footprint_name: str,
        spec_json: Any,
        library_path: str = "",
    ) -> dict[str, Any]:
        """Audit a footprint against the manufacturer's land pattern.

        Compares the live pads (count, position, size, shape, drill,
        numbering, thermal pad and its paste) with a spec transcribed
        from the manufacturer datasheet fetched in this conversation and
        cited in ``spec.source``. Origin and 90-degree rotation are
        aligned out; a mirrored pattern is reported, not compensated.

        The spec (JSON object or string):
          source: {datasheet_url, reference, part_number}   required
          pads: [{name, x, y, w, h, shape?, hole?}]         explicit, mm
          dual_row: {count, pitch, span, pad_w, pad_h, shape?}
          quad: {count, pitch, span_x, span_y, pad_w, pad_h, shape?}
          thermal_pad: {name, x, y, w, h, shape?}
          thermal_paste: 'full' | 'windowed'
          position_tol / size_tol: mm, default 0.05

        dual_row numbers like SOIC and quad like QFN (pin 1 top-left,
        CCW); otherwise give ``pads``. pad_w runs ACROSS the row in
        dual_row but ALONG it in quad. span / span_x / span_y are pad
        CENTRE to pad CENTRE (C on a vendor land pattern), never the
        outer extent Z or the package's lead span.

        Whatever the spec says, pads of different names whose copper
        overlaps are an error and a gap under 0.1 mm a warning
        (check ``pad_clearance``): a footprint that faithfully matches a
        misread spec still shorts.

        Returns:
            {ok, rotation_applied_deg, findings: [{check, severity,
             message, pad?, expected?, actual?}]} plus the footprint
            geometry under 'footprint' for reference. ok is true only
            with zero error-severity findings.
        """
        import json as _json

        from eda_agent.design.footprint_audit import (
            LandPatternSpec,
            audit_footprint_against_spec,
        )

        if isinstance(spec_json, str):
            try:
                spec_json = _json.loads(spec_json)
            except _json.JSONDecodeError as e:
                return {"ok": False, "reason":
                        f"spec_json is not valid JSON ({e}); pass the "
                        "land-pattern spec object or its JSON text"}
        try:
            spec = LandPatternSpec.model_validate(spec_json)
        except Exception as e:                         # pydantic ValidationError
            return {"ok": False, "reason":
                    f"spec_json does not match the land-pattern spec "
                    f"schema: {e}"}

        from ..bridge.exceptions import AltiumCommandError

        bridge = get_bridge()
        try:
            footprint = await bridge.send_command_async(
                "library.get_pad_geometry",
                {"footprint_name": footprint_name, "library_path": library_path},
            )
        except AltiumCommandError as e:
            return _unread_footprint(footprint_name, str(e), e.code)
        problem = _pad_geometry_problem(footprint)
        if problem:
            # A footprint that could not be read is not one with the wrong
            # pad count. Auditing the refusal reported "pad_count: expected
            # 8, actual 0" for a name that simply was not in the library.
            out = _unread_footprint(footprint_name, problem, "")
            out["footprint"] = footprint
            return out
        report = audit_footprint_against_spec(spec, footprint)
        report["footprint"] = footprint
        report["spec_source"] = spec.source.model_dump()
        return report

    @mcp.tool()
    async def lib_audit_footprint_vs_package(
        footprint_name: str,
        package: Any,
        density: str = "N",
        library_path: str = "",
        assembly_layer: str = "",
        courtyard_layer: str = "",
    ) -> dict[str, Any]:
        """Audit an existing PcbLib footprint against its package drawing.

        Takes the PackageSpec (as lib_create_footprint_from_package does).
        Reads only. Checks pad count, numbering and pin 1 (names a
        mirror-image footprint), pitch, lands against IPC-7351B within
        vendor tolerances, holes, exposed-pad paste, solder mask, origin,
        courtyard, silkscreen, assembly outline and height. Unread items
        are in ``not_examined``. Run footprint_check_package on the
        package first.

        Args:
            footprint_name: the footprint in the library.
            package: the PackageSpec as an object or JSON text.
            density: L, N or M, the IPC pattern compared against.
            library_path: optional .PcbLib path; default the focused one.
            assembly_layer, courtyard_layer: the mechanical layers for
                those roles; empty picks them by the library's layer kind
                ("Assembly Top" / "Courtyard Top"), then by name.

        Returns:
            ``{ok, errors, warnings, findings: [{check, severity, message,
            pad?, expected?, actual?}], examined, not_examined, alignment,
            metrics, notes, package_check}``. ``ok`` is true with no
            error-severity finding.
        """
        from ..bridge.exceptions import AltiumCommandError
        from ..design.landpattern.audit import audit_footprint_vs_package
        from ..design.landpattern.check import check_package, read_package
        from ..design.landpattern.emit import model_from_package
        from ..design.landpattern.spec import SpecError

        try:
            spec = read_package(package)
            model = model_from_package(spec, density=density or "N")
        except SpecError as e:
            return {"ok": False, "reason": str(e), "findings": []}

        bridge = get_bridge()
        try:
            footprint = await bridge.send_command_async(
                "library.get_pad_geometry",
                {"footprint_name": footprint_name, "library_path": library_path},
            )
        except AltiumCommandError as e:
            return _unread_footprint(footprint_name, str(e), e.code)
        problem = _pad_geometry_problem(footprint)
        if problem:
            out = _unread_footprint(footprint_name, problem, "")
            out["footprint"] = footprint
            return out
        lib_path = str(footprint.get("library_path") or library_path or "")

        prims: Optional[dict[str, Any]] = None
        prims_reason = ""
        try:
            reply = await bridge.send_command_async(
                "library.get_footprint_primitives",
                {"footprint_name": footprint_name, "library_path": lib_path})
            if isinstance(reply, dict) and isinstance(reply.get("tracks"), list):
                prims = reply
            else:
                prims_reason = "the primitives read carried no track list"
        except AltiumCommandError as e:
            prims_reason = (f"the primitives read failed ({e.code or e}); a "
                            "deployed script older than this tool has no "
                            "get_footprint_primitives handler")

        mech: Optional[list[dict[str, Any]]] = None
        notes: list[str] = []
        try:
            # Named, so the kinds come from the library being audited, not
            # whichever one has focus.
            reply = await bridge.send_command_async(
                "library.get_mech_layers",
                {"library_path": lib_path} if lib_path else {})
            mpath = str((reply or {}).get("library_path") or "")
            if mpath and lib_path and not same_file(mpath, lib_path):
                notes.append(f"the mechanical layer kinds come from {mpath}, "
                             f"not {lib_path}; layers were matched by name only")
            else:
                mech = list((reply or {}).get("layers") or [])
        except AltiumCommandError as e:
            notes.append(f"mechanical layer kinds not read ({e.code or e}); "
                         "layers were matched by name only")

        report = audit_footprint_vs_package(
            spec, footprint["pads"], model=model, primitives=prims,
            mech_layers=mech, courtyard_layer=courtyard_layer,
            assembly_layer=assembly_layer, primitives_reason=prims_reason)
        report["notes"] = notes + list(report.get("notes") or [])
        if prims is not None:
            report["primitives_read"] = {
                k: len(prims.get(k) or [])
                for k in ("tracks", "arcs", "regions", "fills", "texts")}
            report["primitives_read"]["height_mm"] = prims.get("height_mm")
        sanity = check_package(spec)
        report["package_check"] = {
            "ok": sanity["ok"], "errors": sanity["errors"],
            "warnings": sanity["warnings"],
            "findings": [f for f in sanity["findings"]
                         if f["severity"] == "error"]}
        if not sanity["ok"]:
            report["notes"].append(
                "the package itself fails its sanity checks "
                "(package_check); the footprint was audited against a "
                "package that cannot be right")
        report["footprint"] = footprint_name
        report["library_path"] = lib_path
        return report

    @mcp.tool()
    async def lib_easyeda_search(query: str, limit: int = 20) -> dict[str, Any]:
        """Search LCSC / EasyEDA for parts by MPN or description.

        Expect this to fail: the service's search routes do not answer.
        Search LCSC in a browser and import by id instead
        (lib_easyeda_import(lcsc_id="C1234", ...)). EASYEDA_API_BASE
        overrides the endpoint.

        Args:
            query: MPN, keyword, or description fragment.
            limit: max candidates (default 20).

        Returns:
            {"ok": true, "count": N, "results": [{lcsc_id, mpn,
             manufacturer, package, description}]}.
        """
        from eda_agent.libimport.easyeda.fetch import (
            EasyEdaFetchError, search_components,
        )
        try:
            rows = await asyncio.to_thread(search_components, query, limit)
        except EasyEdaFetchError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "count": len(rows), "results": rows}

    @mcp.tool()
    async def lib_kicad_import(
        symbol_path: str = "",
        footprint_path: str = "",
        symbol_name: str = "",
        target: str = "altium",
        schlib_path: str = "",
        pcblib_path: str = "",
        include_body_art: bool = True,
        unit: int = 0,
        model_3d_path: str = "",
        assembly: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Convert a KiCad .kicad_sym / .kicad_mod into an Altium plan.

        target="altium" returns an ORDERED PLAN of this server's library
        tools, like lib_easyeda_import; nothing is written until you run
        the steps. target="inspect" only parses. A multi-unit symbol
        becomes one Altium multi-part symbol; hidden pins stay hidden;
        derived symbols take their parent's geometry. Audit a converted
        footprint with ``lib_audit_footprint_vs_datasheet`` before
        trusting it.

        Args:
            assembly: {"role":"ic"} for pin 1 lower left, or
                {"role":"diode","pins":{"1":"K","2":"A"}} for cathode left.
            symbol_path, footprint_path: the KiCad files; give either or
                both.
            symbol_name: one symbol of a multi-symbol library; default
                the first.
            target: "altium" (default) or "inspect".
            schlib_path, pcblib_path: destination libraries, required
                for target="altium".
            include_body_art: also draw the symbol body; False gives
                pins only.
            unit: convert only this sub-part (0 = all).
            model_3d_path: a resolved 3D model file to link (for example
                from part_fetch).

        Returns:
            ``{"ok": ..., "component": {...}, "warnings": [...]}`` plus
            "steps"/"summary" for target="altium".
        """
        from ..libimport.easyeda.altium import build_altium_plan
        from ..libimport.kicad.reader import read_kicad_files

        if not symbol_path and not footprint_path:
            return {"ok": False,
                    "reason": "give symbol_path, footprint_path, or both"}

        for label, path in (("symbol_path", symbol_path),
                            ("footprint_path", footprint_path)):
            if path and not Path(path).is_file():
                return {"ok": False, "reason": f"{label} not found: {path}"}

        try:
            comp = read_kicad_files(
                symbol_path or None, footprint_path or None,
                symbol_name or None,
                unit=(int(unit) if int(unit or 0) > 0 else None))
        except (TypeError, ValueError, OSError) as exc:
            return {"ok": False, "reason": f"cannot read KiCad files: {exc}"}

        # A 3D body is only linked from a path the caller resolved, since
        # lib_link_3d_model loads the file: a guess would either fail at
        # execution or attach the wrong shape. part_fetch returns one in
        # model_3d_path when the installed KiCad ships it.
        if model_3d_path and comp.footprint is not None:
            if not Path(model_3d_path).is_file():
                return {"ok": False,
                        "reason": f"model_3d_path not found: "
                                  f"{model_3d_path}"}
            comp.footprint.model_3d_path = model_3d_path

        base: dict[str, Any] = {
            "ok": True,
            "component": comp.to_dict(),
            "warnings": list(comp.warnings),
        }

        mode = (target or "altium").strip().lower()
        if mode == "inspect":
            return base

        if mode != "altium":
            return {"ok": False,
                    "reason": f"unknown target {target!r}; use altium or "
                              f"inspect"}

        if not schlib_path or not pcblib_path:
            return {"ok": False,
                    "reason": "schlib_path and pcblib_path are required "
                              "for target=altium"}

        plan = build_altium_plan(
            comp, schlib_path, pcblib_path,
            include_body_art=include_body_art)
        from ..design.footprint_assembly import import_plan
        try:
            import_plan(plan, pcblib_path, assembly)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        if not plan["steps"]:
            return {"ok": False,
                    "reason": "the KiCad files carried no usable geometry",
                    "component": base["component"],
                    "warnings": plan["warnings"]}
        base["steps"] = plan["steps"]
        base["summary"] = plan["summary"]
        base["warnings"] = plan["warnings"]
        return base

    @mcp.tool()
    async def lib_easyeda_import(
        lcsc_id: str = "",
        payload_path: str = "",
        target: str = "altium",
        schlib_path: str = "",
        pcblib_path: str = "",
        output_dir: str = "",
        symbol_name: str = "",
        footprint_name: str = "",
        include_body_art: bool = True,
        fetch_3d: bool = True,
        assembly: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Convert an EasyEDA / LCSC part to KiCad files or an Altium plan
        (own converter, from EasyEDA's published format).

        Args:
            assembly: {"role":"ic"} for pin 1 lower left, or
                {"role":"diode","pins":{"1":"K","2":"A"}} for cathode left.
            lcsc_id: fetch online, e.g. "C7420".
            payload_path: or read a saved component JSON (offline).
            target: "inspect" parses only (use first on an unfamiliar
                part); "kicad" writes ``.kicad_sym`` and ``.kicad_mod``
                into ``output_dir``; "altium" returns an ordered plan of
                this server's lib_* tools that recreates the part in
                ``schlib_path`` / ``pcblib_path``. Nothing is written to
                Altium; review the plan, then run the steps
                (tool_invoke).
            schlib_path, pcblib_path: required for target="altium".
            output_dir: required for target="kicad".
            symbol_name, footprint_name: override the part's own names.
            include_body_art: also draw the symbol body; False gives
                pins only.
            fetch_3d: kicad only; fetch the 3D model as a ``.wrl`` the
                footprint references (Altium needs STEP, not VRML).

        An imported footprint is a vendor drawing, not ground truth:
        audit it with ``lib_audit_footprint_vs_datasheet``. Polygon pads
        and slotted holes are reported in ``warnings``.

        Returns:
            {"ok": ..., "component": {...}, "warnings": [...]} plus
            "files" (kicad) or "steps"/"summary" (altium).
        """
        import json as _json

        from eda_agent.libimport.easyeda import (
            build_altium_plan, footprint_to_kicad_mod, parse_component,
            symbol_to_kicad_sym,
        )
        from eda_agent.libimport.easyeda.fetch import (
            EasyEdaFetchError, fetch_component_json,
        )

        if not lcsc_id and not payload_path:
            return {"ok": False,
                    "reason": "give lcsc_id (online) or payload_path (offline)"}
        try:
            if payload_path:
                payload = _json.loads(
                    Path(payload_path).read_text(encoding="utf-8"))
            else:
                payload = await asyncio.to_thread(
                    fetch_component_json, lcsc_id)
        except EasyEdaFetchError as exc:
            return {"ok": False, "reason": str(exc)}
        except (OSError, ValueError) as exc:
            return {"ok": False, "reason": f"cannot read payload: {exc}"}

        comp = parse_component(payload)
        base = {"ok": True, "component": comp.to_dict(),
                "warnings": comp.warnings}

        mode = (target or "altium").strip().lower()
        if mode == "inspect":
            return base

        if mode == "kicad":
            if not output_dir:
                return {"ok": False, "reason": "output_dir is required "
                                               "for target=kicad"}
            out = Path(output_dir)
            try:
                out.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {"ok": False, "reason": f"cannot create "
                                               f"{output_dir}: {exc}"}
            stem = _safe_filename(
                symbol_name or comp.mpn or comp.lcsc_id or "easyeda_part",
                "easyeda_part")
            files: dict[str, str] = {}
            if comp.symbol is not None:
                p = out / f"{stem}.kicad_sym"
                p.write_text(symbol_to_kicad_sym(comp), encoding="utf-8")
                files["symbol"] = str(p)
            if comp.footprint is not None:
                model_ref = None
                if fetch_3d and comp.footprint.model_3d_uuid:
                    # EasyEDA serves an OBJ-family payload with the
                    # material library inlined; model3d converts it to
                    # the VRML KiCad renders natively.
                    try:
                        from eda_agent.libimport.easyeda.fetch import (
                            fetch_3d_model,
                        )
                        from eda_agent.libimport.easyeda.model3d import (
                            obj_to_wrl, parse_easyeda_obj,
                        )
                        raw3d = fetch_3d_model(
                            comp.footprint.model_3d_uuid)
                        mdl = parse_easyeda_obj(
                            raw3d.decode("utf-8", "replace"))
                        wrl_name = _safe_filename(
                            comp.footprint.model_3d_name or stem, stem
                        ) + ".wrl"
                        wp = out / wrl_name
                        wp.write_text(obj_to_wrl(
                            mdl, name=comp.footprint.name), encoding="utf-8")
                        files["model_3d"] = str(wp)
                        model_ref = f"${{KIPRJMOD}}/{wrl_name}"
                        comp.warnings.extend(mdl.warnings)
                    except (EasyEdaFetchError, ValueError, OSError) as exc:
                        # A missing 3D model must not lose the symbol and
                        # footprint that already converted cleanly.
                        comp.warnings.append(
                            f"3D model could not be converted: {exc}")
                fp_stem = _safe_filename(
                    footprint_name or comp.footprint.name, stem)
                p = out / f"{fp_stem}.kicad_mod"
                p.write_text(footprint_to_kicad_mod(
                    comp, model_path=model_ref), encoding="utf-8")
                files["footprint"] = str(p)
            if not files:
                return {"ok": False, "reason": "payload had no geometry",
                        "warnings": comp.warnings}
            base["files"] = files
            return base

        if mode == "altium":
            if not schlib_path or not pcblib_path:
                return {"ok": False,
                        "reason": "schlib_path and pcblib_path are required "
                                  "for target=altium"}
            plan = build_altium_plan(
                comp, schlib_path, pcblib_path,
                symbol_name=symbol_name or None,
                footprint_name=footprint_name or None,
                include_body_art=include_body_art,
            )
            from ..design.footprint_assembly import import_plan
            try:
                import_plan(plan, pcblib_path, assembly)
            except ValueError as exc:
                return {"ok": False, "reason": str(exc)}
            if not plan["steps"]:
                # An empty plan with ok=True reads as success, and the
                # caller then executes nothing and believes the part was
                # imported. The kicad branch already refuses this; keep
                # both targets honest about a payload with no geometry.
                return {"ok": False,
                        "reason": "payload had no symbol or footprint "
                                  "geometry, so there is nothing to build",
                        "component": base.get("component"),
                        "warnings": plan["warnings"]}
            base["steps"] = plan["steps"]
            base["summary"] = plan["summary"]
            # build_altium_plan already appends a warning for any text
            # the bridge will flatten, so both importers get it and
            # neither can drift.
            base["warnings"] = plan["warnings"]
            return base

        return {"ok": False,
                "reason": f"unknown target {target!r}; "
                          f"use kicad, altium, or inspect"}

    @mcp.tool()
    async def lib_clear_source_library(
        library_path: str = "",
        component_names: Optional[list[str]] = None,
        clear_target_file_name: bool = True,
        sync_design_item_id: bool = True,
    ) -> dict[str, Any]:
        """Unpin a SchLib's symbols from their source-library provenance.

        Symbols copied from another library keep pointing at it, and
        placements land in <Not Found>. This clears SourceLibraryName,
        sets TargetFileName to '*' and DesignItemId to LibReference.
        Save with app_save_all.

        Args:
            library_path: absolute .SchLib path; empty = focused library.
            component_names: restrict to these LibReferences; None/empty
                = every component in the library.
            clear_target_file_name: reset TargetFileName to '*'.
            sync_design_item_id: set DesignItemId = LibReference where
                they differ.

        Returns:
            {"library_path": ..., "total": inspected,
             "cleared_source_library": n, "cleared_target_file_name": n,
             "synced_design_item_id": n}.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "library_path": library_path,
            "clear_target_file_name":
                "true" if clear_target_file_name else "false",
            "sync_design_item_id":
                "true" if sync_design_item_id else "false",
        }
        if component_names:
            # Comma-separated field; a LibReference containing a comma
            # arrives as two names and a fragment can match a real
            # component whose provenance this tool then rewrites.
            # Refuse rather than strip.
            bad = [n for n in component_names if "," in str(n)]
            if bad:
                return {"ok": False, "reason":
                        f"component names {bad} contain a comma, which "
                        "is the wire-format separator; fragments could "
                        "match other components, so the call is refused"}
            params["component_names"] = ",".join(component_names)
        return await bridge.send_command_async(
            "library.clear_source_library", params,
        )

    @mcp.tool()
    async def lib_normalize_implementations(
        library_path: str = "",
        rename_map: Optional[dict[str, str]] = None,
        dedupe_only: bool = False,
        source_library: str = "",
        use_component_library: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Clean up every component's models in a SchLib for a self-contained package.

        Per component: clears SourceLibraryName and TargetFileName; keeps
        ONE model per (type, name) in place, with its parameters, pin map
        and datafile link; applies ``rename_map``; and repairs footprints
        with no datafile link. Nothing is rebuilt, so nothing is lost.
        When renaming footprints, run lib_rename_footprint on the PcbLib
        first and pass the same map here.

        Args:
            library_path: optional .SchLib path; defaults to the focused lib.
            rename_map: optional {old_model_name: new_model_name} applied to
                the kept model's name and matching datafile entity.
            dedupe_only: skip renames; only collapse duplicates + clear source.
            source_library: optional; written into every PCBLIB model's
                datafile Location so footprints embed on compile (never
                blanked). Copy it from a known-good model (see
                lib_set_model_source).
            use_component_library: optional; sets the embed-vs-search flag on
                the models whose Location is written.

        Returns:
            {"success": true, "components_touched": N, "duplicates_removed": N,
             "sources_cleared": N, "links_repaired": N, "sources_set": N}.
        """
        pairs = ";".join(f"{k}={v}" for k, v in (rename_map or {}).items())
        params: dict[str, Any] = {
            "library_path": library_path,
            "rename_map": pairs,
            "dedupe_only": "true" if dedupe_only else "false",
            "source_library": source_library,
        }
        if use_component_library is not None:
            params["use_component_library"] = (
                "true" if use_component_library else "false"
            )
        bridge = get_bridge()
        return await bridge.send_command_async(
            "library.normalize_implementations", params
        )

    @mcp.tool()
    async def lib_inspect_cse_zip(zip_path: str) -> dict[str, Any]:
        """Identify the library members of a Component Search Engine zip.

        Reads a SamacSys / Component Search Engine zip WITHOUT extracting:
        which member is the .SchLib, the .PcbLib and the STEP model, the
        MPN, and any member attempting path traversal (``suspicious``).
        Then stage the files with ``lib_extract_cse_zip``. Offline.

        Args:
            zip_path: Absolute path to the downloaded zip.

        Returns:
            ``{"ok": True, "mpn", "schlib", "pcblib", "step", "extras",
            "suspicious"}`` (member names; None when absent) or
            ``{"ok": False, "reason": "..."}`` when the file is missing,
            not a zip, or contains no .SchLib/.PcbLib.
        """
        return inspect_cse_zip(zip_path)

    @mcp.tool()
    async def lib_extract_cse_zip(
        zip_path: str,
        dest_dir: str = "",
    ) -> dict[str, Any]:
        """Extract a Component Search Engine zip and build its install plan.

        Writes the .SchLib, .PcbLib and STEP into ``dest_dir`` and returns
        an ordered ``install_plan`` of ``lib_install_library`` /
        ``lib_link_footprint`` / ``lib_link_3d_model`` calls; run them in
        order. A member with an absolute path, drive letter or ``..``
        rejects the WHOLE archive before anything is written.

        Args:
            zip_path: Absolute path to the downloaded zip.
            dest_dir: Where to stage the files. Default:
                ``<workspace>/cse_imports/<zip stem>``.

        Returns:
            ``{"ok": True, "mpn", "files": [abs paths], "extracted":
            {"schlib"/"pcblib"/"step": abs path or None}, "install_plan":
            [{"tool", "params"}]}`` or ``{"ok": False, "reason": "..."}``.
        """
        dest = (
            Path(dest_dir)
            if dest_dir
            else get_config().workspace_dir / "cse_imports"
            / Path(zip_path).stem
        )
        return extract_cse_zip(zip_path, dest)
